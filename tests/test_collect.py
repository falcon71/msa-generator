import dataclasses
import json
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_bounds

from msagen import VERSION, cli
from msagen.collect import CollectError, collect_sector, run_collect
from msagen.config import load_config
from msagen.heights import MAX_HEIGHT_M
from msagen.dem import DownloadedTile, TileRef
from msagen.osm import Obstacle, ObstacleExtract
from msagen.sectors import NONE, sectors
from msagen.store import Doubtful, Highest, SectorStore


def write_tif(path: Path, data: np.ndarray, lat: int, lon: int) -> None:
    rows, cols = data.shape
    with rasterio.open(
        path, "w", driver="GTiff", height=rows, width=cols, count=1, dtype="float32",
        crs="EPSG:4326", transform=from_bounds(lon, lat, lon + 1, lat + 1, cols, rows),
    ) as dst:
        dst.write(data.astype("float32"), 1)


class FakeTiles:
    """Serves a synthetic tile for every sector in `have`; counts downloads."""

    def __init__(self, have, data=None):
        self.have = set(have)
        self.data = data
        self.downloads: list[tuple[int, int]] = []
        self.lock = threading.Lock()

    def resolve(self, lat, lon):
        if (lat, lon) not in self.have:
            return None
        return TileRef("glo30", f"tile_{lat}_{lon}", f"fake://{lat}/{lon}")

    def download(self, ref, dest_dir):
        _, lat, lon = ref.name.split("_")
        lat, lon = int(lat), int(lon)
        with self.lock:
            self.downloads.append((lat, lon))
        dest_dir.mkdir(parents=True, exist_ok=True)
        data = self.data if self.data is not None else np.full((100, 100), 5.0)
        path = dest_dir / f"{ref.name}.tif"
        write_tif(path, data, lat, lon)
        return DownloadedTile(path, "etag-1", "Mon, 01 Jan 2024 00:00:00 GMT")


@pytest.fixture
def cfg(tmp_path):
    base = load_config(override=None)
    return dataclasses.replace(
        base,
        region=dataclasses.replace(base.region, south=10, north=11, west=20, east=21),
        paths=dataclasses.replace(
            base.paths, work=tmp_path / "work", store=tmp_path / "store.sqlite",
            output=tmp_path / "output" / "msa.json",
        ),
        download=dataclasses.replace(base.download, workers=2),
    )


def make_extract(cfg, obstacles=(), snapshot="2026-12-01T00:00:00Z", source=None):
    cfg.paths.work.mkdir(parents=True, exist_ok=True)
    path = cfg.paths.work / "obstacles.sqlite"
    ObstacleExtract.create(path, snapshot, "7", list(obstacles), source)
    return path


def test_sector_with_tile_and_obstacles(tmp_path):
    data = np.full((100, 100), 100.0)
    data[0, 0] = 812.0  # north-west corner, far from the obstacles
    tiles = FakeTiles({(10, 20)}, data)
    obstacles = [
        Obstacle("mast", 300.0, 10.55, 20.55),
        Obstacle("wind_turbine", None, 10.15, 20.85),
    ]
    work = tmp_path / "work"
    rec = collect_sector(10, 20, tiles, obstacles, work, "2026-12-01T00:00:00Z", "7")
    assert rec.terrain.max() == 812
    assert rec.terrain[9, 0] == 812
    assert rec.tagged_top["mast"].max() == 400
    assert rec.tagged_top["mast"][5, 5] == 400
    assert rec.untagged_ground["wind_turbine"][1, 8] == 100
    assert (rec.untagged_ground["wind_turbine"] != NONE).sum() == 1
    assert (rec.tagged_top["wind_turbine"] == NONE).all()
    assert rec.counts["mast"] == (1, 0)
    assert rec.counts["wind_turbine"] == (0, 1)
    assert rec.counts["tower"] == (0, 0)
    assert (rec.dem_product, rec.tile) == ("glo30", "tile_10_20")
    assert rec.etag == "etag-1"
    assert rec.osm_timestamp == "2026-12-01T00:00:00Z"
    assert rec.filter_version == "7"
    assert rec.generator_version == VERSION
    assert not list((work / "tiles").glob("*"))


