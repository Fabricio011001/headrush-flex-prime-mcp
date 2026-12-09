"""Convert between the pedal's normalized 0-1 values and the units it displays."""

from __future__ import annotations

from collections.abc import Callable
from math import log, sqrt
from typing import Any

from .client import HeadRushClient, PolicyError

_EXPONENTIAL = 6
_REVERB_TIME = 10
_INFINITE_AT = 0.9900000095367432  # The editor's Math.fround(.99): above this shows as Inf.
# The official editor's curves by normalizeAlgo, as (0-1 to displayed, displayed to 0-1).
# 0 is linear. Reverb time (10) only holds up to _INFINITE_AT, so check for Inf first.
_CURVES: dict[int, tuple[Callable[[float, float, float], float], ...]] = {
    0: (lambda v, lo, hi: lo + (hi - lo) * v, lambda d, lo, hi: (d - lo) / (hi - lo)),
    5: (lambda v, lo, hi: lo + (hi - lo) * v * v, lambda d, lo, hi: sqrt((d - lo) / (hi - lo))),
    _EXPONENTIAL: (
        lambda v, lo, hi: lo * (hi / lo) ** v,
        lambda d, lo, hi: log(d / lo) / log(hi / lo),
    ),
    _REVERB_TIME: (lambda v, lo, hi: (0.45 + v) / (1 - v), lambda d, lo, hi: (d - 0.45) / (1 + d)),
}
_RANGE_SLACK = 1e-5  # Schema limits are 32-bit floats, so 3.2 can be just under a 3.2 minimum.


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _usable_curve(schema: dict[str, Any]) -> tuple[Any, float, float] | None:
    """Return a number's curve and displayed range, or None if it can't be converted."""
    curve = _CURVES.get((schema.get("x-options") or {}).get("normalizeAlgo") or 0)
    low, high = schema.get("minimum"), schema.get("maximum")
    if curve is None or not _is_number(low) or not _is_number(high) or low == high:
        return None
    if curve is _CURVES[_EXPONENTIAL] and (low <= 0 or high <= 0):
        return None
    return curve, low, high


def to_display(schema: dict[str, Any], value: Any) -> Any:
    """Show a stored value as the pedal does: a number with its unit, or an option's name.

    A number with a curve this server doesn't know stays as its 0-1 value.
    """
    options = schema.get("x-options") or {}
    names = options.get("strings") or []
    if schema.get("type") == "boolean":
        return names[int(value)] if isinstance(value, bool) and len(names) == 2 else value
    if schema.get("type") == "integer":
        return names[value] if isinstance(value, int) and 0 <= value < len(names) else value
    if schema.get("type") != "number" or not _is_number(value):
        return value
    if options.get("normalizeAlgo") == _REVERB_TIME and value > _INFINITE_AT:
        return "Inf"
    usable = _usable_curve(schema)
    if usable is None:
        return value
    curve, low, high = usable
    shown = curve[0](value, low, high)
    try:
        return options["format"] % shown
    except (KeyError, TypeError, ValueError):  # Some firmware formats, like "%.0f %", are invalid.
        return f"{round(shown, 2):g}"


def display_number(schema: dict[str, Any], value: Any, digits: int = 2) -> Any:
    """Return a stored 0-1 number in displayed units, as a number. Others stay as they are."""
    usable = _usable_curve(schema) if schema.get("type") == "number" else None
    if usable is None or not _is_number(value):
        return value
    curve, low, high = usable
    return round(curve[0](value, low, high), digits)


def to_wire(path: str, key: str, value: Any, schema: dict[str, Any] | None) -> Any:
    """Turn a displayed value into what the pedal stores. Refuses what it can't convert."""
    if schema is None:
        return value  # set_properties reports the unknown name.
    where = f"{path}.{key}"
    options = schema.get("x-options") or {}
    names = options.get("strings") or []
    if schema.get("type") == "boolean" and isinstance(value, str):
        if len(names) != 2 or names.count(value) != 1:
            raise PolicyError(f"'{value}' isn't an option of {where}. Use its name from describe_block.")
        return bool(names.index(value))
    if schema.get("type") == "integer" and names:
        # Option names can be digits, so "2" can be index 1: a number here means a name too.
        if names.count(str(value)) != 1:
            raise PolicyError(f"'{value}' isn't an option of {where}. Use its name from describe_block.")
        return names.index(str(value))
    if schema.get("type") != "number":
        return value
    if options.get("normalizeAlgo") == _REVERB_TIME and str(value).lower() == "inf":
        return 1.0
    usable = _usable_curve(schema)
    if usable is None:
        raise PolicyError(f"Can't convert {where} from displayed units. Use its 0-1 value.")
    if not _is_number(value):
        raise PolicyError(f"Invalid value {value!r} for {where}: expected a number")
    curve, low, high = usable
    bottom, top = min(low, high), max(low, high)
    slack = (top - bottom) * _RANGE_SLACK
    if not bottom - slack <= value <= top + slack:
        raise PolicyError(f"{where} must be between {bottom:g} and {top:g}: {value!r}")
    inside = min(max(value, bottom), top)
    return float(min(max(curve[1](inside, low, high), 0.0), 1.0))


def display_values(client: HeadRushClient, path: str) -> dict[str, Any]:
    """Read an object's values as the pedal displays them."""
    return shown_values(client, path, client.get_properties(path))


def shown_values(client: HeadRushClient, path: str, values: dict[str, Any]) -> dict[str, Any]:
    """Show stored values, such as ones about to be written, as the pedal would display them."""
    properties = client.get_meta(path).get("properties") or {}
    return {key: to_display(properties.get(key) or {}, value) for key, value in values.items()}


def wire_values(client: HeadRushClient, path: str, values: dict[str, Any]) -> dict[str, Any]:
    """Convert displayed values to stored ones, using the object's schema."""
    properties = client.get_meta(path).get("properties") or {}
    return {key: to_wire(path, key, value, properties.get(key)) for key, value in values.items()}


def _wire_step(schema: dict[str, Any], wanted: float) -> float | None:
    """Return one grid step around a 0-1 value, in 0-1 units, or None if it can't be worked out.

    The schema's grid is in displayed units, such as 0.1 dB, so it depends on the range and curve.
    """
    options = schema.get("x-options") or {}
    grid = options.get("grid")
    usable = _usable_curve(schema)
    if usable is None or not _is_number(grid) or grid <= 0:
        return None
    if options.get("normalizeAlgo") == _REVERB_TIME and wanted > _INFINITE_AT:
        return None
    (from_wire, from_display), low, high = usable
    bottom, top = min(low, high), max(low, high)  # Some ranges run backwards, like 3 to -3.
    display = from_wire(wanted, low, high)
    return max(
        abs(from_display(min(display + grid, top), low, high) - wanted),
        abs(from_display(max(display - grid, bottom), low, high) - wanted),
    )
