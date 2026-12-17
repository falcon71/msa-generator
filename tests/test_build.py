import json
from datetime import date

import numpy as np
import pytest

from msagen import notices
from msagen.build import MissingSectors, build_grid, msa_document, write_json
from msagen.config import Region
from msagen.rule import Rule
from msagen.sectors import NONE, SUB
from msagen.store import SectorRecord, SectorStore
from msagen.types import OBSTACLE_TYPES


def blank_rec(lat=0, lon=0, product="glo30"):
    flat = lambda v: np.full((SUB, SUB), v, dtype=np.int16)  # noqa: E731
    return SectorRecord(
        lat, lon, flat(0),
        {t: flat(NONE) for t in OBSTACLE_TYPES}, {t: flat(NONE) for t in OBSTACLE_TYPES},
        {t: (0, 0) for t in OBSTACLE_TYPES}, product, None, None, None,
        "2026-12-01T00:00:00Z", "f1", "0.1.0", "2026-12-14T10:00:00Z",
    )


def put(store, lat, lon, height_m=0, product="glo30"):
    rec = blank_rec(lat, lon, product)
    rec.terrain[:] = height_m
    store.put(rec)


def full_store(tmp_path, region, heights):
    store = SectorStore(tmp_path / "s.db")
    for lat in range(region.south, region.north):
        for lon in range(region.west, region.east):
            put(store, lat, lon, heights.get((lat, lon), 0))
    return store


def test_build_layout(tmp_path):
    region = Region(south=10, north=12, west=20, east=23)
    store = full_store(tmp_path, region, {(10, 20): 0, (11, 22): 1500})
    grid = build_grid(store, region, Rule())
    assert len(grid) == 2 and all(len(r) == 3 for r in grid)
    assert grid[0][0] == 10
    assert grid[1][2] == 63
    assert grid[0][2] == 10 and grid[1][0] == 10
    doc = msa_document(grid, region, Rule(), {"glo30"}, "2026-12-08", date(2026, 12, 14))
    for key in ("format", "version", "warning", "license", "attribution", "liability", "source",
                "generated", "data", "rule", "south", "north", "west", "east", "unit", "rows"):
        assert key in doc
    assert doc["license"] == "ODbL-1.0"
    assert doc["warning"].startswith("FOR FLIGHT SIMULATION ONLY")
    assert doc["generated"] == "2026-12-14"
    assert doc["data"] == {"dem": "glo30", "osm": "2026-12-08", "peaks": "none"}
    assert doc["source"] == notices.SOURCE_URL
    assert doc["rule"]["defaults_m"] == {t: 0.0 for t in OBSTACLE_TYPES}
    assert doc["rule"]["terrain_allowance"] == 300 and doc["rule"]["obstacle_allowance"] == 100
    assert doc["unit"] == "100ft"
    path = tmp_path / "out" / "msa.json"
    write_json(path, doc)
    assert json.loads(path.read_text(encoding="utf-8")) == doc
    assert not path.with_name("msa.json.part").exists()
    raw = path.read_text(encoding="utf-8")
    outside = "".join(
        part for i, part in enumerate(raw.split('"')) if i % 2 == 0
    )
    assert " " not in outside and "\n" not in outside
    assert "©" in raw  # not escaped


def test_data_dem_excludes_none():
    doc = msa_document([[10]], Region(0, 1, 0, 1), Rule(), {"glo90", "glo30", "none"}, "x", date(2026, 1, 1))
    assert doc["data"]["dem"] == "glo30,glo90"
    assert len(doc["attribution"]) == 3
    assert len(doc["liability"]) == 2 and all(isinstance(x, str) for x in doc["liability"])
    single = msa_document([[10]], Region(0, 1, 0, 1), Rule(), {"glo30"}, "x", date(2026, 1, 1))
    assert single["liability"] == notices.liability({"glo30"})


def test_attribution_by_product():
    both = notices.attribution({"glo30", "glo90-fallback"})
    assert both[0] == notices.OSM_ATTRIBUTION
    assert any("WorldDEM-30" in a for a in both)
    assert any("WorldDEM™-90" in a for a in both)
    assert len(notices.liability({"glo30", "glo90-fallback"})) == 2
    only30 = notices.attribution({"glo30", "none"})
    assert len(only30) == 2 and "WorldDEM-30" in only30[1]
    assert notices.liability({"glo30"}) == [
        "The organisations in charge of the Copernicus programme by law or by delegation do not "
        "incur any liability for any use of the Copernicus WorldDEM-30"
    ]
    assert notices.attribution({"none"}) == [notices.OSM_ATTRIBUTION]


