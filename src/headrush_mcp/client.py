"""Guarded client for the pedal's undocumented HTTP API.

All device access goes through this class. A POST method call can change the
live device even when its name sounds harmless, so methods are allowlisted, and
there is deliberately no way here to delete, or to use HeadRush Cloud. The only cloud
calls are the pedal's own Tone3000 search and model download. The only way to
overwrite a saved rig is save_loaded_rig, which must be given the loaded rig's name.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import time
from collections.abc import Callable
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

RIGS = "/Evil/API/Rigs"
SETLISTS = "/Evil/API/Setlists"
BLOCKS = "/Evil/API/Blocks"
GUI = "/Evil/Gui"
CHAIN = "/Evil/Engine/Patch/Chain"
RIG = "/Evil/Engine/Patch/Rig"
FOOTSWITCH = "/Evil/Engine/FootSwitch"
SAVE_DIALOG = "/Evil/API/RigSaveDialog"
FILES = "/Evil/API/FileAccess"
GENERAL_SETTINGS = "/Evil/Engine/Settings/General"
MASTER_TEMPO = "/Evil/Engine/Tempo"
# The built-in expression pedal's two sides, selected with its toe switch.
PEDALS = {"A": "/Evil/Engine/Pedal1", "B": "/Evil/Engine/Pedal2"}
PEDAL1, PEDAL2 = PEDALS["A"], PEDALS["B"]
TONE3000 = "/Evil/API/Tone3000"
EMPTY_SLOT = "Empty Slot"
_SAVE_CONFIRM_ATTEMPTS = 6
_SAVE_CONFIRM_SECONDS = 0.5

READ_METHODS = {
    (FILES, "ls"),  # The official editor's file pickers use this to browse folders.
    (SETLISTS, "getSetlist"),
    (BLOCKS, "blockPresets"),
    (BLOCKS, "categoryBlocks"),
    (BLOCKS, "categoryOfBlock"),
    # The official editor calls these two to fill its footswitch assignment menu.
    (FOOTSWITCH, "operationList"),
    (FOOTSWITCH, "operationEnableList"),
    # The editor's Tone3000 browser. The pedal runs them against Tone3000 with its own login.
    (TONE3000, "searchTones"),
    (TONE3000, "fetchModels"),
}
WRITE_METHODS = {
    (RIGS, "makeNewRigConfirm"),
    (RIGS, "saveRigAs"),
    (RIGS, "saveRig"),
    (RIGS, "loadRigConfirm"),
    (FOOTSWITCH, "createNewSceneState"),
    # The editor fills its expression pedal parameter menu with this, passing the zero-based
    # box and a module name. It reads like a lookup, but one call made a clean saved rig
    # report dirty on a Flex Prime at 5.2, so it needs writes on.
    (PEDAL1, "paramList"),
    (PEDAL2, "paramList"),
    # Saves a NAM file on the pedal. Nothing here can delete it again.
    (TONE3000, "downloadModelToDevice"),
}

_CHAIN_KEY = re.compile(r"^(ModuleType([1-9]|1[0-4])|Routing)$")
# Rig-level settings from Hardware Assign. PresetName and MIDIOut stay read-only.
_RIG_KEY = re.compile(r"^(Tempo|TempoFromMaster)$")
# What the official editor writes on each expression pedal side. It never writes the A/B
# selection (PedalAssignment), PedalAssignmentEdit, ExternalPedalMode or SlotIsControlled.
_PEDAL_KEY = re.compile(r"^(Module|Param|Min|Max|AssignmentColour)[1-4]$|^AutoEngage(Mode|Delay)$")
# The mode is shared by both sides and only exists on Pedal1, where the editor writes it.
_PEDAL1_KEY = re.compile(_PEDAL_KEY.pattern + r"|^PedalMode$")
_FOOTSWITCH_KEY = re.compile(
    r"^(Module|Operation|ModeNew|UserFootSwitchText|SceneActive"
    r"|SceneNumberOfStates|SceneState)[1-6]$"
    r"|^(State2)?(SceneDoubleSwitch|ScenePathSwitch|MacroColour)[1-6]$"
    r"|^(State2)?Scene[1-6]_([1-9]|1[0-4])_Mode$"
    r"|^(State2)?Scene[1-6]Slot([1-9]|1[0-4])Preset$"
)
# Block names can contain apostrophes and parentheses, as in Sher'ff and IR (1024).
_READ_PATH = re.compile(r"^/Evil/(API|Cloud|Engine|Gui)(/[\w\-'()]+)*$")
_BLOCK_PATH = re.compile(r"^/Evil/Engine/Patch/[\w\-'()]+$")
# Firing a scene changes what's on, not the rig, so it doesn't count as an edit.
_SCENE_FIRE_KEY = re.compile(r"^SceneActive[1-6]$")
# Methods that leave the loaded rig matching a saved copy, or with nothing written yet.
_CLEARS_EDITS = {(RIGS, "loadRigConfirm"), (RIGS, "makeNewRigConfirm"), (RIGS, "saveRig")}
# Write methods that don't change the loaded rig. paramList changes nothing in it, though the
# pedal then reports it dirty itself.
_NOT_RIG_EDITS = {
    (RIGS, "saveRigAs"),
    (TONE3000, "downloadModelToDevice"),
    (PEDAL1, "paramList"),
    (PEDAL2, "paramList"),
}


class HeadRushError(ToolError):
    """A device call failed. As a ToolError, its message reaches the MCP client."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class PolicyError(HeadRushError):
    """A call was refused before reaching the device."""