def test_height_above_the_cap_counts_as_untagged(tmp_path):
    tiles = FakeTiles({(10, 20)}, np.full((100, 100), 100.0))
    obstacles = [
        Obstacle("mast", 700.0, 10.55, 20.55),  # cap is 630: an absurd tag
        Obstacle("mast", 600.0, 10.15, 20.85),
    ]
    rec = collect_sector(10, 20, tiles, obstacles, tmp_path / "work", "s", "7")
    assert rec.counts["mast"] == (1, 1)
    assert rec.tagged_top["mast"][5, 5] == NONE
    assert rec.untagged_ground["mast"][5, 5] == 100
    assert rec.tagged_top["mast"][1, 8] == 700
    assert rec.untagged_ground["mast"][1, 8] == NONE


def test_height_at_the_cap_stays_tagged(tmp_path):
    tiles = FakeTiles({(10, 20)}, np.full((100, 100), 100.0))
    obstacles = [Obstacle("mast", 630.0, 10.55, 20.55)]
    rec = collect_sector(10, 20, tiles, obstacles, tmp_path / "work", "s", "7")
    assert rec.counts["mast"] == (1, 0)


def test_run_collect_records_the_caps(cfg):
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(sectors(cfg.region, ring=1)), make_extract(cfg))
    assert json.loads(store.get_meta("max_height_m")) == MAX_HEIGHT_M
    store.close()


def test_sector_without_tile(tmp_path):
    tiles = FakeTiles(set())
    obstacles = [Obstacle("wind_turbine", None, 10.15, 20.85)]
    rec = collect_sector(10, 20, tiles, obstacles, tmp_path / "work", "s", "7")
    assert rec.dem_product == "none"
    assert rec.tile is None
    assert (rec.terrain == 0).all()
    assert rec.untagged_ground["wind_turbine"][1, 8] == 0
    assert tiles.downloads == []


def test_resume(cfg):
    keys = sectors(cfg.region, ring=1)
    tiles = FakeTiles(keys)
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)
    assert run_collect(cfg, store, tiles, path, limit=3) == 3
    assert len(store.done()) == 3
    first = set(tiles.downloads)
    assert run_collect(cfg, store, tiles, path) == len(keys) - 3
    assert store.done() == set(keys)
    assert sorted(tiles.downloads) == sorted(keys)  # each exactly once
    assert not first - set(keys)
    assert store.get_meta("osm_snapshot") == "2026-12-01T00:00:00Z"
    assert store.get_meta("filter_version") == "7"
    store.close()


def test_leftover_part_cleaned(cfg):
    tile_dir = cfg.paths.work / "tiles"
    tile_dir.mkdir(parents=True)
    stray = tile_dir / "x.tif.part"
    stray.write_bytes(b"junk")
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(set()), path)
    assert not stray.exists()
    store.close()


def test_extract_deleted_when_complete(cfg):
    path = make_extract(cfg)
    Path(str(path) + ".part").write_bytes(b"x")
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(set()), path)
    assert not path.exists()
    assert not Path(str(path) + ".part").exists()
    store.close()


def test_extract_that_cannot_be_deleted_does_not_fail_the_run(cfg, capsys, locked_unlink):
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)
    locked_unlink(path.name)
    done = run_collect(cfg, store, FakeTiles(set()), path)
    keys = set(sectors(cfg.region, ring=1))
    assert done == len(keys)
    assert store.done() == keys
    assert path.exists()
    assert f"could not delete {path}: in use; remove it with `msagen clean`" in capsys.readouterr().err
    store.close()


