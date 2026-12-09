"""Search Tone3000 and download NAM models to the pedal, through the pedal's own Tone3000 login.

The pedal makes these requests itself, as the official editor's Tone3000 browser does, so this
server holds no Tone3000 credentials. If the pedal isn't signed in, sign in from the official
editor. Titles, descriptions and tags come from Tone3000 users, so treat them as untrusted text.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from .catalog import FILE_KINDS
from .client import FILES, TONE3000, HeadRushClient, HeadRushError

# Where the editor saves downloads, as a path under the NAM root.
FOLDER = "Neural Amp Modeler/Tone 3000"
_NAM = FILE_KINDS["nam"]
# The editor's sort modes, filters and page size.
SORTS = {"trending": 0, "newest": 1, "oldest": 2, "most_downloads": 3}
GEAR = ("amp", "full-rig", "pedal", "outboard")
SIZES = ("standard", "lite", "feather", "nano")
ARCHITECTURES = {"A1": 1, "A2": 2}
_MAX_PAGE_SIZE = 25
_DESCRIPTION_CHARS = 300
# The editor replaces these in a download's name, and cuts it to 200 characters.
_INVALID_NAME = re.compile(r'[<>:"/\\|?*]')
_MAX_NAME = 200
_MODEL_HOST = "tone3000.com"
_CONFIRM_ATTEMPTS = 20
_CONFIRM_SECONDS = 1.0


def _result(reply: Any) -> Any:
    """Unwrap the pedal's {success, result, errorMessage} reply, as the editor does."""
    try:
        body = json.loads(reply) if isinstance(reply, str) else reply
    except ValueError:
        raise HeadRushError("Tone3000's reply through the pedal wasn't JSON") from None
    if not isinstance(body, dict) or not body.get("success"):
        reason = body.get("errorMessage") if isinstance(body, dict) else None
        raise HeadRushError(
            f"Tone3000 request failed: {reason or 'no reason given'}. If the pedal isn't signed "
            "in to Tone3000, sign in from the official editor."
        )
    return body.get("result")


def _names(items: Any) -> list[str]:
    return [i["name"] for i in items or [] if isinstance(i, dict) and isinstance(i.get("name"), str)]


def _tone(tone: dict[str, Any]) -> dict[str, Any]:
    description = tone.get("description") or ""
    if len(description) > _DESCRIPTION_CHARS:
        description = description[:_DESCRIPTION_CHARS] + "..."
    return {
        "id": tone.get("id"),
        "title": tone.get("title"),
        "url": tone.get("url"),
        "gear": tone.get("gear"),
        "format": tone.get("format"),
        "makes": _names(tone.get("makes")),
        "tags": _names(tone.get("tags")),
        "license": tone.get("license"),
        "models": {"A1": tone.get("a1_models_count"), "A2": tone.get("a2_models_count")},
        "downloads": tone.get("downloads_count"),
        "description": description,
    }


def _choice(value: str, options: Any, what: str) -> str:
    if value not in options:
        raise HeadRushError(f"Unknown {what} '{value}'. Use one of: {', '.join(options)}")
    return value


