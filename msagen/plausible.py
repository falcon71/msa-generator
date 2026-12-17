"""Plausibility of claimed obstacle heights and peak elevations: rules only, no I/O.

OSM heights are typed in by hand: feet, centimeters, the ground elevation, or a floor
count end up in `height`. A wrong tall object raises its whole sector, so a tall
claim needs support before it counts. A doubted height counts as unknown, or is
replaced where the tags tell what was meant.

A peak may well stand above the terrain model, which smooths summits and is far too
low where it was filled from other sources; how far depends on that filling.
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from msagen.heights import FEET_TO_M, MAX_HEIGHT_M

HEIGHT_MISFIT = "height does not fit the floors"
UNSUPPORTED = "tall building without support"
FLOOR_COUNT = "implausible floor count"
ABOVE_CAP = "above the tallest known structure"
TURBINE_ON_LAND = "turbine taller than any on land"
ROTOR_MISFIT = "height does not fit the rotor"
GROUND_ELEVATION = "height equals the ground elevation"
TOO_HIGH = "too high above the terrain"
FEET_AS_METERS = "feet entered as meters"

# What makes a tall claim stand. A weak support (a name, a neighbor) says that there is
# something tall, not that the number in the `height` tag is its height. A height derived
# from the floors is no such number, so it is never weak.
STRONG = "strong"
WEAK = "weak"

# Buildings
JUDGED_FROM_M = 150.0  # a lower claim is never judged
VERY_TALL_M = 400.0  # above this the rules are stricter
M_PER_FLOOR = (2.2, 8.0)  # height and floors fit within this range
MAX_M_PER_FLOOR_VERY_TALL = 6.5
CATHEDRAL_FLOORS = 10  # a notable building with fewer floors may be all nave and spire
MAX_FLOORS = 60.0  # a floor count stands by itself up to this
MOST_FLOORS = 170.0  # no building has more: a higher count is no floor count
SUPPORT_SHARE = 0.5  # a supporting neighbor has at least this share of the height
SUPPORT_REACH_M = 1000.0
SUPPORT_REACH_VERY_TALL_M = 100.0

# Other obstacles
SEA_LEVEL_M = 5.0  # turbines on higher ground stand on land
MAX_TURBINE_ON_LAND_M = 260.0
MAX_TURBINE_AT_SEA_M = 320.0
ROTOR_JUDGED_ABOVE_M = 200.0  # a lower turbine is never judged by its rotor
MAX_ROTOR_DIAMETERS = 2.2  # the height of a turbine in rotor diameters
GROUND_DOUBT_FROM_M = {
    "tower": 350.0,
    "mast": 350.0,
    "communications_tower": 350.0,
    "power_tower": 250.0,
}
GROUND_DOUBT_ABOVE_M = 100.0  # lower ground cannot be mistaken for a tall structure
GROUND_MATCH_M = 40.0
WEAK_GROUND_MATCH_M = 60.0  # for buildings with weak support

# Peaks
NO_LAND_M = 1.0  # terrain within this of 0 holds no land (open water reads 0): the model lacks the island
FILLED_SHARE = 0.2  # from this share of filled terrain on, the model may be far too low
MAX_ABOVE_FILLED_M = 800.0
MAX_ABOVE_MEASURED_M = 250.0
FEET_DOUBT_ABOVE_M = 100.0  # a peak this near the terrain is right as it stands
FEET_FROM_M = 60.0  # lower terrain is near too many elevations read as feet
FEET_MATCH_M = 10.0  # the elevation read as feet is this near the terrain ...
FEET_MATCH_SHARE = 0.05  # ... or this share of the terrain's height

_EARTH_RADIUS_M = 6_371_000.0


@dataclass(frozen=True, slots=True)  # hundreds of thousands at once
class Building:
    height_m: float | None  # the `height` tag
    levels: float | None  # the `building:levels` tag
    notable: bool  # has `wikidata` or `wikipedia`
    lat: float
    lon: float
    named: bool = False  # has `name`, or is notable
    part: bool = False  # is a `building:part`


class Verdict(NamedTuple):
    height_m: float | None  # the height to use; None: unknown
    doubt: str | None  # about the claimed height; None: the claim stands
    support: str | None  # STRONG or WEAK; None: not needed or not there


def claimed_height(building: Building, meters_per_level: float) -> float | None:
    """The height the tags claim: `height`, else the floors."""
    if building.height_m is not None:
        return building.height_m
    if building.levels is not None:
        return building.levels * meters_per_level
    return None


def _excess(height_m: float, floors: float) -> int:
    """1 if the height is too large for the floors, -1 if it is too small, 0 if it fits."""
    low, high = M_PER_FLOOR
    # Rounded: 160.6 m / 73 floors are 2.2 m, a hair less in floating point.
    per_floor = round(height_m / floors, 9)
    if per_floor > (MAX_M_PER_FLOOR_VERY_TALL if height_m > VERY_TALL_M else high):
        return 1
    return 0 if per_floor >= low else -1


@dataclass(frozen=True, slots=True)
class _Assessment:
    """What a building's own tags say, before looking at its neighbors."""

    height_m: float  # the height to use if it is supported
    support: str | None  # STRONG, WEAK or None
    from_floors: bool
    misfit: bool  # `height_m` replaces a height too large for the floors