def test_extract_kept_when_incomplete(cfg):
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(set()), path, limit=2)
    assert path.exists()
    store.close()


def test_extract_kept_when_asked(cfg):
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(set()), path, delete_extract_when_done=False)
    assert path.exists()
    store.close()


def test_missing_extract(cfg):
    store = SectorStore(cfg.paths.store)
    with pytest.raises(CollectError, match="msagen osm"):
        run_collect(cfg, store, FakeTiles(set()), cfg.paths.work / "obstacles.sqlite")
    store.close()


def test_complete_store_from_another_filter_says_so(cfg, capsys):
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(set()), path, delete_extract_when_done=False)
    capsys.readouterr()
    assert run_collect(cfg, store, FakeTiles(set()), path) == 0
    assert capsys.readouterr().err == ""  # the same filter: nothing to say
    other = cfg.paths.work / "other.sqlite"
    ObstacleExtract.create(other, "2026-12-01T00:00:00Z", "8", [], None)
    assert run_collect(cfg, store, FakeTiles(set()), other) == 0
    assert capsys.readouterr().err.splitlines() == [
        "the store is complete but comes from another obstacle filter;"
        " move it away to collect again"
    ]
    store.close()


def test_missing_extract_is_fine_when_nothing_remains(cfg):
    keys = sectors(cfg.region, ring=1)
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(set()), path)
    assert run_collect(cfg, store, FakeTiles(set()), path) == 0
    assert len(store.done()) == len(keys)
    store.close()


def test_obstacles_reach_the_store(cfg):
    keys = sectors(cfg.region, ring=1)
    path = make_extract(cfg, [Obstacle("mast", 50.0, 10.5, 20.5)])
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(keys), path)
    assert store.get(10, 20).tagged_top["mast"].max() == 55  # ground 5 m + 50 m
    assert store.get(9, 20).counts["mast"] == (0, 0)
    store.close()


def test_interrupt_leaves_no_tile_files_and_keeps_committed(cfg, monkeypatch):
    keys = sectors(cfg.region, ring=1)
    tiles = FakeTiles(keys)
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)
    real_put = store.put
    calls = []

    def put(rec):
        calls.append(rec)
        if len(calls) == 3:
            raise KeyboardInterrupt
        real_put(rec)

    monkeypatch.setattr(store, "put", put)
    with pytest.raises(KeyboardInterrupt):
        run_collect(cfg, store, tiles, path)
    assert len(store.done()) == 2
    assert path.exists()
    assert not list((cfg.paths.work / "tiles").glob("*"))
    monkeypatch.undo()
    assert run_collect(cfg, store, tiles, path) == len(keys) - 2
    assert store.done() == set(keys)
    store.close()


