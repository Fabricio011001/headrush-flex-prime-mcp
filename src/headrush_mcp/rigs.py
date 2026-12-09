"""Build a new rig from a JSON spec. See rigs/ for examples."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .client import (
    BLOCKS,
    CHAIN,
    EMPTY_SLOT,
    FILES,
    FOOTSWITCH,
    GENERAL_SETTINGS,
    RIGS,
    HeadRushClient,
    HeadRushError,
    block_path,
)
from .controls import (
    ASSIGNMENTS,
    MODE_LIMITS,
    check_assignment,
    check_tempo,
    expression_problems,
    expression_writes,
    read_expression,
    read_tempo,
    tempo_writes,
)
from .catalog import FILE_KINDS
from .units import _wire_step, shown_values, wire_values

_TOLERANCE = 0.002
_ATTEMPTS = 6
_SETTLE_SECONDS = 1.5
MIDI_OUT = "MIDI Out"
UNASSIGNED = "Unassigned"
_MODE_TOGGLE = 0
_MODE_SCENE = 2
_NO_CHANGE = 0
_NO_PRESET = "No Preset"
_MAX_COLOUR = 13
_SCENE_STATES = {"on": 1, "off": 2, "nochange": _NO_CHANGE}
_SCENE_SIDES = {"A": 1, "B": 2, "nochange": _NO_CHANGE}
_SPEC_HELP = "See get_rig_spec_format for the format."
_SPEC_KEYS = {
    "name", "routing", "mix", "display_mix", "blocks", "footswitches", "tempo", "expression", "about",
}
_BLOCK_KEYS = {"slot", "block", "params", "display_params", "notes"}
_STOMP_KEYS = {"module", "operation", "name", "mode", "notes"}
_SCENE_KEYS = {"name", "blocks", "doubling", "path", "presets", "color"}
# What a spec can record about the tone it recreates. None of it is written to the pedal.
_ABOUT_KEYS = {"artist", "song", "version", "summary", "original_gear", "guitar", "corrections", "sources"}
_ABOUT_TEXT = ("artist", "song", "version", "summary")
_GEAR_KEYS = {"item", "gear", "certainty", "source"}
_GUITAR_KEYS = {"pickup", "volume", "tone", "notes"}
_CORRECTION_KEYS = {"problem", "fix"}
_SOURCE_KEYS = {"title", "url", "supports"}
# How sure a fact about the original gear is: from the artist or their crew, from other
# sources, a technical approximation, or a guess.
CERTAINTY = ("confirmed", "secondary", "approximation", "hypothesis")
_FAILED = object()
_EXPRESSION_KEYS = {"mode", "A", "B"}
_PEDAL_SIDE_KEYS = {"assignments", "off_position", "off_delay_ms"}
_ASSIGNMENT_KEYS = {"module", "param", "min", "max", "color"}

ROUTINGS = [
    {"routing": 0, "name": "Straight Path", "before_split": "1-14", "path_a": None, "path_b": None, "after_mix": None},
    {"routing": 1, "name": "Middle Split 3-4-3", "before_split": "1-3", "path_a": "4-7", "path_b": "8-11", "after_mix": "12-14"},
    {"routing": 2, "name": "Middle Split 5-3-3", "before_split": "1-5", "path_a": "6-8", "path_b": "9-11", "after_mix": "12-14"},
    {"routing": 3, "name": "Middle Split 7-2-3", "before_split": "1-7", "path_a": "8-9", "path_b": "10-11", "after_mix": "12-14"},
    {"routing": 4, "name": "Immediate Split", "before_split": None, "path_a": "1-5", "path_b": "6-10", "after_mix": "11-14"},
]


def apply_rig(
    client: HeadRushClient,
    spec: dict[str, Any],
    save: bool = True,
    resume_draft: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Create a new rig, read every value back, and save only if they all match.

    Existing rigs are never overwritten: this refuses to run if the name is taken
    or the loaded rig has unsaved edits. If anything fails, nothing is saved.

    With `resume_draft`, a failed build can be retried on the unnamed draft it left
    behind. That overwrites the draft, so it needs an unnamed draft that this server built
    since it started, as the pedal can't tell that apart from a draft someone is working on.

    Creating a rig and placing blocks both finish asynchronously and can undo earlier
    writes, so writes are repeated until they hold through a settle period.

    Blocks the firmware lists but has no object for are refused before anything is written.
    """
    _check_spec(spec)
    name = spec["name"]
    client.require_new_name(name)
    if resume_draft:
        rigs = client.get_properties(RIGS)
        if "loadedName" not in rigs or rigs["loadedName"]:
            raise HeadRushError("resume_draft needs an unnamed draft loaded, and the pedal doesn't report one")
        if not client.own_draft:
            raise HeadRushError(
                "resume_draft only reuses a draft this server built since it started, and there "
                "isn't one. Discard the draft on the pedal, then run create_rig without it."
            )
    else:
        client.require_clean()

    # Everything that can be refused is checked before the pedal changes.
    plan = plan_rig(client, spec)
    expression, scenes = plan.expression, plan.scenes

    if not resume_draft and client.call(RIGS, "makeNewRigConfirm", [-1]) is False:
        raise HeadRushError("The device refused to create a new rig")
    client.own_draft = True

    expected: list[tuple[str, dict[str, Any]]] = [(CHAIN, plan.chain)]
    for entry in spec["blocks"]:
        if plan.params[entry["slot"]]:
            expected.append((block_path(entry["block"]), plan.params[entry["slot"]]))
    if plan.mix:
        expected.append((block_path("Mix"), plan.mix))
    expected += [(FOOTSWITCH, values) for values in plan.switches]
    expected += plan.controls  # After the chain, since the expression pedal can only use its blocks.

    mismatches = _write_until_stable(client, expected, sleep)
    if expression is not None and not mismatches:
        # The pedal only lists a block's expression parameters once it's in the chain.
        mismatches = expression_problems(client, expression)
    saved = False
    if save and not mismatches:
        saved = client.save_as_new(name, sleep)
    client.own_draft = not saved
    warnings = sorted({w for scene in scenes for w in scene_warnings(client, scene)})
    warnings += auto_assign_warnings(client)
    if save and not mismatches and not saved:
        warnings.append(
            f"The pedal didn't confirm saving '{name}'. Check list_rigs before trying again."
        )
    result = {
        "name": name,
        "saved": saved,
        "mismatches": mismatches,
        "warnings": warnings,
        "chain": client.current_chain(),
    }
    if "tempo" in spec:
        result["tempo"] = read_tempo(client)
    if expression is not None:
        result["expression"] = read_expression(client)
        warnings += result["expression"]["warnings"]
    result["status"] = client.status()
    return result