def test_missing_sectors(tmp_path):
    region = Region(10, 12, 20, 22)
    store = SectorStore(tmp_path / "s.db")
    for k in [(10, 20), (10, 21), (11, 20)]:
        put(store, *k)
    with pytest.raises(MissingSectors) as e:
        build_grid(store, region, Rule())
    assert e.value.missing == [(11, 21)]
    assert "11, 21" in str(e.value)


def test_missing_ring_only_with_margin(tmp_path):
    region = Region(10, 11, 20, 21)
    store = SectorStore(tmp_path / "s.db")
    put(store, 10, 20)
    assert build_grid(store, region, Rule()) == [[10]]
    with pytest.raises(MissingSectors) as e:
        build_grid(store, region, Rule(margin=1))
    assert (10, 21) in e.value.missing and (10, 20) not in e.value.missing


def test_margin_ring_wraps_antimeridian(tmp_path):
    region = Region(10, 11, 179, 180)
    store = SectorStore(tmp_path / "s.db")
    for lat in (9, 10, 11):
        for lon in (178, 179, -180):
            put(store, lat, lon, 1500 if (lat, lon) == (10, -180) else 0)
    assert build_grid(store, region, Rule(margin=1)) == [[63]]
    assert build_grid(store, region, Rule(margin=0)) == [[10]]


def test_run_build_cli(tmp_path, capsys):
    from msagen import cli
    from msagen.config import load_config

    store_path = tmp_path / "store.sqlite"
    store = SectorStore(store_path)
    put(store, 0, 0)
    store.set_meta("osm_snapshot", "2026-12-08")
    store.close()
    override = tmp_path / "c.toml"
    override.write_text(
        '[region]\nsouth=0\nnorth=1\nwest=0\neast=1\n'
        f'[paths]\nstore="{store_path.as_posix()}"\noutput="{(tmp_path / "o" / "msa.json").as_posix()}"\n'
        'work="w"\n'
    )
    assert cli.main(["--config", str(override), "build"]) == 0
    doc = json.loads((tmp_path / "o" / "msa.json").read_text(encoding="utf-8"))
    assert doc["rows"] == [[10]] and doc["data"]["osm"] == "2026-12-08"
    assert "msa.json" in capsys.readouterr().out
    override.write_text(override.read_text().replace("north=1", "north=2"))
    assert cli.main(["--config", str(override), "build"]) == 2
    assert "not in the store" in capsys.readouterr().err


OBSTACLE_SETTINGS = {"building_min_height_m": 30.0, "building_min_levels": 10, "meters_per_level": 3.0}


def test_rule_block_carries_obstacle_settings():
    doc = msa_document([[10]], Region(0, 1, 0, 1), Rule(), {"glo30"}, "x", date(2026, 1, 1),
                       obstacles=OBSTACLE_SETTINGS)
    assert doc["rule"]["obstacles"] == {**OBSTACLE_SETTINGS, "max_height_m": "unknown"}
    doc = msa_document([[10]], Region(0, 1, 0, 1), Rule(), {"glo30"}, "x", date(2026, 1, 1))
    assert doc["rule"]["obstacles"] == dict.fromkeys([*OBSTACLE_SETTINGS, "max_height_m"], "unknown")


def test_rule_block_carries_the_caps():
    caps = {"mast": 630.0}
    doc = msa_document([[10]], Region(0, 1, 0, 1), Rule(), {"glo30"}, "x", date(2026, 1, 1),
                       obstacles={**OBSTACLE_SETTINGS, "max_height_m": caps})
    assert doc["rule"]["obstacles"]["max_height_m"] == caps