def test_cli_collect_and_errors(cfg, tmp_path, monkeypatch, capsys):
    bad = tmp_path / "missing.toml"
    assert cli.main(["--config", str(bad), "collect"]) == 2
    assert "not found" in capsys.readouterr().err

    override = tmp_path / "override.toml"
    override.write_text(
        '[region]\nsouth = 10\nnorth = 11\nwest = 20\neast = 21\n'
        f'[paths]\nwork = "{(tmp_path / "w").as_posix()}"\n'
        f'store = "{(tmp_path / "s" / "sectors.sqlite").as_posix()}"\n'
        f'output = "{(tmp_path / "output" / "msa.json").as_posix()}"\n',
        encoding="utf-8",
    )
    assert cli.main(["--config", str(override), "collect"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("msagen: ") and "msagen osm" in err
    assert err.count("\n") == 1


def test_leftover_whole_tile_cleaned(cfg):
    tile_dir = cfg.paths.work / "tiles"
    tile_dir.mkdir(parents=True)
    stray = tile_dir / "old.tif"
    stray.write_bytes(b"junk")
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(set()), path, limit=1)
    assert not stray.exists()
    store.close()


def test_cli_osm_with_input(cfg, tmp_path, capsys):
    osm_file = tmp_path / "tiny.osm"
    osm_file.write_text(
        '<?xml version="1.0"?><osm version="0.6"><node id="1" lat="10.5" lon="20.5">'
        '<tag k="man_made" v="mast"/><tag k="height" v="50"/></node></osm>',
        encoding="utf-8",
    )
    override = tmp_path / "o.toml"
    override.write_text(f'[paths]\nwork = "{(tmp_path / "w").as_posix()}"\n', encoding="utf-8")
    assert cli.main(["--config", str(override), "osm", "--input", str(osm_file)]) == 0
    extract = ObstacleExtract(tmp_path / "w" / "obstacles.sqlite")
    assert [o.type for o in extract.in_sector(10, 20)] == ["mast"]
    extract.close()


class SlowTiles(FakeTiles):
    """Each download takes a moment and records when it has finished."""

    def __init__(self, have):
        super().__init__(have)
        self.finished = 0

    def download(self, ref, dest_dir):
        result = super().download(ref, dest_dir)
        time.sleep(0.3)
        with self.lock:
            self.finished += 1
        return result


class FailingTiles(FakeTiles):
    """Like a connection dropped mid-download for the sectors in `failing`: writes a
    .part and raises. The other sectors download normally."""

    def __init__(self, have, failing):
        super().__init__(have)
        self.failing = set(failing)

    def download(self, ref, dest_dir):
        _, lat, lon = ref.name.split("_")
        if (int(lat), int(lon)) not in self.failing:
            return super().download(ref, dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / f"{ref.name}.tif.part").write_bytes(b"half")
        raise OSError("connection reset")


def test_interrupt_waits_for_running_downloads(cfg, monkeypatch):
    keys = sectors(cfg.region, ring=1)
    tiles = SlowTiles(keys)
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)

    def put(rec):
        raise KeyboardInterrupt

    monkeypatch.setattr(store, "put", put)
    with pytest.raises(KeyboardInterrupt):
        run_collect(cfg, store, tiles, path)
    # Every download that started has finished and cleaned up before we returned.
    assert len(tiles.downloads) >= 1
    assert tiles.finished == len(tiles.downloads)
    assert not list((cfg.paths.work / "tiles").glob("*"))
    store.close()


def test_worker_failure_is_recorded_and_the_run_continues(cfg, capsys):
    keys = sectors(cfg.region, ring=1)
    failing = [keys[0], keys[5]]  # the first sector submitted, and one later on
    path = make_extract(cfg)
    store = SectorStore(cfg.paths.store)
    tiles = FailingTiles(keys, failing)
    with pytest.raises(CollectError) as info:
        run_collect(cfg, store, tiles, path)
    # Every other sector was collected and committed, the failed ones were not.
    assert store.done() == set(keys) - set(failing)
    assert str(info.value) == (
        f"2 of {len(keys)} sectors failed; the obstacle extract is kept, run collect again to retry them"
    )
    err = capsys.readouterr().err.splitlines()
    for lat, lon in failing:
        assert f"sector {lat},{lon} failed: connection reset" in err
    assert err[-1] == "failed sectors (lat,lon): " + " ".join(f"{a},{b}" for a, b in sorted(failing))
    assert not list((cfg.paths.work / "tiles").glob("*"))
    assert path.exists()

    # A rerun retries only the failed sectors, and then the region is complete.
    again = FakeTiles(keys)
    assert run_collect(cfg, store, again, path) == len(failing)
    assert sorted(again.downloads) == sorted(failing)
    assert store.done() == set(keys)
    assert not path.exists()
    store.close()