@dataclass
class RigPlan:
    """The writes a spec makes, checked against the pedal. Making one writes nothing."""

    chain: dict[str, Any]
    params: dict[int, dict[str, Any]] = field(default_factory=dict)
    mix: dict[str, Any] = field(default_factory=dict)
    switches: list[dict[str, Any]] = field(default_factory=list)
    scenes: list[dict[str, Any]] = field(default_factory=list)
    controls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    expression: dict[str, dict[str, Any]] | None = None


def plan_rig(
    client: HeadRushClient, spec: dict[str, Any], problems: list[str] | None = None
) -> RigPlan:
    """Check a well-formed spec against the pedal and work out its writes, using only reads.

    Stops at the first problem. With a `problems` list, it adds each problem to the list and
    carries on, so one call reports them all, and leaves the parts with problems out of the plan.
    """

    def attempt(check: Callable[..., Any], *args: Any) -> Any:
        if problems is None:
            return check(*args)
        try:
            return check(*args)
        except HeadRushError as exc:
            problems.append(str(exc))
            return _FAILED

    types = client.get_properties(BLOCKS)["ModuleTypes"]
    wanted = {entry["slot"]: entry for entry in spec["blocks"]}
    plan = RigPlan(chain={"Routing": spec.get("routing", 0)})
    for slot in range(1, 15):
        block = wanted[slot]["block"] if slot in wanted else EMPTY_SLOT
        if block in types:
            plan.chain[f"ModuleType{slot}"] = types.index(block)
        else:
            attempt(_refuse, f"Unknown block: {block}. list_blocks has the names on this pedal.")
    placeable = set()
    for block in sorted({entry["block"] for entry in spec["blocks"]} & set(types)):
        if attempt(client.require_block_object, block) is not _FAILED:
            placeable.add(block)
    attempt(client.validate_values, CHAIN, plan.chain)
    for entry in spec["blocks"]:
        if entry["block"] in placeable:
            values = attempt(
                _merged_params,
                client,
                block_path(entry["block"]),
                entry.get("params"),
                entry.get("display_params"),
            )
            if values is not _FAILED:
                attempt(check_files, client, entry["block"], values)
                plan.params[entry["slot"]] = values
    mix = attempt(_merged_params, client, block_path("Mix"), spec.get("mix"), spec.get("display_mix"))
    if mix is not _FAILED:
        plan.mix = mix
    switches = attempt(footswitch_values, spec)
    for values in [] if switches is _FAILED else switches:
        if attempt(client.validate_values, FOOTSWITCH, values) is not _FAILED:
            plan.switches.append(values)
    plan.scenes = [s["scene"] for s in spec.get("footswitches", {}).values() if "scene" in s]
    for scene in plan.scenes:
        attempt(check_scene_presets, client, scene)
    if "tempo" in spec:
        tempo = attempt(tempo_writes, client, spec["tempo"])
        if tempo is not _FAILED:
            plan.controls.append(tempo)
    if "expression" in spec:
        plan.expression = parse_expression(spec["expression"])
        attempt(check_pedal_params, spec, plan.expression)
        writes = attempt(expression_writes, client, spec["expression"].get("mode"), plan.expression)
        if writes is not _FAILED:
            plan.controls += writes
    return plan


