"""The rig's expression pedal and tempo, from Hardware Assign: read them and build checked writes.

Both are saved with the rig (User Guide p.30, p.33). Writes go one key at a time, in the order
the official editor uses: a mode first, then each assignment's module before its parameter.
"""

from __future__ import annotations

from typing import Any

from .client import MASTER_TEMPO, PEDAL1, PEDALS, RIG, HeadRushClient, HeadRushError
from .units import display_number, to_display, wire_values

UNASSIGNED = "Unassigned"
ASSIGNMENTS = 4
SIDES = tuple(PEDALS)
# How many assignments each side uses in each mode (User Guide p.33).
MODE_LIMITS = {"Classic": 1, "Advanced": 4, "Auto-Engage": 2}
_MAX_COLOUR = 13
_MIN_COLOUR = -1
_GUIDE = "User Guide p.33"


def check_assignment(
    side: str, number: int, assignment: dict[str, Any], mode: Any, require_module: bool = True
) -> None:
    """Refuse a malformed assignment, or one the mode doesn't use, before touching the pedal.

    Without `require_module`, an assignment can change just its range or color.
    """
    where = f"Expression pedal {side} assignment {number}"
    module = assignment.get("module")
    if (module is not None or require_module) and (not isinstance(module, str) or not module):
        raise HeadRushError(f"{where} needs a 'module', such as a block in the chain, or '{UNASSIGNED}'")
    if module not in (None, UNASSIGNED):
        if not isinstance(assignment.get("param"), str) or not assignment["param"]:
            raise HeadRushError(f"{where} needs a 'param'. list_expression_pedal_actions has the options")
        limit = MODE_LIMITS.get(mode, ASSIGNMENTS) if isinstance(mode, str) else ASSIGNMENTS
        if number > limit:
            raise HeadRushError(
                f"{where}: {mode} mode uses {limit} assignment{'s' if limit > 1 else ''} per side "
                f"({_GUIDE}). Use Advanced for up to {ASSIGNMENTS}."
            )
    for key in ("min", "max"):
        value = assignment.get(key)
        if value is not None and (
            not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 100
        ):
            raise HeadRushError(f"{where}: '{key}' must be a percentage from 0 to 100: {value!r}")
    color = assignment.get("color")
    if color is not None and (
        not isinstance(color, int) or isinstance(color, bool) or not _MIN_COLOUR <= color <= _MAX_COLOUR
    ):
        raise HeadRushError(f"{where}: 'color' must be {_MIN_COLOUR}-{_MAX_COLOUR}: {color!r}")


def _assignment_values(number: int, assignment: dict[str, Any]) -> dict[str, Any]:
    """Return displayed values for one assignment, module before parameter as the editor writes."""
    values: dict[str, Any] = {}
    if "module" in assignment:
        module = assignment["module"]
        values[f"Module{number}"] = module
        values[f"Param{number}"] = "" if module == UNASSIGNED else assignment["param"]
    if assignment.get("min") is not None:
        values[f"Min{number}"] = assignment["min"]
    if assignment.get("max") is not None:
        values[f"Max{number}"] = assignment["max"]
    if assignment.get("color") is not None:
        values[f"AssignmentColour{number}"] = assignment["color"]
    return values


def expression_writes(
    client: HeadRushClient,
    mode: str | None,
    sides: dict[str, dict[str, Any]],
) -> list[tuple[str, dict[str, Any]]]:
    """Turn expression settings into checked writes, converted from displayed units.

    `sides` maps "A" and "B" to `assignments` by number, `off_position` and `off_delay_ms`.
    Min and max are percentages, and the off delay is in milliseconds. Nothing is written here.
    """
    shown: dict[str, dict[str, Any]] = {side: {} for side in SIDES}
    if mode is not None:
        shown["A"]["PedalMode"] = mode  # Shared by both sides, and only on Pedal1.
    for side, config in sides.items():
        for number, assignment in sorted((config.get("assignments") or {}).items()):
            shown[side] |= _assignment_values(number, assignment)
        if config.get("off_position") is not None:
            shown[side]["AutoEngageMode"] = config["off_position"]
        if config.get("off_delay_ms") is not None:
            shown[side]["AutoEngageDelay"] = config["off_delay_ms"]
    writes = []
    for side, values in shown.items():
        if values:
            path = PEDALS[side]
            wired = wire_values(client, path, values)
            client.validate_values(path, wired)
            writes.append((path, wired))
    return writes


def assignment_problems(
    client: HeadRushClient, side: str, number: int, assignment: dict[str, Any]
) -> list[str]:
    """Check a module and parameter against what the pedal offers for the loaded chain.

    The pedal only offers modules in the loaded chain, and lists no parameters for a block
    that isn't in it, so this only works once the chain is in place.
    """
    module, path = assignment["module"], PEDALS[side]
    if module == UNASSIGNED:
        return []
    where = f"Expression pedal {side} assignment {number}"
    modules = client.get_properties(path).get(f"ModuleList{number}") or []
    if module not in modules:
        return [f"{where} can't control '{module}'. Options: {modules}"]
    params = client.call(path, "paramList", [number - 1, module])
    if isinstance(params, list) and assignment["param"] not in params:
        return [f"{where}: '{module}' has no expression parameter '{assignment['param']}'. Options: {params}"]
    return []