def test_cli_collect_failure_exits_2(cfg, tmp_path, monkeypatch, capsys):
    from msagen import collect

    keys = sectors(cfg.region, ring=1)
    override = tmp_path / "o.toml"
    override.write_text(
        '[region]\nsouth = 10\nnorth = 11\nwest = 20\neast = 21\n'
        f'[paths]\nwork = "{cfg.paths.work.as_posix()}"\n'
        f'store = "{cfg.paths.store.as_posix()}"\n'
        f'output = "{cfg.paths.output.as_posix()}"\n',
        encoding="utf-8",
    )
    path = make_extract(cfg)
    monkeypatch.setattr(collect, "TileSource", lambda **kw: FailingTiles(keys, [keys[3]]))
    assert cli.main(["--config", str(override), "collect"]) == 2
    err = capsys.readouterr().err.splitlines()
    assert err[-1] == (
        f"msagen: 1 of {len(keys)} sectors failed; the obstacle extract is kept,"
        " run collect again to retry them"
    )
    assert path.exists()


SOURCE = {
    "building_min_height_m": "45.0",
    "building_min_levels": "12",
    "meters_per_level": "3.2",
    "planet_file": "planet-261207.osm.pbf",
    "planet_md5": "0123456789abcdef0123456789abcdef",
}


def test_collect_copies_extract_settings_into_store_meta(cfg):
    path = make_extract(cfg, source=SOURCE)
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(set()), path, limit=1)
    assert {k: store.get_meta(k) for k in SOURCE} == SOURCE
    store.close()


def test_collect_records_unknown_settings_of_a_legacy_extract(cfg):
    # The extract as the code of FILTER_VERSION "2" wrote it: only these two meta keys.
    cfg.paths.work.mkdir(parents=True)
    path = cfg.paths.work / "obstacles.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute(
        "CREATE TABLE obstacle (type TEXT NOT NULL, height_m REAL, lat REAL NOT NULL,"
        " lon REAL NOT NULL, lat_i INTEGER NOT NULL, lon_i INTEGER NOT NULL)"
    )
    db.executemany("INSERT INTO meta VALUES (?, ?)", [("snapshot", "2026-12-08"), ("filter_version", "2")])
    db.commit()
    db.close()
    store = SectorStore(cfg.paths.store)
    store.set_meta("planet_file", "older.osm.pbf")
    run_collect(cfg, store, FakeTiles(set()), path, limit=1)
    assert {k: store.get_meta(k) for k in SOURCE} == dict.fromkeys(SOURCE, "unknown")
    assert store.get_meta("filter_version") == "2"
    store.close()


# --- doubtful objects and the highest obstacle ------------------------------


def test_doubted_turbine_counts_as_untagged(tmp_path):
    tiles = FakeTiles({(10, 20)}, np.full((100, 100), 187.0))
    obstacles = [
        Obstacle("wind_turbine", 308.0, 10.55, 20.55, "n1"),
        Obstacle("wind_turbine", 200.0, 10.15, 20.85, "n2"),
    ]
    rec = collect_sector(10, 20, tiles, obstacles, tmp_path / "work", "s", "7")
    assert rec.counts["wind_turbine"] == (1, 1)
    assert rec.tagged_top["wind_turbine"][5, 5] == NONE
    assert rec.untagged_ground["wind_turbine"][5, 5] == 187
    assert rec.doubtful == (
        Doubtful("n1", "obstacle", "wind_turbine", 10.55, 20.55, 308.0, None,
                 "turbine taller than any on land"),
    )
    assert rec.highest == Highest("n2", "wind_turbine", 200.0, 187.0, 10.15, 20.85)


def test_turbine_at_sea_keeps_its_height(tmp_path):
    obstacles = [Obstacle("wind_turbine", 308.0, 10.55, 20.55, "n1")]
    rec = collect_sector(10, 20, FakeTiles(set()), obstacles, tmp_path / "work", "s", "7")
    assert rec.tagged_top["wind_turbine"][5, 5] == 308
    assert rec.doubtful == ()