def block_path(block: str) -> str:
    """Return the object path for a block name, as the official editor does."""
    return f"/Evil/Engine/Patch/{block.replace(' ', '_')}"


def ipv4_address(host: str) -> str:
    """Return the host's IPv4 address, or the host itself if it has none or is an address.

    The pedal's .local name can resolve to an IPv6 link-local address first, which some
    clients handle badly, while its IPv4 address is always there on Wi-Fi.
    """
    if ":" in host:
        return host  # An IPv6 address, or a host with a port.
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    try:
        found = socket.getaddrinfo(host, 80, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return host
    return str(found[0][4][0]) if found else host


def _resolves(host: str) -> bool:
    try:
        socket.getaddrinfo(host, 80)
    except OSError:
        return False
    return True


# A failed connection means the request was never sent, so even a write can be retried.
_NOT_SENT = (httpx.ConnectError,)
# The connection dropped mid-request, so only a read is safe to send again.
_DROPPED = (httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError)
_RETRY_SECONDS = (0.5, 1.0)


class HeadRushClient:
    def __init__(
        self,
        host: str = "headrushflexprime.local",
        allow_writes: bool = False,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
        retries: int = 2,
        resolver: Callable[[str], str] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.host = host
        self.timeout = timeout
        self.allow_writes = allow_writes
        self.own_draft = False  # Whether an unsaved draft on the pedal was built by this server.
        # The pedal doesn't set `dirty` for edits over this API (Flex Prime, 5.2), so the
        # loaded rig's id is kept here once this server has changed it without saving.
        self._edited_rig_id: str | None = None
        self._retries = retries
        self._sleep = sleep
        # Names are looked up on first use, not here, so starting the server never waits on
        # the network. A test transport talks to no network, so it gets no lookup by default.
        self._resolver = resolver if resolver is not None else (None if transport else ipv4_address)
        self._address: str | None = None
        self._http = httpx.Client(transport=transport, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    @property
    def address(self) -> str:
        """The address requests go to: the host's IPv4 address when it has one."""
        if self._address is None:
            self._address = self._resolver(self.host) if self._resolver else self.host
        return self._address

    def _url(self, path: str) -> str:
        address = self.address
        try:
            if isinstance(ipaddress.ip_address(address), ipaddress.IPv6Address):
                address = f"[{address}]"
        except ValueError:
            pass
        return f"http://{address}/api/v1{path}"

    def _request(self, method: str, path: str, safe: bool, **kwargs: Any) -> httpx.Response:
        """Send a request, retrying only where that can't repeat a change.

        A refused connection is retried for anything, looking the name up again in case the
        pedal's address changed. A dropped connection is retried only for reads. Timeouts
        aren't retried, since each one already waited the full timeout.
        """
        for attempt in range(self._retries + 1):
            try:
                return self._http.request(method, self._url(path), **kwargs)
            except _NOT_SENT as exc:
                self._address = None
                error: httpx.HTTPError = exc
            except _DROPPED as exc:
                if not safe:
                    raise HeadRushError(
                        f"The connection to the pedal dropped during {method} {path}, so the "
                        "change may or may not have been made. Check before trying again."
                    ) from exc
                error = exc
            except httpx.TimeoutException as exc:
                raise HeadRushError(self._timeout_message(method, path, safe)) from exc
            except httpx.HTTPError as exc:
                raise HeadRushError(f"{method} {path}: {exc}") from exc
            if attempt < self._retries:
                self._sleep(_RETRY_SECONDS[min(attempt, len(_RETRY_SECONDS) - 1)])
        raise HeadRushError(self._unreachable_message(error)) from error

    def _timeout_message(self, method: str, path: str, safe: bool) -> str:
        message = (
            f"The pedal didn't answer {method} {path} within {self.timeout:g} seconds. It may be "
            "busy, such as loading a rig, or off the network. Try again, or raise "
            "HEADRUSH_TIMEOUT."
        )
        if not safe:
            message += " The change may or may not have been made, so check before trying again."
        return message

    def _unreachable_message(self, error: httpx.HTTPError) -> str:
        if self._resolver is not None and not _resolves(self.host):
            return (
                f"Couldn't find '{self.host}' on the network. Check the pedal is on and on the "
                "same network, or set HEADRUSH_HOST to the IP address shown under Global "
                "Settings on the pedal."
            )
        where = self.host if self.address == self.host else f"{self.host} ({self.address})"
        return (
            f"Couldn't connect to the pedal at {where}: {error}. Check it's on, on the same "
            "network and not behind a VPN, and that Global Settings > HeadRush Remote is on."
        )

    def _send(self, method: str, url: str, safe: bool | None = None, **kwargs: Any) -> Any:
        response = self._request(method, url, method == "GET" if safe is None else safe, **kwargs)
        if response.status_code == 403:
            raise HeadRushError(
                "The pedal refused access, so HeadRush Remote seems to be off. Turn it on in "
                "Global Settings > HeadRush Remote on the pedal." + _desc(response),
                status=403,
            )
        if response.status_code == 401:
            raise HeadRushError(
                "The pedal requires approval for this connection. Approve it on the pedal's "
                "screen, or turn off Authorize with PIN in Global Settings > HeadRush Remote. "
                "This server doesn't do PIN pairing." + _desc(response),
                status=401,
            )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise HeadRushError(f"{method} {url}: {exc}", status=response.status_code) from exc
        # A write's reply, such as a PUT's, can be empty or plain text. A read's must be JSON,
        # so callers that fail soft on HeadRushError also catch a bad read.
        try:
            return response.json()
        except ValueError:
            if method == "GET":
                raise HeadRushError(
                    f"{method} {url}: reply wasn't JSON", status=response.status_code
                ) from None
            return None

    def require_writes(self) -> None:
        if not self.allow_writes:
            raise PolicyError("Writes are disabled. Set HEADRUSH_ALLOW_WRITES=1 to enable them.")

    def get_properties(self, path: str) -> dict[str, Any]:
        if not _READ_PATH.match(path):
            raise PolicyError(f"Invalid object path: {path}")
        return self._send("GET", f"/object-properties{path}")

    def get_meta(self, path: str) -> dict[str, Any]:
        if not _READ_PATH.match(path):
            raise PolicyError(f"Invalid object path: {path}")
        return self._send("GET", f"/object-meta{path}")

    def require_block_object(self, block: str) -> None:
        """Refuse a block the firmware lists but has no device object for.

        ReValver Amp 2 and C-Verb 2 are known cases. Writing such a block type crashed a
        pedal in community testing, so it's refused before anything is written.
        """
        if block == EMPTY_SLOT:
            return
        try:
            self.get_meta(block_path(block))
        except HeadRushError as exc:
            if exc.status != 404:
                raise
            raise PolicyError(
                f"{block} is listed by the firmware but has no object on this pedal, so it "
                "can't be placed. Writing a block type like this crashed a pedal in community "
                "testing."
            ) from exc

    def call(self, path: str, method: str, args: list[Any]) -> Any:
        key = (path, method)
        if key in WRITE_METHODS:
            self.require_writes()
        elif key not in READ_METHODS:
            raise PolicyError(f"Method not allowed: {path}/{method}")
        result = self._send(
            "POST", f"/object-method{path}/{method}", safe=key in READ_METHODS, json={"arguments": args}
        )
        value = result.get("methodReturnValue") if isinstance(result, dict) else result
        if key in _CLEARS_EDITS and value is not False:
            self._edited_rig_id = None
        elif key in WRITE_METHODS and key not in _CLEARS_EDITS and key not in _NOT_RIG_EDITS:
            self._note_edit()  # Such as adding a scene state.
        return value

    def set_properties(self, path: str, values: dict[str, Any]) -> None:
        """Validate values against the device's schema, then write them."""
        self.require_writes()
        self.validate_values(path, values)
        self._send("PUT", f"/object-properties{path}", json=values)
        if not all(path == FOOTSWITCH and _SCENE_FIRE_KEY.match(k) for k in values):
            self._note_edit()

    def _note_edit(self) -> None:
        """Remember that the loaded rig has changed since it was last saved or loaded."""
        if self._edited_rig_id is None:
            try:
                self._edited_rig_id = self.get_properties(RIGS).get("loadedID") or ""
            except HeadRushError:
                self._edited_rig_id = ""  # Unknown, so it matches only a rig with no id.

    def has_server_edits(self, rigs: dict[str, Any]) -> bool:
        """Return whether this server changed the loaded rig without saving it.

        If another rig has been loaded since, such as on the pedal, those edits are gone.
        """
        if self._edited_rig_id is None:
            return False
        if (rigs.get("loadedID") or "") != self._edited_rig_id:
            self._edited_rig_id = None
            return False
        return True

    def validate_values(self, path: str, values: dict[str, Any]) -> None:
        """Refuse values a write would refuse, without writing anything."""
        self._check_writable_path(path, values)
        properties = self.get_meta(path).get("properties") or {}
        for key, value in values.items():
            _validate(path, key, value, properties.get(key))

    @staticmethod
    def _check_writable_path(path: str, values: dict[str, Any]) -> None:
        if path == CHAIN:
            bad = [k for k in values if not _CHAIN_KEY.match(k)]
        elif path == FOOTSWITCH:
            bad = [k for k in values if not _FOOTSWITCH_KEY.match(k)]
        elif path == RIG:
            bad = [k for k in values if not _RIG_KEY.match(k)]
        elif path == PEDAL1:
            bad = [k for k in values if not _PEDAL1_KEY.match(k)]
        elif path == PEDAL2:
            bad = [k for k in values if not _PEDAL_KEY.match(k)]
        elif not _BLOCK_PATH.match(path):
            raise PolicyError(f"Writing to {path} is not allowed")
        else:
            return
        if bad:
            raise PolicyError(f"Writing {bad} on {path} is not allowed")

    def status(self) -> dict[str, Any]:
        gui = self.get_properties(GUI)
        rigs = self.get_properties(RIGS)
        cpu = self.get_properties("/Evil/Engine/CPUMeter")
        return {
            "device": gui.get("DeviceName"),
            "address": self.address,
            "firmware": gui.get("AppVersion"),
            "loaded_rig": rigs.get("loadedName"),
            "loaded_rig_id": rigs.get("loadedID"),
            "unsaved_edits": bool(rigs.get("dirty")) or self.has_server_edits(rigs),
            "cpu": cpu.get("CPUTimeSmoothed"),
        }

    def require_clean(self) -> None:
        """Refuse an action that could discard unsaved edits on the loaded rig."""
        rigs = self.get_properties(RIGS)
        if rigs.get("dirty") is None:
            raise PolicyError(
                "The pedal didn't say whether the loaded rig has unsaved edits, so this was "
                "refused to protect them. This firmware may not be supported."
            )
        if rigs["dirty"]:
            raise PolicyError(
                f"'{rigs.get('loadedName')}' has unsaved edits, which this could discard. "
                "Save or discard them on the pedal first."
            )
        if self.has_server_edits(rigs):
            raise PolicyError(
                f"'{rigs.get('loadedName')}' has unsaved edits made through this server, which "
                "this could discard. The pedal doesn't flag them itself. Save them with "
                "save_loaded_rig or save_rig_as_new, or load another rig on the pedal to "
                "discard them."
            )

    def require_new_name(self, name: str) -> None:
        names = self.get_properties(RIGS).get("AllRigNames")
        if not isinstance(names, list):
            raise PolicyError(
                "The pedal didn't list its rig names, so this was refused to avoid replacing "
                "one. This firmware may not be supported."
            )
        # The pedal matches names without case: saving "A Rig" replaced an existing "A rig"
        # and kept its name (Flex Prime, 5.2), so a name differing only in case is taken.
        taken = next((n for n in names if isinstance(n, str) and n.casefold() == name.casefold()), None)
        if taken == name:
            raise PolicyError(f"A rig named '{name}' already exists. Pick another name.")
        if taken is not None:
            raise PolicyError(
                f"A rig named '{taken}' already exists. The pedal treats names that differ only "
                "in capitals as the same, so saving would replace it. Pick another name."
            )

    def save_as_new(self, name: str, sleep: Callable[[float], None] = time.sleep) -> bool:
        """Save the loaded rig under a name that's new, and return whether the pedal lists it.

        A successful reply doesn't prove a rig exists. The name wasn't there before, so seeing
        it now does. HTTP failures while checking only mean it isn't confirmed yet.
        """
        if self.call(RIGS, "saveRigAs", [name, -1]) is False:
            return False
        for _ in range(_SAVE_CONFIRM_ATTEMPTS):
            try:
                if name in (self.get_properties(RIGS).get("AllRigNames") or []):
                    self._edited_rig_id = None  # The edits are in the new rig now.
                    return True
            except HeadRushError:
                pass
            sleep(_SAVE_CONFIRM_SECONDS)
        return False

    def save_loaded_rig(self, expected_name: str) -> None:
        """Overwrite the loaded rig's saved copy, naming it to prevent saving over the wrong one."""
        loaded = self.get_properties(RIGS).get("loadedName")
        if not expected_name or loaded != expected_name:
            raise PolicyError(f"Refusing to save: '{loaded}' is loaded, not '{expected_name}'.")
        if self.call(RIGS, "saveRig", []) is False:
            raise HeadRushError(f"The device refused to save '{loaded}'")

    def current_chain(self) -> list[dict[str, Any]]:
        types = self.get_properties(BLOCKS)["ModuleTypes"]
        chain = self.get_properties(CHAIN)
        return [
            {"slot": slot, "block": types[chain[f"ModuleType{slot}"]]}
            for slot in range(1, 15)
            if chain.get(f"ModuleType{slot}")
        ]


def _desc(response: httpx.Response) -> str:
    """Return the pedal's own explanation from an error reply, if it gave one."""
    try:
        body = response.json()
    except ValueError:
        return ""
    desc = body.get("desc") if isinstance(body, dict) else None
    return f" The pedal said: {desc}" if desc else ""


def _validate(path: str, key: str, value: Any, meta: dict[str, Any] | None) -> None:
    where = f"{path}.{key}"
    if meta is None:
        raise PolicyError(f"Unknown property: {where}")
    if meta.get("readOnly"):
        raise PolicyError(f"Read-only property: {where}")
    kind = meta.get("type")
    if kind == "boolean":
        valid = isinstance(value, bool)
    elif kind == "string":
        valid = isinstance(value, str)
    elif kind == "integer":
        valid = (
            isinstance(value, int)
            and not isinstance(value, bool)
            and meta.get("minimum", value) <= value <= meta.get("maximum", value)
        )
    elif kind == "number":
        # Numbers are normalized 0-1 on the wire, whatever range the schema displays.
        valid = isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1
    else:
        valid = False
    if not valid:
        raise PolicyError(f"Invalid value {value!r} for {where} ({kind})")