def _assess(b: Building, meters_per_level: float) -> _Assessment | None:
    """None if the tags give no usable height."""
    floors = b.levels if b.levels is not None and b.levels <= MOST_FLOORS else None
    height, fits, misfit = b.height_m, False, False
    if height is not None and floors is not None:
        excess = _excess(height, floors)
        cathedral = b.notable and floors < CATHEDRAL_FLOORS and height <= VERY_TALL_M
        fits = excess == 0
        misfit = excess > 0 and not cathedral
        if misfit:
            height *= FEET_TO_M
            fits = _excess(height, floors) == 0
    from_floors = floors is not None and (height is None or (misfit and not fits))
    if from_floors:
        height = floors * meters_per_level
        fits = floors <= MAX_FLOORS and height <= VERY_TALL_M
    if height is None:
        return None
    if fits or b.notable or b.part:
        support = STRONG
    else:
        named = b.named and height <= VERY_TALL_M
        support = (STRONG if from_floors else WEAK) if named else None
    return _Assessment(height, support, from_floors, misfit)


def _position(b: Building) -> tuple[float, float, float]:
    """Earth-centered coordinates in meters: straight-line distances between them
    equal ground distances at the reach used here, at any latitude and across the
    antimeridian."""
    lat, lon = math.radians(b.lat), math.radians(b.lon)
    r = _EARTH_RADIUS_M * math.cos(lat)
    return r * math.cos(lon), r * math.sin(lon), _EARTH_RADIUS_M * math.sin(lat)


def _bucket(position: tuple[float, float, float]) -> tuple[int, int, int]:
    x, y, z = position
    return (
        math.floor(x / SUPPORT_REACH_M),
        math.floor(y / SUPPORT_REACH_M),
        math.floor(z / SUPPORT_REACH_M),
    )


class _Supporters:
    """Self-supported buildings in cubes as wide as the longest reach, so every
    neighbor is in the cube of a building or one next to it."""

    def __init__(self, supporters: Iterable[tuple[Building, float]]):
        self._buckets: dict[tuple[int, int, int], list] = {}
        for building, height in supporters:
            position = _position(building)
            self._buckets.setdefault(_bucket(position), []).append((position, height))

    def carry(self, building: Building, height_m: float) -> bool:
        reach = SUPPORT_REACH_VERY_TALL_M if height_m > VERY_TALL_M else SUPPORT_REACH_M
        position = _position(building)
        i, j, k = _bucket(position)
        return any(
            height >= SUPPORT_SHARE * height_m and math.dist(position, other) <= reach
            for a in (i - 1, i, i + 1)
            for b in (j - 1, j, j + 1)
            for c in (k - 1, k, k + 1)
            for other, height in self._buckets.get((a, b, c), ())
        )