def test_name_clears_a_tower_as_high_as_its_ground(tmp_path):
    tiles = FakeTiles({(10, 20)}, np.full((100, 100), 400.0))
    obstacles = [
        Obstacle("tower", 410.0, 10.55, 20.55, "n1"),
        Obstacle("tower", 410.0, 10.15, 20.85, "n2", named=True),
    ]
    rec = collect_sector(10, 20, tiles, obstacles, tmp_path / "work", "s", "7")
    assert [(d.osm_id, d.reason) for d in rec.doubtful] == [
        ("n1", "height equals the ground elevation")
    ]
    assert rec.highest.osm_id == "n2"


def test_support_decides_in_collect(tmp_path):
    tiles = FakeTiles({(10, 20)}, np.full((100, 100), 340.0))
    obstacles = [
        Obstacle("building", 346.0, 10.55, 20.55, "w1", True, support="weak"),
        Obstacle("building", 346.0, 10.15, 20.85, "w2", True, support="strong"),
        Obstacle("wind_turbine", 285.0, 10.25, 20.25, "n3", support="strong"),
        Obstacle("wind_turbine", 285.0, 10.35, 20.35, "n4"),
        # already lowered by its floors: strong, so the ground does not matter
        Obstacle("building", 390.0, 10.45, 20.45, "w5", True, 900.0, "height does not fit the floors", "strong"),
    ]
    rec = collect_sector(10, 20, tiles, obstacles, tmp_path / "work", "s", "7")
    ground = "height equals the ground elevation"
    assert rec.doubtful == (
        Doubtful("w1", "obstacle", "building", 10.55, 20.55, 346.0, None, ground),
        Doubtful("n4", "obstacle", "wind_turbine", 10.35, 20.35, 285.0, None,
                 "turbine taller than any on land"),
        Doubtful("w5", "obstacle", "building", 10.45, 20.45, 900.0, 390.0,
                 "height does not fit the floors"),
    )
    assert rec.counts["building"] == (2, 1)
    assert rec.tagged_top["wind_turbine"][2, 2] == 625
    assert rec.highest.osm_id == "w5"


def test_named_floor_count_on_high_ground_is_kept_through_the_pipeline(cfg, tmp_path):
    from msagen import osm

    ground = np.full((100, 100), 245.0)
    tags = lambda *kv: "".join(f'<tag k="{k}" v="{v}"/>' for k, v in kv)  # noqa: E731
    text = (
        "<?xml version='1.0' encoding='UTF-8'?><osm version=\"0.6\">"
        f'<node id="1" lat="10.25" lon="20.5">{tags(("building", "yes"), ("name", "A"), ("building:levels", 80))}</node>'
        f'<node id="2" lat="10.75" lon="20.5">{tags(("building", "yes"), ("name", "B"), ("height", 240))}</node>'
        "</osm>"
    )
    src = tmp_path / "planet-261201.osm"
    src.write_text(text, encoding="utf-8")
    cfg.paths.work.mkdir(parents=True, exist_ok=True)
    extract_path = cfg.paths.work / "obstacles.sqlite"
    osm.filter_obstacles([src], extract_path, cfg.obstacles)
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(sectors(cfg.region, ring=1), ground), extract_path,
                delete_extract_when_done=False)
    rec, doubts = store.get(10, 20), store.doubtful()
    store.close()
    assert [(d.osm_id, d.claimed_m, d.used_m, d.reason) for d in doubts] == [
        ("n2", 240.0, None, "height equals the ground elevation")
    ]
    # n1: 80 floors at the default meters per level, on 245 m of ground
    assert rec.counts["building"] == (1, 1)
    assert rec.tagged_top["building"].max() == 485


def test_named_building_on_low_ground_is_kept(tmp_path):
    tiles = FakeTiles({(10, 20)}, np.full((100, 100), -11.0))
    obstacles = [Obstacle("building", 300.0, 10.55, 20.55, "w1", True, support="weak")]
    rec = collect_sector(10, 20, tiles, obstacles, tmp_path / "work", "s", "7")
    assert rec.doubtful == ()
    assert rec.tagged_top["building"][5, 5] == 289