def check_files(client: HeadRushClient, block: str, values: dict[str, Any]) -> None:
    """Refuse a file path, such as a NAM capture or an IR, that isn't on the pedal.

    The pedal accepts a missing path and only reports it in FileMissing, so check first.
    """
    for kind, files in FILE_KINDS.items():
        if block.removesuffix(" 2") not in files.blocks:  # A second instance, like "IR 2"
            continue
        for param in (files.param, f"{files.param}2"):
            path = values.get(param)
            if not isinstance(path, str) or not path:
                continue
            folder, _, name = path.rpartition("/")
            if not folder.startswith(files.folder) or name not in (
                client.call(FILES, "ls", [folder, files.file_type]) or []
            ):
                raise HeadRushError(
                    f"{block} {param}: no file at '{path}' on this pedal. find_models with kind "
                    f"'{kind}' lists the files and their paths."
                )


def check_pedal_params(spec: dict[str, Any], expression: dict[str, dict[str, Any]]) -> None:
    """Refuse a block parameter that an expression pedal also sets.

    The pedal moves an assigned parameter to the pedal's position, so a value set in the spec
    doesn't hold: Wham Pitch set to 0 read back as 100 % (Flex Prime, 5.2).
    """
    for side, config in expression.items():
        for assignment in config["assignments"].values():
            module, param = assignment.get("module"), assignment.get("param")
            for entry in spec["blocks"]:
                given = {**(entry.get("params") or {}), **(entry.get("display_params") or {})}
                if entry["block"] == module and param in given:
                    raise HeadRushError(
                        f"{module} {param} follows expression pedal {side}, which overrides any "
                        "value set here, so leave it out of the block. Set its range with the "
                        "assignment's 'min' and 'max'."
                    )


def check_rig(client: HeadRushClient, spec: Any) -> dict[str, Any]:
    """Check a spec as create_rig would, and show what it would build. Nothing is written.

    `problems` would make create_rig refuse the spec, and `blocked_by` is pedal state that
    would stop it now, like unsaved edits. `unchecked` lists what only building can confirm.
    """
    result: dict[str, Any] = {
        "ok": False, "problems": [], "blocked_by": [], "warnings": [], "unchecked": [], "plan": None,
    }
    try:
        if not isinstance(spec, dict):
            raise HeadRushError(f"A spec must be a JSON object. {_SPEC_HELP}")
        _check_spec(spec)
    except HeadRushError as exc:
        result["problems"].append(str(exc))
        return result
    client.get_properties(RIGS)  # An unreachable pedal is one error, not one per check.
    problems: list[str] = result["problems"]
    try:
        client.require_new_name(spec["name"])
    except HeadRushError as exc:
        problems.append(str(exc))
    try:
        client.require_clean()
    except HeadRushError as exc:
        result["blocked_by"].append(str(exc))
    plan = plan_rig(client, spec, problems)
    result["ok"] = not problems and not result["blocked_by"]
    result["warnings"] = _plan_warnings(client, spec, plan)
    result["unchecked"] = _unchecked(spec)
    result["plan"] = _describe_plan(client, spec, plan)
    return result