def search(
    client: HeadRushClient,
    query: str = "",
    gear: list[str] | None = None,
    sizes: list[str] | None = None,
    architecture: str = "A2",
    calibrated: bool = False,
    sort: str = "trending",
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    """Search Tone3000 the way the editor's browser does."""
    gear = [_choice(g, GEAR, "gear") for g in gear or []]
    sizes = [_choice(s, SIZES, "size") for s in sizes or []]
    _choice(architecture, ARCHITECTURES, "architecture")
    _choice(sort, SORTS, "sort")
    if page < 1 or not 1 <= page_size <= _MAX_PAGE_SIZE:
        raise HeadRushError(f"page must be 1 or more, and page_size 1-{_MAX_PAGE_SIZE}")
    request = {
        "filters": {
            "architecture": ARCHITECTURES[architecture],
            "calibrated": calibrated,
            "gear": gear,
            "sizes": sizes,
        },
        "page": page,
        "pageSize": page_size,
        "query": query,
        "sortMode": SORTS[sort],
        "feedMode": "browse",
    }
    result = _result(client.call(TONE3000, "searchTones", [json.dumps(request)])) or {}
    return {
        "total": result.get("total"),
        "page": result.get("page"),
        "total_pages": result.get("total_pages"),
        "tones": [_tone(t) for t in result.get("tones") or [] if isinstance(t, dict)],
    }


def _fetch_models(client: HeadRushClient, tone_id: int) -> dict[str, list[dict[str, Any]]]:
    """Fetch a tone's models for both architectures, as the editor's detail view does."""
    models = {}
    for name, number in ARCHITECTURES.items():
        request = json.dumps({"toneId": tone_id, "architecture": number})
        result = _result(client.call(TONE3000, "fetchModels", [request]))
        models[name] = [m for m in result or [] if isinstance(m, dict)]
    return models


def models(client: HeadRushClient, tone_id: int) -> dict[str, Any]:
    """List a tone's downloadable models by architecture."""
    found = _fetch_models(client, tone_id)
    return {
        "tone_id": tone_id,
        **{
            arch: [{"id": m.get("id"), "name": m.get("name"), "calibrated": m.get("calibrated")} for m in items]
            for arch, items in found.items()
        },
    }


def _installed(client: HeadRushClient) -> list[str]:
    """List files in the Tone3000 folder. A folder that doesn't exist yet lists nothing."""
    files = client.call(FILES, "ls", [FOLDER, _NAM.file_type])
    return [f for f in files or [] if isinstance(f, str)]


def _stem(file_name: str) -> str:
    return file_name.rsplit(".", 1)[0] if "." in file_name else file_name


def file_name_for(name: str) -> str:
    """Clean a name for the pedal's file system the way the editor does."""
    cleaned = _INVALID_NAME.sub("X", name).strip()[:_MAX_NAME]
    if not cleaned:
        raise HeadRushError("A download needs a name")
    return cleaned


def download(
    client: HeadRushClient,
    tone_id: int,
    model_id: int,
    name: str = "",
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Save one Tone3000 model to the pedal, refusing a name that's taken.

    The model's address comes from Tone3000's own model list, never from the caller. A file
    only counts as downloaded once the pedal lists it.
    """
    client.require_writes()
    found = _fetch_models(client, tone_id)
    model = next((m for items in found.values() for m in items if m.get("id") == model_id), None)
    if model is None:
        ids = [m.get("id") for items in found.values() for m in items]
        raise HeadRushError(f"Tone {tone_id} has no model {model_id}. Its models: {ids}")
    url = model.get("url")
    parsed = urlparse(url if isinstance(url, str) else "")
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not (host == _MODEL_HOST or host.endswith("." + _MODEL_HOST)):
        raise HeadRushError(f"Model {model_id} doesn't have a Tone3000 download address")
    file_name = file_name_for(name or model.get("name") or "")
    taken = {_stem(f).lower() for f in _installed(client)}
    if file_name.lower() in taken:
        raise HeadRushError(f"'{file_name}' is already in {FOLDER}. Pick another name.")
    _result(client.call(TONE3000, "downloadModelToDevice", [model_id, url, file_name]))
    for _ in range(_CONFIRM_ATTEMPTS):
        try:
            match = next((f for f in _installed(client) if _stem(f).lower() == file_name.lower()), None)
        except HeadRushError:
            match = None
        if match:
            return {
                "downloaded": True,
                "file": f"{FOLDER}/{match}",
                "block": _NAM.blocks[0],
                "param": _NAM.param,
            }
        sleep(_CONFIRM_SECONDS)
    return {
        "downloaded": False,
        "name": file_name,
        "warning": (
            f"The pedal accepted the download but didn't list '{file_name}' in time. Check "
            "find_models with kind 'nam' before trying again."
        ),
    }