def test_height_is_compared_with_the_ground_at_the_obstacle(tmp_path):
    data = np.full((100, 100), 10.0)
    data[:50] = 400.0  # the northern half stands high
    data[0, 0] = 900.0
    obstacles = [
        Obstacle("tower", 410.0, 10.15, 20.55, "n1"),  # on low ground
        Obstacle("tower", 410.0, 10.85, 20.55, "n2"),
    ]
    rec = collect_sector(10, 20, FakeTiles({(10, 20)}, data), obstacles, tmp_path / "work", "s", "7")
    assert [(d.osm_id, d.reason) for d in rec.doubtful] == [
        ("n2", "height equals the ground elevation")
    ]
    assert rec.tagged_top["tower"][1, 5] == 420


def test_doubts_of_the_extract_are_passed_on(tmp_path):
    tiles = FakeTiles({(10, 20)}, np.full((100, 100), 100.0))
    obstacles = [
        Obstacle("building", 126.0, 10.55, 20.55, "w1", True, 654.0, "height does not fit the floors"),
        Obstacle("building", None, 10.15, 20.85, "w2", False, 800.0, "tall building without support"),
        Obstacle("building", None, 10.25, 20.85, "w3"),  # merely unknown
        Obstacle("building", 880.0, 10.35, 20.85, "w4", True),
        Obstacle("building", 840.0, 10.45, 20.85, "w5", True, 890.0, "height does not fit the floors"),
    ]
    rec = collect_sector(10, 20, tiles, obstacles, tmp_path / "work", "s", "7")
    assert rec.doubtful == (
        Doubtful("w1", "obstacle", "building", 10.55, 20.55, 654.0, 126.0,
                 "height does not fit the floors"),
        Doubtful("w2", "obstacle", "building", 10.15, 20.85, 800.0, None,
                 "tall building without support"),
        Doubtful("w4", "obstacle", "building", 10.35, 20.85, 880.0, None,
                 "above the tallest known structure"),
        Doubtful("w5", "obstacle", "building", 10.45, 20.85, 890.0, None,
                 "above the tallest known structure"),
    )
    assert rec.counts["building"] == (1, 4)
    assert rec.tagged_top["building"][5, 5] == 226
    assert rec.highest == Highest("w1", "building", 126.0, 100.0, 10.55, 20.55)


def test_highest_is_the_top_not_the_height(tmp_path):
    data = np.full((100, 100), 10.0)
    data[:50] = 500.0  # the northern half stands high
    obstacles = [
        Obstacle("mast", 300.0, 10.15, 20.15, "n1"),
        Obstacle("chimney", 100.0, 10.85, 20.85, "n2"),
        Obstacle("tower", 50.0, 10.85, 20.15, "n3"),
        Obstacle("mast", None, 10.85, 20.25, "n4"),
    ]
    rec = collect_sector(10, 20, FakeTiles({(10, 20)}, data), obstacles, tmp_path / "work", "s", "7")
    assert rec.highest == Highest("n2", "chimney", 100.0, 500.0, 10.85, 20.85)
    empty = collect_sector(10, 20, FakeTiles(set()), [], tmp_path / "work", "s", "7")
    assert (empty.highest, empty.doubtful) == (None, ())


DOUBTED = Obstacle("building", 6.0, 10.5, 20.5, "w1", False, 600.0, "height does not fit the floors")


def review_rows(cfg):
    path = cfg.paths.output.parent / "osm-review.csv"
    return [line.split(",")[7] for line in path.read_text(encoding="utf-8").splitlines()[1:]]


