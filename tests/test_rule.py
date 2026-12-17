import numpy as np

from msagen.rule import Rule, mora_ft, obstacle_grid, sector_heights, terrain_grid
from msagen.sectors import NONE, SUB
from msagen.types import OBSTACLE_TYPES
from msagen.store import SectorRecord


NO_ALLOWANCE = Rule(terrain_allowance=0, obstacle_allowance=0)


def test_mora_without_allowance_is_the_plain_buffer_rule():
    assert mora_ft(0, None, NO_ALLOWANCE) == 1000
    assert mora_ft(-400, None, NO_ALLOWANCE) == 1000
    assert mora_ft(5 + 828, None, NO_ALLOWANCE) == 3800
    assert mora_ft(1500, None, NO_ALLOWANCE) == 6000  # 4921 ft uses b_low
    assert mora_ft(1530, None, NO_ALLOWANCE) == 7100  # 5020 ft uses b_high
    assert mora_ft(8849, None, NO_ALLOWANCE) == 31100
    assert mora_ft(4921 * 0.3048, None, Rule(threshold=4921, terrain_allowance=0)) == 6000
    assert mora_ft(1500, 1500, NO_ALLOWANCE) == 6000


def test_default_allowances():
    assert (Rule().terrain_allowance, Rule().obstacle_allowance) == (300, 100)


def test_terrain_allowance_on_land():
    assert mora_ft(100, None, Rule()) == 1700  # 328.08 + 300 + 1000


def test_obstacle_allowance_dominates():
    assert mora_ft(5, 830, Rule()) == 3900  # 2723.1 + 100 + 1000


def test_terrain_plus_allowance_can_beat_the_obstacle():
    assert mora_ft(800, 830, Rule()) == 4000  # max(2624.7 + 300, 2723.1 + 100) = 2924.7


def test_threshold_uses_the_raw_height():
    # 4921.3 ft raw uses b_low although +300 passes 5000 ft: 4921.3 + 300 + 1000 = 6221.3
    assert mora_ft(1500, None, Rule()) == 6300


def test_an_obstacle_alone_decides_the_buffer():
    # raw = 1530 m = 5019.7 ft > 5000 uses b_high although the terrain (3280.8 ft) alone would use b_low
    assert mora_ft(1000, 1530, NO_ALLOWANCE) == 7100


def test_no_land_and_no_obstacle_is_the_floor():
    assert mora_ft(None, None, Rule()) == 1000
    assert mora_ft(0, None, Rule()) == 1000
    assert mora_ft(-400, None, Rule()) == 1000


def test_obstacle_over_water():
    assert mora_ft(0, 150, Rule()) == 1600  # 492.1 + 100 + 1000
    assert mora_ft(None, 150, Rule()) == 1600


def test_below_sea_level_land_gets_no_allowance_but_an_obstacle_does():
    assert mora_ft(-400, 150, Rule()) == 1600


def blank_rec(lat=0, lon=0, product="glo30"):
    flat = lambda v: np.full((SUB, SUB), v, dtype=np.int16)  # noqa: E731
    return SectorRecord(
        lat, lon, flat(0),
        {t: flat(NONE) for t in OBSTACLE_TYPES}, {t: flat(NONE) for t in OBSTACLE_TYPES},
        {t: (0, 0) for t in OBSTACLE_TYPES}, product, None, None, None,
        "2026-12-01T00:00:00Z", "f1", "0.1.0", "2026-12-14T10:00:00Z",
    )


ZERO = {t: 0.0 for t in OBSTACLE_TYPES}


def test_terrain_grid_takes_dem_and_peaks():
    rec = blank_rec()
    rec.terrain[:] = 8738
    rec.terrain[0, 0] = NONE
    peaks = np.full((SUB, SUB), NONE, dtype=np.int16)
    peaks[2, 3] = 8849
    peaks[4, 4] = 100  # below the terrain: the terrain stays
    peaks[0, 0] = 50  # where the terrain is unknown
    grid = terrain_grid(rec, peaks)
    assert grid[2, 3] == 8849
    assert grid[4, 4] == 8738
    assert grid[0, 0] == 50
    assert grid[9, 9] == 8738
    without = terrain_grid(rec, None)
    assert without[2, 3] == 8738 and without[0, 0] == NONE


def test_terrain_grid_ignores_obstacles():
    rec = blank_rec()
    rec.tagged_top["mast"][1, 1] = 8900
    assert terrain_grid(rec, None)[1, 1] == 0