def expression_problems(
    client: HeadRushClient, sides: dict[str, dict[str, Any]]
) -> list[str]:
    problems = []
    for side, config in sides.items():
        for number, assignment in sorted((config.get("assignments") or {}).items()):
            problems += assignment_problems(client, side, number, assignment)
    return problems


def current_mode(client: HeadRushClient) -> Any:
    """Return the expression pedal mode by name, or its raw value if the schema has no names."""
    properties = client.get_meta(PEDAL1).get("properties") or {}
    return to_display(properties.get("PedalMode") or {}, client.get_properties(PEDAL1).get("PedalMode"))


def _read_side(values: dict[str, Any], properties: dict[str, Any]) -> dict[str, Any]:
    assignments = []
    for number in range(1, ASSIGNMENTS + 1):
        module = values.get(f"Module{number}") or UNASSIGNED
        entry: dict[str, Any] = {"module": module}
        if module != UNASSIGNED:
            entry |= {
                "param": values.get(f"Param{number}"),
                "min": display_number(properties.get(f"Min{number}") or {}, values.get(f"Min{number}"), 1),
                "max": display_number(properties.get(f"Max{number}") or {}, values.get(f"Max{number}"), 1),
                "color": values.get(f"AssignmentColour{number}"),
            }
        assignments.append(entry)
    while assignments and assignments[-1]["module"] == UNASSIGNED:
        assignments.pop()
    return {
        "assignments": assignments,
        "off_position": to_display(properties.get("AutoEngageMode") or {}, values.get("AutoEngageMode")),
        "off_delay_ms": display_number(properties.get("AutoEngageDelay") or {}, values.get("AutoEngageDelay"), 0),
        "controlled_slots": [slot for slot in range(1, 15) if values.get(f"SlotIsControlled{slot}")],
    }


def read_expression(client: HeadRushClient) -> dict[str, Any]:
    """Read both sides of the expression pedal in the shape rig specs use, with warnings."""
    result: dict[str, Any] = {}
    pedal1: dict[str, Any] = {}
    meta1: dict[str, Any] = {}
    for side, path in PEDALS.items():
        values = client.get_properties(path)
        properties = client.get_meta(path).get("properties") or {}
        if path == PEDAL1:
            pedal1, meta1 = values, properties
        result[side] = _read_side(values, properties)
    mode = to_display(meta1.get("PedalMode") or {}, pedal1.get("PedalMode"))
    selected = to_display(meta1.get("PedalAssignment") or {}, pedal1.get("PedalAssignment"))
    return {
        "mode": mode,
        **result,
        "selected": selected,
        "external_pedal_mode": pedal1.get("ExternalPedalMode"),
        "warnings": _warnings(mode, selected, result),
    }


def _warnings(mode: Any, selected: Any, sides: dict[str, dict[str, Any]]) -> list[str]:
    warnings = []
    limit = MODE_LIMITS.get(mode) if isinstance(mode, str) else None
    for side, config in sides.items():
        for number, entry in enumerate(config["assignments"], 1):
            if limit is not None and number > limit and entry["module"] != UNASSIGNED:
                warnings.append(
                    f"Expression pedal {side} assignment {number} is set, but {mode} mode only "
                    f"uses {limit} per side ({_GUIDE})."
                )
    other = {"A": "B", "B": "A"}.get(selected) if isinstance(selected, str) else None
    if other and not sides[selected]["assignments"] and sides[other]["assignments"]:
        warnings.append(
            f"Pedal {selected} is selected and has nothing assigned. Press the toe switch to select "
            f"{other}. The selection is saved with the rig ({_GUIDE}), and this server can't change it."
        )
    return warnings


def check_tempo(tempo: Any) -> None:
    """A rig's tempo is a BPM, which makes it Fixed, or "current" to follow the global tempo."""
    if isinstance(tempo, str):
        if tempo.lower() != "current":
            raise HeadRushError(f"tempo must be a BPM number, for Fixed, or 'current': {tempo!r}")
    elif not isinstance(tempo, (int, float)) or isinstance(tempo, bool):
        raise HeadRushError(f"tempo must be a BPM number, for Fixed, or 'current': {tempo!r}")


def tempo_writes(client: HeadRushClient, tempo: Any) -> tuple[str, dict[str, Any]]:
    """Return the checked write for a tempo. Fixed is written before its BPM, as in the editor."""
    check_tempo(tempo)
    if isinstance(tempo, str):
        shown: dict[str, Any] = {"TempoFromMaster": "Current"}
    else:
        shown = {"TempoFromMaster": "Fixed", "Tempo": tempo}
    values = wire_values(client, RIG, shown)
    client.validate_values(RIG, values)
    return RIG, values


def read_tempo(client: HeadRushClient) -> dict[str, Any]:
    """Read the rig's tempo setting, its own BPM and the global tempo it follows when Current."""
    values = client.get_properties(RIG)
    properties = client.get_meta(RIG).get("properties") or {}
    mode = to_display(properties.get("TempoFromMaster") or {}, values.get("TempoFromMaster"))
    bpm = display_number(properties.get("Tempo") or {}, values.get("Tempo"))
    try:
        master = client.get_properties(MASTER_TEMPO)
        master_meta = client.get_meta(MASTER_TEMPO).get("properties") or {}
        current = display_number(master_meta.get("Tempo") or {}, master.get("Tempo"))
    except HeadRushError:
        current = None
    fixed = values.get("TempoFromMaster") is False
    return {"mode": mode, "bpm": bpm, "current_bpm": current, "effective_bpm": bpm if fixed else current}