def test_run_build_writes_the_caps_from_store(tmp_path):
    from msagen import cli

    store_path = tmp_path / "store.sqlite"
    store = SectorStore(store_path)
    put(store, 0, 0)
    store.set_meta("max_height_m", json.dumps({"mast": 630.0}))
    store.close()
    override = tmp_path / "c.toml"
    out = tmp_path / "o" / "msa.json"
    override.write_text(
        '[region]\nsouth=0\nnorth=1\nwest=0\neast=1\n'
        f'[paths]\nstore="{store_path.as_posix()}"\noutput="{out.as_posix()}"\nwork="w"\n'
    )
    assert cli.main(["--config", str(override), "build"]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["rule"]["obstacles"]["max_height_m"] == {"mast": 630.0}


@pytest.mark.parametrize(
    "meta, expected",
    [
        ({"building_min_height_m": "45.5", "building_min_levels": "12", "meters_per_level": "3.2",
          "max_height_m": '{"mast": 630.0}'},
         {"building_min_height_m": 45.5, "building_min_levels": 12, "meters_per_level": 3.2,
          "max_height_m": {"mast": 630.0}}),
        ({"building_min_height_m": "unknown", "building_min_levels": "unknown", "meters_per_level": "unknown"},
         dict.fromkeys([*OBSTACLE_SETTINGS, "max_height_m"], "unknown")),
        ({}, dict.fromkeys([*OBSTACLE_SETTINGS, "max_height_m"], "unknown")),
    ],
    ids=["known", "unknown", "absent"],
)
def test_run_build_writes_obstacle_settings_from_store(tmp_path, meta, expected):
    from msagen import cli

    store_path = tmp_path / "store.sqlite"
    store = SectorStore(store_path)
    put(store, 0, 0)
    for k, v in meta.items():
        store.set_meta(k, v)
    store.set_meta("planet_md5", "0123456789abcdef0123456789abcdef")
    store.close()
    override = tmp_path / "c.toml"
    out = tmp_path / "o" / "msa.json"
    override.write_text(
        '[region]\nsouth=0\nnorth=1\nwest=0\neast=1\n'
        f'[paths]\nstore="{store_path.as_posix()}"\noutput="{out.as_posix()}"\nwork="w"\n'
    )
    assert cli.main(["--config", str(override), "build"]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["rule"]["obstacles"] == expected
    assert all(type(doc["rule"]["obstacles"][k]) is type(v) for k, v in expected.items())


def test_build_uses_peaks(tmp_path):
    from msagen import cli

    store_path = tmp_path / "store.sqlite"
    store = SectorStore(store_path)
    put(store, 0, 0, 8738)
    region = Region(0, 1, 0, 1)
    assert build_grid(store, region, Rule()) == [[310]]
    override = tmp_path / "c.toml"
    out = tmp_path / "o" / "msa.json"
    override.write_text(
        '[region]\nsouth=0\nnorth=1\nwest=0\neast=1\n'
        f'[paths]\nstore="{store_path.as_posix()}"\noutput="{out.as_posix()}"\nwork="w"\n'
    )
    store.close()
    assert cli.main(["--config", str(override), "build"]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["rows"] == [[310]] and doc["data"]["peaks"] == "none"

    store = SectorStore(store_path)
    grid = np.full((SUB, SUB), NONE, dtype=np.int16)
    grid[4, 4] = 8849
    store.replace_peaks({(0, 0): (grid, 1, 0)}, "2026-12-10T00:00:00Z", "1", [])
    assert build_grid(store, region, Rule()) == [[314]]
    store.close()
    assert cli.main(["--config", str(override), "build"]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["rows"] == [[314]] and doc["data"]["peaks"] == "2026-12-10T00:00:00Z"


def test_peaks_reach_the_neighbor_through_the_margin(tmp_path):
    region = Region(10, 11, 20, 21)
    store = SectorStore(tmp_path / "s.db")
    for lat in (9, 10, 11):
        for lon in (19, 20, 21):
            put(store, lat, lon)
    grid = np.full((SUB, SUB), NONE, dtype=np.int16)
    grid[0, 0] = 1500  # the south-west corner of the northern neighbor
    store.replace_peaks({(11, 20): (grid, 1, 0)}, "s", "1", [])
    assert build_grid(store, region, Rule(margin=1)) == [[63]]
    assert build_grid(store, region, Rule(margin=0)) == [[10]]


def test_build_applies_the_allowances(tmp_path):
    region = Region(10, 12, 20, 22)
    store = SectorStore(tmp_path / "s.db")
    put(store, 10, 20, 100)  # land: 328.1 + 300 + 1000
    put(store, 10, 21, 0)  # water: floor
    rec = blank_rec(11, 20)
    rec.tagged_top["mast"][2, 2] = 830  # obstacle: 2723.1 + 100 + 1000
    store.put(rec)
    rec = blank_rec(11, 21)  # sea-level cells and an offshore obstacle
    rec.tagged_top["mast"][0, 0] = 150  # 492.1 + 100 + 1000
    store.put(rec)
    assert build_grid(store, region, Rule()) == [[17, 10], [39, 16]]
    assert build_grid(store, region, Rule(terrain_allowance=0, obstacle_allowance=0)) == [[14, 10], [38, 15]]


def test_margin_brings_neighbor_terrain_and_obstacles(tmp_path):
    region = Region(10, 11, 20, 21)
    store = SectorStore(tmp_path / "s.db")
    for lat in (9, 10, 11):
        for lon in (19, 20, 21):
            put(store, lat, lon)
    north = blank_rec(11, 20)
    north.terrain[0, 0] = 800
    north.tagged_top["mast"][0, 1] = 830
    store.put(north)
    assert build_grid(store, region, Rule(margin=0)) == [[10]]
    # terrain 800 m and mast 830 m of the northern neighbor: max(2924.7, 2823.1) + 1000
    assert build_grid(store, region, Rule(margin=1)) == [[40]]