def judge_buildings(buildings: Sequence[Building], meters_per_level: float) -> list[Verdict]:
    """The verdict on every building.

    A claim of JUDGED_FROM_M or more needs support: by its floors, by being notable or a
    part, by a name if it is not very tall, or by a neighbor that has such support
    itself. Neighbors standing only by their own neighbors support nobody, so a row of
    equal errors does not vouch for itself."""
    assessed = [_assess(b, meters_per_level) for b in buildings]
    supporters = _Supporters(
        (b, a.height_m)
        for b, a in zip(buildings, assessed)
        if a is not None
        and a.support is not None
        # Lower ones support no judged building; a height above the cap is an error.
        and SUPPORT_SHARE * JUDGED_FROM_M <= a.height_m <= MAX_HEIGHT_M["building"]
    )

    def judge(b: Building, a: _Assessment | None) -> Verdict:
        claimed = claimed_height(b, meters_per_level)
        if claimed is None or claimed < JUDGED_FROM_M:
            return Verdict(claimed, None, None)
        if a is None:
            return Verdict(None, FLOOR_COUNT, None)
        doubt = HEIGHT_MISFIT if a.misfit else None
        if a.height_m < JUDGED_FROM_M:
            return Verdict(a.height_m, doubt, None)
        support = a.support
        too_many_floors = a.from_floors and a.height_m > VERY_TALL_M
        if support is None and not too_many_floors and supporters.carry(b, a.height_m):
            support = STRONG if a.from_floors else WEAK
        if support is not None:
            return Verdict(a.height_m, doubt, support)
        return Verdict(None, doubt or (FLOOR_COUNT if a.from_floors else UNSUPPORTED), None)

    return [judge(b, a) for b, a in zip(buildings, assessed)]


def judge_turbine(height_m: float | None, rotor_m: float | None) -> Verdict:
    """The verdict on a wind turbine by its rotor diameter. Without support the limits
    of `doubt_height` for turbines on land and at sea apply."""
    if height_m is None or rotor_m is None or height_m <= ROTOR_JUDGED_ABOVE_M:
        return Verdict(height_m, None, None)
    if round(height_m / rotor_m, 9) > MAX_ROTOR_DIAMETERS:
        return Verdict(None, ROTOR_MISFIT, None)
    return Verdict(height_m, None, STRONG)


def doubt_height(
    kind: str, height_m: float, ground_m: float, named: bool, support: str | None
) -> str | None:
    """Why the height of an obstacle on `ground_m` is not believable, or None.

    `named`: it has a `name`, `wikidata` or `wikipedia` tag. Tall structures have
    one; an unnamed one as high as its ground is high usually carries the elevation
    in `height`. So does a building with nothing but WEAK `support` (see Verdict): a
    height from the `height` tag that stands only on a name or a neighbor."""
    if height_m > MAX_HEIGHT_M[kind]:
        return ABOVE_CAP
    if kind == "wind_turbine" and support != STRONG:
        if ground_m > SEA_LEVEL_M and height_m > MAX_TURBINE_ON_LAND_M:
            return TURBINE_ON_LAND
        if height_m > MAX_TURBINE_AT_SEA_M:
            return ABOVE_CAP
    if support == WEAK:
        suspect, match = height_m >= JUDGED_FROM_M, WEAK_GROUND_MATCH_M
    else:
        suspect = not named and height_m >= GROUND_DOUBT_FROM_M.get(kind, math.inf)
        match = GROUND_MATCH_M
    if suspect and ground_m > GROUND_DOUBT_ABOVE_M and abs(height_m - ground_m) <= match:
        return GROUND_ELEVATION
    return None


def doubt_peak(ele_m: float, local_max_m: float, filled: float) -> str | None:
    """Why the elevation of a peak is not believable, or None.

    `local_max_m` is the highest terrain around it, `filled` the share of that terrain
    that was filled from other sources instead of measured. Where there is no land (the
    terrain reads 0, like open water, give or take `NO_LAND_M`), the terrain model lacks
    the island and says nothing about its summit. Dry land below sea level is land."""
    if abs(local_max_m) <= NO_LAND_M:
        return None
    above = ele_m - local_max_m
    if filled >= FILLED_SHARE:
        return TOO_HIGH if above > MAX_ABOVE_FILLED_M else None
    match = max(FEET_MATCH_M, FEET_MATCH_SHARE * local_max_m)
    if (
        local_max_m >= FEET_FROM_M
        and above > FEET_DOUBT_ABOVE_M
        and abs(ele_m * FEET_TO_M - local_max_m) <= match
    ):
        return FEET_AS_METERS
    return TOO_HIGH if above > MAX_ABOVE_MEASURED_M else None
