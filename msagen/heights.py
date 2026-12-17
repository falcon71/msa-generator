"""Obstacle classification and height parsing from OSM tags."""

import re
from collections.abc import Mapping

from msagen.types import OBSTACLE_TYPES

__all__ = [
    "MAX_HEIGHT_M",
    "OBSTACLE_TYPES",
    "classify",
    "parse_ele",
    "parse_height",
    "levels",
    "is_tall_building",
]

FEET_TO_M = 0.3048
PARSE_LIMIT_M = 900.0  # a height tag above this is not read at all
ELE_RANGE_M = (-500.0, 9000.0)  # a summit elevation outside this is not read at all

# Plausibility caps per type, at or a little above the tallest known structure of
# each kind. OSM carries absurd tags (a 900 m "building"); collection treats a
# height above its type's cap as unknown.
MAX_HEIGHT_M: dict[str, float] = {
    "building": 830.0,
    "chimney": 420.0,
    "communications_tower": 640.0,
    "mast": 630.0,
    "tower": 640.0,
    "wind_turbine": 370.0,
    "power_tower": 390.0,
    "aerialway_pylon": 220.0,
}

_HEIGHT = re.compile(r"^(\d+(?:[.,]\d+)?)\s*(m|ft|')?$", re.IGNORECASE)
_ELE = re.compile(r"^(-?\d+(?:[.,]\d+)?)\s*(m|ft|')?$", re.IGNORECASE)
_LEVELS = re.compile(r"^\d+(?:[.,]\d+)?$")


def classify(tags: Mapping[str, str]) -> str | None:
    if tags.get("power") == "generator" and tags.get("generator:source") == "wind":
        return "wind_turbine"
    if tags.get("power") == "tower":
        return "power_tower"
    if tags.get("aerialway") == "pylon":
        return "aerialway_pylon"
    man_made = tags.get("man_made")
    if man_made in ("mast", "communications_tower", "tower", "chimney"):
        return man_made
    # Simple 3D Buildings carry the tall parts as `building:part`, often without
    # a `building` key; a skyscraper's outline may only have its level count.
    for key in ("building", "building:part"):
        value = tags.get(key)
        if value is not None and value != "no":
            return "building"
    return None


def _meters(pattern: re.Pattern, value: str | None) -> float | None:
    """The number in `value` in meters (feet converted), or None if it does not match."""
    if value is None:
        return None
    match = pattern.match(value.strip())
    if match is None:
        return None
    number = float(match.group(1).replace(",", "."))
    unit = (match.group(2) or "m").lower()
    return number * FEET_TO_M if unit in ("ft", "'") else number


def parse_height(value: str | None) -> float | None:
    """Height in meters, or None for anything unparseable or implausible."""
    meters = _meters(_HEIGHT, value)
    if meters is None or meters <= 0 or meters > PARSE_LIMIT_M:
        return None
    return meters


def parse_ele(value: str | None) -> float | None:
    """Elevation (`ele`) in meters by the height rules, signed and without the
    obstacle cap; None if unparseable or outside ELE_RANGE_M. A plain number is
    meters, so feet without a unit ("29032") fall outside the range."""
    meters = _meters(_ELE, value)
    low, high = ELE_RANGE_M
    if meters is None or not low <= meters <= high:
        return None
    return meters


def levels(tags: Mapping[str, str]) -> float | None:
    """The number of floors in `building:levels`, or None if absent or unusable."""
    raw = tags.get("building:levels")
    if raw is None or _LEVELS.match(raw.strip()) is None:
        return None
    number = float(raw.strip().replace(",", "."))
    return number if number > 0 else None


def is_tall_building(
    tags: Mapping[str, str], min_height_m: float, min_levels: int
) -> bool:
    height = parse_height(tags.get("height"))
    if height is not None and height >= min_height_m:
        return True
    floors = levels(tags)
    return floors is not None and floors >= min_levels