def test_collect_writes_the_review(cfg):
    path = make_extract(cfg, [DOUBTED])
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(set()), path)
    assert review_rows(cfg) == ["w1"]
    assert store.highest(10, 20) == Highest("w1", "building", 6.0, 0.0, 10.5, 20.5)
    # A run with nothing left to collect writes it again.
    (cfg.paths.output.parent / "osm-review.csv").unlink()
    assert run_collect(cfg, store, FakeTiles(set()), path) == 0
    assert review_rows(cfg) == ["w1"]
    store.close()


def test_collect_writes_the_review_when_sectors_fail(cfg):
    keys = sectors(cfg.region, ring=1)
    path = make_extract(cfg, [DOUBTED])
    store = SectorStore(cfg.paths.store)
    with pytest.raises(CollectError, match="1 of"):
        run_collect(cfg, store, FailingTiles(keys, [(9, 19)]), path)
    assert review_rows(cfg) == ["w1"]
    store.close()


def test_locked_review_does_not_fail_the_run(cfg, monkeypatch, capsys):
    from msagen import review

    def locked(store, path):
        raise PermissionError("in use")

    monkeypatch.setattr(review, "write_review", locked)
    path = make_extract(cfg, [DOUBTED])
    store = SectorStore(cfg.paths.store)
    assert run_collect(cfg, store, FakeTiles(set()), path) == len(sectors(cfg.region, ring=1))
    assert not path.exists()
    err = capsys.readouterr().err
    assert "osm-review.csv" in err and "in use" in err
    store.close()


# --- one obstacle filter per store -----------------------------------------


def store_with_filter(cfg, *versions):
    """A store with one sector per filter version, the first outside the region."""
    store = SectorStore(cfg.paths.store)
    for (lat, lon), version in zip([(40, 40), (9, 19), (9, 20)], versions):
        store.put(collect_sector(lat, lon, FakeTiles(set()), [], cfg.paths.work, "s", version))
    return store


@pytest.mark.parametrize("versions", [("6",), ("7", "6"), ("6", "7")])
def test_collect_refuses_to_mix_filter_versions(cfg, versions):
    store = store_with_filter(cfg, *versions)
    before = store.done()
    path = make_extract(cfg)
    tiles = FakeTiles(sectors(cfg.region, ring=1))
    with pytest.raises(CollectError) as info:
        run_collect(cfg, store, tiles, path)
    message = str(info.value)
    assert "filter version 6" in message and "has 7" in message and "empty store" in message
    assert "\n" not in message
    assert store.done() == before
    assert store.get_meta("filter_version") is None
    assert tiles.downloads == []
    path.unlink()  # still there, and closed
    store.close()


def test_collect_adds_to_a_store_of_the_same_filter(cfg):
    store = store_with_filter(cfg, "7", "7")
    assert run_collect(cfg, store, FakeTiles(set()), make_extract(cfg)) == len(sectors(cfg.region, ring=1)) - 1
    store.close()


def test_complete_store_of_another_filter_is_left_alone(cfg):
    store = SectorStore(cfg.paths.store)
    run_collect(cfg, store, FakeTiles(set()), make_extract(cfg))
    path = cfg.paths.work / "obstacles.sqlite"
    ObstacleExtract.create(path, "s", "8", [])
    assert run_collect(cfg, store, FakeTiles(set()), path) == 0
    store.close()


def test_cli_collect_with_another_filter_exits_2(cfg, tmp_path, capsys):
    store_with_filter(cfg, "6").close()
    make_extract(cfg)
    override = tmp_path / "o.toml"
    override.write_text(
        '[region]\nsouth = 10\nnorth = 11\nwest = 20\neast = 21\n'
        f'[paths]\nwork = "{cfg.paths.work.as_posix()}"\n'
        f'store = "{cfg.paths.store.as_posix()}"\n'
        f'output = "{cfg.paths.output.as_posix()}"\n',
        encoding="utf-8",
    )
    assert cli.main(["--config", str(override), "collect"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("msagen: ") and "filter version 6" in err
    assert err.count("\n") == 1