def _refuse(message: str) -> None:
    raise HeadRushError(message)


def _plan_warnings(client: HeadRushClient, spec: dict[str, Any], plan: RigPlan) -> list[str]:
    """Explain settings in a spec that the pedal would accept but that wouldn't do anything."""
    warnings = []
    switching = any(
        values.get("Doubling") is True and values.get("DoubleMode") is True
        for values in plan.params.values()
    )
    for number, switch in sorted(spec.get("footswitches", {}).items()):
        scene = switch.get("scene") or {}
        if scene.get("doubling", "nochange") != "nochange" and not switching:
            warnings.append(
                f"Scene {scene['name']} (footswitch {number}) sets 'doubling', but no Amp or Cab "
                "in the spec has Doubling on with DoubleMode set to Switch, so it does nothing."
            )
        if scene.get("path", "nochange") != "nochange" and not spec.get("routing"):
            warnings.append(
                f"Scene {scene['name']} (footswitch {number}) sets 'path', which does nothing on "
                "a Straight Path routing."
            )
    return warnings + auto_assign_warnings(client)


def _unchecked(spec: dict[str, Any]) -> list[str]:
    unchecked = []
    sides = (spec.get("expression") or {}).items()
    if any(
        isinstance(config, dict)
        and any(a.get("module") != UNASSIGNED for a in config.get("assignments") or [])
        for side, config in sides
        if side in ("A", "B")
    ):
        unchecked.append(
            "Expression pedal modules and parameters: the pedal only lists them once the blocks "
            "are in the chain, so create_rig checks them before saving."
        )
    unchecked.append("How it sounds: values can be checked, but only listening can judge the tone.")
    return unchecked


def _describe_plan(client: HeadRushClient, spec: dict[str, Any], plan: RigPlan) -> dict[str, Any]:
    """Show what a spec would build, with values in the units the pedal displays."""
    routing = spec.get("routing", 0)
    chain = []
    for entry in sorted(spec["blocks"], key=lambda entry: entry["slot"]):
        item: dict[str, Any] = {"slot": entry["slot"], "block": entry["block"]}
        if plan.params.get(entry["slot"]):
            item["params"] = shown_values(client, block_path(entry["block"]), plan.params[entry["slot"]])
        if "notes" in entry:
            item["notes"] = entry["notes"]
        chain.append(item)
    described: dict[str, Any] = {
        "name": spec["name"],
        "routing": next((r["name"] for r in ROUTINGS if r["routing"] == routing), routing),
        "chain": chain,
    }
    if plan.mix:
        described["mix"] = shown_values(client, block_path("Mix"), plan.mix)
    for key in ("footswitches", "tempo", "expression"):
        if key in spec:
            described[key] = spec[key]
    return described


