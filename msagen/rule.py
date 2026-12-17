"""The buffer rule: its parameters and the functions that apply it."""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import numpy as np

from msagen.sectors import NONE, SUB, neighbor
from msagen.store import SectorRecord
from msagen.types import OBSTACLE_TYPES

FT_PER_M = 1 / 0.3048


def _zero_defaults() -> Mapping[str, float]:
    return {t: 0.0 for t in OBSTACLE_TYPES}


@dataclass(frozen=True)
class Rule:
    b_low: int = 1000
    b_high: int = 2000
    threshold: int = 5000
    step: int = 100
    floor: int = 1000
    margin: int = 0
    # Chart-making allowances in feet. The FAA Chart User's Guide (cited via
    # https://en.wikipedia.org/wiki/Maximum_elevation_figure) adds to natural
    # terrain 100 ft of vertical error and 200 ft for obstacles too small to be
    # charted, and to a man-made obstacle 100 ft, then rounds up to the next 100 ft.
    terrain_allowance: int = 300
    obstacle_allowance: int = 100
    defaults_m: Mapping[str, float] = field(default_factory=_zero_defaults)


def _raised(grid: np.ndarray, values: np.ndarray, offset: float = 0.0) -> np.ndarray:
    """`grid` raised by `values` + `offset` where the values are known."""
    return np.where(values != NONE, np.maximum(grid, values.astype(float) + offset), grid)


def terrain_grid(rec: SectorRecord, peaks: np.ndarray | None = None) -> np.ndarray:
    """Highest natural terrain per sub-cell in meters, shape (SUB, SUB): the DEM
    raised by the sector's peak grid. NONE where neither knows the cell."""
    grid = np.full((SUB, SUB), float(NONE))
    grid = _raised(grid, rec.terrain)
    return grid if peaks is None else _raised(grid, peaks)


def obstacle_grid(rec: SectorRecord, defaults_m: Mapping[str, float]) -> np.ndarray:
    """Highest obstacle per sub-cell in meters, shape (SUB, SUB): every tagged top
    and, for types with a default height, the untagged ground plus that default.
    NONE where there is no obstacle."""
    grid = np.full((SUB, SUB), float(NONE))
    for t in OBSTACLE_TYPES:
        grid = _raised(grid, rec.tagged_top[t])
        default = defaults_m.get(t, 0.0)
        if default > 0:
            grid = _raised(grid, rec.untagged_ground[t], default)
    return grid


NEIGHBORS = tuple((dlat, dlon) for dlat in (-1, 0, 1) for dlon in (-1, 0, 1) if dlat or dlon)


def touching(dlat: int, dlon: int, margin: int) -> tuple[slice, slice]:
    """The sub-rows and sub-columns of the neighbor at (dlat, dlon) that lie within
    `margin` cells of the sector (1 <= margin <= SUB)."""
    # Row 0 is south, column 0 is west: a northern neighbor touches with its
    # first rows, a southern one with its last rows.
    rows = slice(0, margin) if dlat == 1 else slice(SUB - margin, SUB) if dlat == -1 else slice(None)
    cols = slice(0, margin) if dlon == 1 else slice(SUB - margin, SUB) if dlon == -1 else slice(None)
    return rows, cols


def _highest(grid: np.ndarray) -> float | None:
    top = float(grid.max())
    return None if top == NONE else top


def _either(a: float | None, b: float | None) -> float | None:
    return b if a is None else a if b is None else max(a, b)


def sector_heights(
    lat: int,
    lon: int,
    grid_of: Callable[[int, int], tuple[np.ndarray, np.ndarray] | None],
    margin: int,
) -> tuple[float | None, float | None]:
    """Highest terrain and highest obstacle of the sector in meters (None where
    there is none), over the sector and the `margin` outer sub-rows and
    sub-columns of the eight neighbors that touch it. `grid_of` gives the
    (terrain, obstacle) grids of a sector, or None for one that is not there."""
    terrain, obstacle = grid_of(lat, lon)
    best_t, best_o = _highest(terrain), _highest(obstacle)
    margin = min(margin, SUB)
    if margin <= 0:
        return best_t, best_o
    for dlat, dlon in NEIGHBORS:
        key = neighbor(lat, lon, dlat, dlon)
        grids = grid_of(*key) if key else None
        if grids is None:
            continue
        window = touching(dlat, dlon, margin)
        best_t = _either(best_t, _highest(grids[0][window]))
        best_o = _either(best_o, _highest(grids[1][window]))
    return best_t, best_o


def mora_ft(terrain_m: float | None, obstacle_m: float | None, rule: Rule) -> int:
    """MORA in feet from the highest terrain and highest obstacle (None: absent).

    Only land above sea level and obstacles count; without either the result is
    the floor. The buffer follows the raw height, the allowances apply after.
    """
    land = terrain_m is not None and terrain_m > 0
    if not land and obstacle_m is None:
        return rule.floor
    raw = max(terrain_m if land else -math.inf, obstacle_m if obstacle_m is not None else -math.inf)
    h = round(raw * FT_PER_M, 6)
    buffer = rule.b_low if h <= rule.threshold else rule.b_high
    allowed = max(
        round(terrain_m * FT_PER_M, 6) + rule.terrain_allowance if land else -math.inf,
        round(obstacle_m * FT_PER_M, 6) + rule.obstacle_allowance if obstacle_m is not None else -math.inf,
    )
    return max(rule.floor, math.ceil((allowed + buffer) / rule.step) * rule.step)