def test_obstacle_grid_defaults():
    rec = blank_rec()
    rec.terrain[3, 4] = 20
    rec.untagged_ground["wind_turbine"][3, 4] = 10
    rec.tagged_top["mast"][5, 5] = 300
    grid = obstacle_grid(rec, {**ZERO, "wind_turbine": 150})
    assert grid[3, 4] == 160
    assert grid[5, 5] == 300
    assert grid[0, 0] == NONE
    without = obstacle_grid(rec, ZERO)
    assert without[3, 4] == NONE
    assert without.max() == 300


def test_obstacle_grid_takes_the_highest_contribution():
    rec = blank_rec()
    rec.untagged_ground["wind_turbine"][3, 4] = 10
    rec.tagged_top["mast"][3, 4] = 100
    rec.tagged_top["tower"][3, 4] = 50
    assert obstacle_grid(rec, {**ZERO, "wind_turbine": 150})[3, 4] == 160
    assert obstacle_grid(rec, ZERO)[3, 4] == 100


def test_obstacle_grid_without_obstacles_is_all_none():
    assert (obstacle_grid(blank_rec(), {t: 50.0 for t in OBSTACLE_TYPES}) == NONE).all()


def lookup(d):
    return lambda lat, lon: d.get((lat, lon))


def pair(terrain=None, obstacle=None):
    full = lambda v: np.full((SUB, SUB), float(v))  # noqa: E731
    return (terrain if terrain is not None else full(0), obstacle if obstacle is not None else full(NONE))


def test_margin_reads_neighbors():
    east = np.zeros((SUB, SUB))
    east[4, 0] = 900  # western sub-column of the eastern neighbor
    east[4, 5] = 5000  # not touching
    g = lookup({(10, 20): pair(), (10, 21): pair(east)})
    assert sector_heights(10, 20, g, 0) == (0, None)
    assert sector_heights(10, 20, g, 1) == (900, None)


def test_margin_keeps_terrain_and_obstacles_apart():
    east_t = np.zeros((SUB, SUB))
    east_t[4, 0] = 900
    east_o = np.full((SUB, SUB), float(NONE))
    east_o[7, 0] = 950
    east_o[7, 5] = 9999  # not touching
    own_o = np.full((SUB, SUB), float(NONE))
    own_o[1, 1] = 40
    g = lookup({(10, 20): pair(obstacle=own_o), (10, 21): pair(east_t, east_o)})
    assert sector_heights(10, 20, g, 0) == (0, 40)
    assert sector_heights(10, 20, g, 1) == (900, 950)


def test_neighbor_obstacle_alone_gives_an_obstacle_height():
    east_o = np.full((SUB, SUB), float(NONE))
    east_o[0, 0] = 120
    g = lookup({(10, 20): pair(), (10, 21): pair(obstacle=east_o)})
    assert sector_heights(10, 20, g, 0) == (0, None)
    assert sector_heights(10, 20, g, 1) == (0, 120)


def test_unknown_terrain_is_absent():
    t = np.full((SUB, SUB), float(NONE))
    assert sector_heights(10, 20, lookup({(10, 20): pair(t)}), 0) == (None, None)
    t[2, 2] = -400
    assert sector_heights(10, 20, lookup({(10, 20): pair(t)}), 0) == (-400, None)


def test_margin_reads_neighbors_across_antimeridian():
    g = lookup({(10, 179): pair(), (10, -180): pair(np.full((SUB, SUB), 900.0))})
    assert sector_heights(10, 179, g, 0) == (0, None)
    assert sector_heights(10, 179, g, 1) == (900, None)


def test_margin_corner_and_orientation():
    # north-east neighbor touches with its south-west cell; south neighbor with its north row
    ne = np.zeros((SUB, SUB))
    ne[0, 0] = 700
    ne[9, 9] = 9999
    s = np.zeros((SUB, SUB))
    s[SUB - 1, 3] = 800
    s[0, 3] = 9998
    g = lookup({(10, 20): pair(), (11, 21): pair(ne), (9, 20): pair(s)})
    assert sector_heights(10, 20, g, 1)[0] == 800
    g = lookup({(10, 20): pair(), (11, 21): pair(ne)})
    assert sector_heights(10, 20, g, 1)[0] == 700
    assert sector_heights(10, 20, g, 2)[0] == 700