def _check_text(value: Any, where: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise HeadRushError(f"{where} must be non-empty text: {value!r}")


def _check_url(value: Any, where: str) -> None:
    if not isinstance(value, str) or not value.startswith("https://") or len(value) <= len("https://"):
        raise HeadRushError(f"{where} must be an https:// link: {value!r}")


def _check_entries(entries: Any, allowed: set[str], required: tuple[str, ...], where: str) -> list[dict[str, Any]]:
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise HeadRushError(f"{where} must be a list of objects. {_SPEC_HELP}")
    for number, entry in enumerate(entries, 1):
        _check_keys(entry, allowed, f"{where} {number}")
        for key in required:
            _check_text(entry.get(key), f"{where} {number} '{key}'")
    return entries


def check_about(about: Any) -> None:
    """Check what a spec records about the tone it recreates. Nothing in it reaches the pedal."""
    if not isinstance(about, dict):
        raise HeadRushError(f"about must be an object. {_SPEC_HELP}")
    _check_keys(about, _ABOUT_KEYS, "about")
    for key in _ABOUT_TEXT:
        if key in about:
            _check_text(about[key], f"about '{key}'")
    for number, gear in enumerate(
        _check_entries(about.get("original_gear", []), _GEAR_KEYS, ("item", "gear"), "about original_gear"), 1
    ):
        if gear.get("certainty") not in CERTAINTY:
            raise HeadRushError(
                f"about original_gear {number} needs a 'certainty' of {list(CERTAINTY)}: "
                f"{gear.get('certainty')!r}"
            )
        if "source" in gear:
            _check_url(gear["source"], f"about original_gear {number} 'source'")
    guitar = about.get("guitar", {})
    if not isinstance(guitar, dict):
        raise HeadRushError(f"about guitar must be an object. {_SPEC_HELP}")
    _check_keys(guitar, _GUITAR_KEYS, "about guitar")
    for key, value in guitar.items():
        if not str(key).startswith("_"):
            _check_text(value, f"about guitar '{key}'")
    _check_entries(about.get("corrections", []), _CORRECTION_KEYS, ("problem", "fix"), "about corrections")
    for number, source in enumerate(
        _check_entries(about.get("sources", []), _SOURCE_KEYS, ("title",), "about sources"), 1
    ):
        _check_url(source.get("url"), f"about sources {number} 'url'")
        if "supports" in source:
            _check_text(source["supports"], f"about sources {number} 'supports'")


def _check_keys(found: Any, allowed: set[str], where: str) -> None:
    """Refuse keys we'd otherwise ignore. Keys starting with _ are comments."""
    unknown = sorted(str(k) for k in found if not str(k).startswith("_") and k not in allowed)
    if unknown:
        raise HeadRushError(
            f"Unknown {where} keys: {unknown}. Allowed: {sorted(allowed)}. {_SPEC_HELP}"
        )


def parse_expression(expression: Any) -> dict[str, dict[str, Any]]:
    """Check a spec's expression pedal settings, and number each side's assignments from 1.

    Assignments are positional, so one meant for box 2 needs an `Unassigned` entry before it.
    """
    if not isinstance(expression, dict):
        raise HeadRushError(f"expression must be an object. {_SPEC_HELP}")
    _check_keys(expression, _EXPRESSION_KEYS, "expression")
    mode = expression.get("mode")
    if mode is not None and mode not in MODE_LIMITS:
        raise HeadRushError(f"Expression mode must be one of {list(MODE_LIMITS)}: {mode!r}")
    sides: dict[str, dict[str, Any]] = {}
    for side in ("A", "B"):
        if side not in expression:
            continue
        config = expression[side]
        if not isinstance(config, dict):
            raise HeadRushError(f"Expression pedal {side} must be an object. {_SPEC_HELP}")
        _check_keys(config, _PEDAL_SIDE_KEYS, f"expression pedal {side}")
        assignments = config.get("assignments", [])
        if not isinstance(assignments, list) or len(assignments) > ASSIGNMENTS:
            raise HeadRushError(
                f"Expression pedal {side} 'assignments' must be a list of up to {ASSIGNMENTS}"
            )
        if assignments and mode is None:
            raise HeadRushError(
                "expression needs a 'mode' when it assigns anything, since each mode uses a "
                f"different number of assignments: {MODE_LIMITS}"
            )
        numbered = {}
        for number, assignment in enumerate(assignments, 1):
            if not isinstance(assignment, dict):
                raise HeadRushError(f"Expression pedal {side} assignment {number} must be an object")
            _check_keys(assignment, _ASSIGNMENT_KEYS, f"expression pedal {side} assignment {number}")
            check_assignment(side, number, assignment, mode)
            numbered[number] = assignment
        sides[side] = {**config, "assignments": numbered}
    return sides


def check_scene(
    number: Any, scene: Any, require_blocks: bool = True, in_spec: bool = False
) -> None:
    """Reject a malformed scene with a readable reason, before touching the pedal.

    In a spec, a scene can also have `notes`, which aren't written to the pedal.
    """
    if str(number) not in {"1", "2", "3", "4", "5", "6"}:
        raise HeadRushError(f"Footswitch must be 1-6: {number!r}")
    if not isinstance(scene, dict):
        raise HeadRushError(f"Scene on footswitch {number} must be an object. {_SPEC_HELP}")
    _check_keys(scene, _SCENE_KEYS | {"notes"} if in_spec else _SCENE_KEYS, f"scene (footswitch {number})")
    if "notes" in scene:
        _check_text(scene["notes"], f"Scene on footswitch {number} 'notes'")
    if not scene.get("name"):
        raise HeadRushError(f"Scene on footswitch {number} needs 'name' and 'blocks'")
    blocks = scene.get("blocks")
    if blocks is None and require_blocks or blocks is not None and not isinstance(blocks, dict):
        raise HeadRushError(f"Scene on footswitch {number} needs 'name' and 'blocks'")
    bad = {s for s in (blocks or {}).values() if s not in _SCENE_STATES}
    if bad:
        raise HeadRushError(
            f"Scene block states must be 'on', 'off' or 'nochange': {sorted(map(str, bad))}"
        )
    for key in ("doubling", "path"):
        if key in scene and scene[key] not in _SCENE_SIDES:
            raise HeadRushError(f"Scene {key} must be 'A', 'B' or 'nochange': {scene[key]!r}")
    presets = scene.get("presets", {})
    if not isinstance(presets, dict) or not all(isinstance(p, str) for p in presets.values()):
        raise HeadRushError(f"Scene presets must map block names to preset names: {presets!r}")
    color = scene.get("color", 0)
    if not isinstance(color, int) or isinstance(color, bool) or not 0 <= color <= _MAX_COLOUR:
        raise HeadRushError(f"Scene color must be 0-{_MAX_COLOUR}: {color!r}")


def check_scene_presets(client: HeadRushClient, scene: dict[str, Any]) -> None:
    """Refuse presets the block doesn't have. 'No Preset' clears a block's recall."""
    for block, preset in (scene.get("presets") or {}).items():
        if preset != _NO_PRESET and preset not in client.call(BLOCKS, "blockPresets", [block]):
            raise HeadRushError(
                f"{block} has no preset named '{preset}'. See list_block_presets."
            )


def scene_warnings(client: HeadRushClient, scene: dict[str, Any]) -> list[str]:
    """Explain scene settings the pedal accepts but that won't do anything."""
    warnings = []
    if scene.get("doubling", "nochange") != "nochange":
        if not client.get_properties(FOOTSWITCH).get("AnySwitchDoubling"):
            warnings.append(
                "No block is switching between A and B, so 'doubling' has no effect. "
                "Set Doubling on and DoubleMode to Switch on an Amp or Cab."
            )
    if scene.get("path", "nochange") != "nochange":
        if not client.get_properties(CHAIN).get("Routing"):
            warnings.append("'path' has no effect on a Straight Path routing.")
    return warnings


def auto_assign_warnings(client: HeadRushClient) -> list[str]:
    """Warn that Auto Assign Footswitches may have put newly placed blocks on free switches.

    Never fails: if the global settings can't be read, there's no warning.
    """
    try:
        auto = client.get_properties(GENERAL_SETTINGS).get("AutoAssignments")
    except HeadRushError:
        return []
    if not auto:
        return []
    return [
        "Auto Assign Footswitches is on in Global Settings > General, so the pedal can assign "
        "newly placed blocks to free footswitches. Check get_footswitches after building."
    ]


def _merged_params(
    client: HeadRushClient,
    path: str,
    params: dict[str, Any] | None,
    shown: dict[str, Any] | None,
) -> dict[str, Any]:
    """Combine a spec's 0-1 values with values given in displayed units."""
    params, shown = params or {}, shown or {}
    repeated = sorted(set(params) & set(shown))
    if repeated:
        raise HeadRushError(f"Set {repeated} on {path} once, in params or in displayed units")
    merged = params | wire_values(client, path, shown) if shown else params
    if merged:
        client.validate_values(path, merged)
    return merged


def _read_scene_state(fs: dict[str, Any], switch: int, prefix: str = "") -> dict[str, Any]:
    """Read one state of a scene. The second state's keys start with State2."""
    states = {value: name for name, value in _SCENE_STATES.items()}
    sides = {value: name for name, value in _SCENE_SIDES.items()}
    blocks = {}
    presets = {}
    for slot in range(1, 15):
        block = fs.get(f"{prefix}Scene{switch}_{slot}_Effect")
        if not block or block == EMPTY_SLOT:
            continue
        blocks[block] = states.get(fs.get(f"{prefix}Scene{switch}_{slot}_Mode"), "nochange")
        preset = fs.get(f"{prefix}Scene{switch}Slot{slot}Preset")
        if preset and preset != _NO_PRESET:
            presets[block] = preset
    return {
        "blocks": blocks,
        "doubling": sides.get(fs.get(f"{prefix}SceneDoubleSwitch{switch}"), "nochange"),
        "path": sides.get(fs.get(f"{prefix}ScenePathSwitch{switch}"), "nochange"),
        "presets": presets,
        "color": fs.get(f"{prefix}MacroColour{switch}"),
        "midi_out": fs.get(f"{prefix}SceneMIDIOut{switch}"),
    }


def read_scene(client: HeadRushClient, switch: int) -> dict[str, Any]:
    """Read a scene in the same shape set_scene and rig specs use."""
    if switch not in range(1, 7):
        raise HeadRushError(f"Footswitch must be 1-6: {switch!r}")
    fs = client.get_properties(FOOTSWITCH)
    if fs.get(f"ModeNew{switch}") != _MODE_SCENE:
        raise HeadRushError(f"Footswitch {switch} isn't a scene")
    scene = {
        "switch": switch,
        "name": fs.get(f"UserFootSwitchText{switch}") or fs.get(f"FootSwitchText{switch}"),
        "active": fs.get(f"SceneActive{switch}"),
        **_read_scene_state(fs, switch),
        "states": fs.get(f"SceneNumberOfStates{switch}"),
    }
    if scene["states"] == 2:
        scene["current_state"] = 2 if fs.get(f"SceneState{switch}") == 1 else 1
        scene["second_state"] = _read_scene_state(fs, switch, "State2")
    return scene


def _check_spec(spec: dict[str, Any]) -> None:
    """Reject malformed specs with a readable reason, before touching the pedal."""
    if "scenes" in spec:
        raise HeadRushError(f"Scenes go under footswitches.<number>.scene. {_SPEC_HELP}")
    _check_keys(spec, _SPEC_KEYS, "spec")
    if not isinstance(spec.get("name"), str) or not spec["name"].strip():
        raise HeadRushError("Spec needs a non-empty 'name'")
    blocks = spec.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        raise HeadRushError("Spec needs a non-empty 'blocks' list")
    slots = []
    for entry in blocks:
        if not isinstance(entry, dict) or "slot" not in entry or "block" not in entry:
            raise HeadRushError(f"Each block needs 'slot' and 'block': {entry!r}")
        _check_keys(entry, _BLOCK_KEYS, f"block ({entry['block']})")
        if "notes" in entry:
            _check_text(entry["notes"], f"Block {entry['block']} 'notes'")
        if not isinstance(entry["slot"], int) or not 1 <= entry["slot"] <= 14:
            raise HeadRushError(f"Slot must be 1-14: {entry['slot']!r}")
        slots.append(entry["slot"])
    if len(slots) != len(set(slots)):
        raise HeadRushError("Spec uses the same slot more than once")
    for number, switch in spec.get("footswitches", {}).items():
        if str(number) not in {"1", "2", "3", "4", "5", "6"}:
            raise HeadRushError(f"Footswitch must be 1-6: {number!r}")
        if not isinstance(switch, dict):
            raise HeadRushError(f"Footswitch {number} must be an object. {_SPEC_HELP}")
        if "scene" in switch:
            _check_keys(switch, {"scene"}, f"footswitch {number}")
            check_scene(number, switch["scene"], in_spec=True)
        elif "module" in switch:
            _check_keys(switch, _STOMP_KEYS, f"footswitch {number}")
            if "notes" in switch:
                _check_text(switch["notes"], f"Footswitch {number} 'notes'")
            if switch["module"] == MIDI_OUT:
                raise HeadRushError("MIDI Out can't be assigned here. Do that on the pedal.")
        else:
            raise HeadRushError(f"Footswitch {number} needs 'module' or 'scene'")
    if "tempo" in spec:
        check_tempo(spec["tempo"])
    if "expression" in spec:
        parse_expression(spec["expression"])
    if "about" in spec:
        check_about(spec["about"])


def _scene_values(
    number: Any, scene: dict[str, Any], slots: dict[str, int], state: int = 1
) -> dict[str, Any]:
    prefix = "State2" if state == 2 else ""

    def slot_of(block: str) -> int:
        if block not in slots:
            raise HeadRushError(f"Scene {scene['name']} uses a block not in the chain: {block}")
        return slots[block]

    # Both states share one switch mode and one label.
    values: dict[str, Any] = {f"ModeNew{number}": _MODE_SCENE} if state == 1 else {}
    values[f"UserFootSwitchText{number}"] = scene["name"]
    if scene.get("blocks") is not None:
        for slot in slots.values():
            values[f"{prefix}Scene{number}_{slot}_Mode"] = _NO_CHANGE
        for block, wanted in scene["blocks"].items():
            values[f"{prefix}Scene{number}_{slot_of(block)}_Mode"] = _SCENE_STATES[wanted]
    for block, preset in (scene.get("presets") or {}).items():
        values[f"{prefix}Scene{number}Slot{slot_of(block)}Preset"] = preset
    if "doubling" in scene:
        values[f"{prefix}SceneDoubleSwitch{number}"] = _SCENE_SIDES[scene["doubling"]]
    if "path" in scene:
        values[f"{prefix}ScenePathSwitch{number}"] = _SCENE_SIDES[scene["path"]]
    if "color" in scene:
        values[f"{prefix}MacroColour{number}"] = scene["color"]
    return values


def footswitch_values(spec: dict[str, Any], state: int = 1) -> list[dict[str, Any]]:
    """Turn a spec's footswitches into property writes, one dict per switch.

    A switch is either a stomp (`module`) or a scene (`scene`). A scene's `blocks`
    replaces its whole on/off map, and blocks it doesn't list become no change.
    Other scene settings are only written when present.
    """
    slots = {entry["block"]: entry["slot"] for entry in spec["blocks"]}
    result = []
    for number, switch in sorted(spec.get("footswitches", {}).items()):
        if "scene" in switch:
            values = _scene_values(number, switch["scene"], slots, state)
        else:
            values = {
                f"ModeNew{number}": switch.get("mode", _MODE_TOGGLE),
                f"Module{number}": switch["module"],
                f"Operation{number}": (
                    "" if switch["module"] == UNASSIGNED else switch.get("operation", "On")
                ),
                f"UserFootSwitchText{number}": switch.get("name", ""),
            }
        result.append(values)
    return result


def _write_until_stable(
    client: HeadRushClient,
    expected: list[tuple[str, dict[str, Any]]],
    sleep: Callable[[float], None],
) -> list[str]:
    """Write values, then rewrite whatever didn't stick until a full pass holds."""
    pending = expected
    steps = _steps(client, expected)
    for _ in range(_ATTEMPTS):
        for path, values in pending:
            # One write per key, in the order the official editor uses.
            for key, value in values.items():
                client.set_properties(path, {key: value})
        sleep(_SETTLE_SECONDS)
        pending = _differences(client, expected, steps)
        if not pending:
            return []
    return find_mismatches(client, expected, steps)


def _steps(
    client: HeadRushClient, expected: list[tuple[str, dict[str, Any]]]
) -> dict[tuple[str, str], float]:
    """Work out each float parameter's grid step from the schema, one meta read per object.

    The pedal is reported to snap a written number to its grid, so it can read back a little
    off. Only objects with float values being verified are read, and a step that can't be
    worked out leaves the fixed tolerance in place.
    """
    steps: dict[tuple[str, str], float] = {}
    seen: set[str] = set()
    for path, values in expected:
        floats = [k for k, v in values.items() if isinstance(v, float)]
        if not floats or path in seen:
            continue
        seen.add(path)
        try:
            properties = client.get_meta(path).get("properties") or {}
        except HeadRushError:
            continue
        for key in floats:
            step = _wire_step(properties.get(key) or {}, values[key])
            if step is not None:
                steps[(path, key)] = step
    return steps


def _differences(
    client: HeadRushClient,
    expected: list[tuple[str, dict[str, Any]]],
    steps: dict[tuple[str, str], float] | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    steps = steps or {}
    pending = []
    for path, values in expected:
        actual = client.get_properties(path)
        wrong = {
            k: v for k, v in values.items() if not _same(actual.get(k), v, steps.get((path, k)))
        }
        if wrong:
            pending.append((path, wrong))
    return pending


def _same(got: Any, wanted: Any, step: float | None = None) -> bool:
    if isinstance(wanted, float):
        # Allow a whole grid step, not half: snapping is community-documented, and nobody
        # has reported whether the pedal rounds to the nearest step or down.
        tolerance = max(_TOLERANCE, step or 0)
        return isinstance(got, (int, float)) and abs(got - wanted) <= tolerance
    return got == wanted


def find_mismatches(
    client: HeadRushClient,
    expected: list[tuple[str, dict[str, Any]]],
    steps: dict[tuple[str, str], float] | None = None,
) -> list[str]:
    """List values that didn't read back. Floats may differ by up to one grid step."""
    if steps is None:
        steps = _steps(client, expected)
    problems = []
    for path, values in _differences(client, expected, steps):
        actual = client.get_properties(path)
        problems += [f"{path}.{k}: wanted {v!r}, got {actual.get(k)!r}" for k, v in values.items()]
    return problems
