import dataclasses
import sqlite3
from datetime import datetime, timezone

import numpy as np
import pytest

from msagen import cli
from msagen.config import load_config
from msagen.dem import TileRef
from msagen.sectors import NONE
from msagen.status import CleanError, clean, status_report
from msagen.store import Doubtful, SectorRecord, SectorStore
from msagen.types import OBSTACLE_TYPES


@pytest.fixture
def cfg(tmp_path):
    base = load_config(override=None)
    return dataclasses.replace(
        base,
        region=dataclasses.replace(base.region, south=10, north=11, west=20, east=21),
        paths=dataclasses.replace(
            base.paths,
            work=tmp_path / "work",
            store=tmp_path / "store" / "s.sqlite",
            output=tmp_path / "output" / "msa.json",
        ),
        download=dataclasses.replace(base.download, workers=2),
    )


def record(lat, lon, product="glo30", etag="e1", version="0.1", osm="2026-12-01T00:00:00Z"):
    empty = np.full((10, 10), NONE, dtype=np.int16)
    return SectorRecord(
        lat, lon, np.zeros((10, 10), dtype=np.int16),
        {t: empty for t in OBSTACLE_TYPES}, {t: empty for t in OBSTACLE_TYPES},
        {t: (0, 0) for t in OBSTACLE_TYPES}, product,
        None if product == "none" else f"tile_{lat}_{lon}",
        None if product == "none" else etag, None, osm, "7", version, "2026-12-02T00:00:00Z",
    )


@pytest.fixture
def store(cfg):
    cfg.paths.store.parent.mkdir(parents=True)
    s = SectorStore(cfg.paths.store)
    s.set_meta("osm_snapshot", "2026-12-01T00:00:00Z")
    s.put(record(10, 20))
    s.put(record(10, 21))
    s.put(record(11, 20, product="none"))
    s.put(record(40, 40))  # outside region and ring
    yield s
    s.close()


NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)


def test_status_counts(cfg, store):
    (cfg.paths.work).mkdir()
    (cfg.paths.work / "planet-261201.osm.pbf.part").write_bytes(b"x")
    text = status_report(cfg, store, now=NOW)
    lines = text.splitlines()
    assert lines[0] == "sectors: 3 of 9 done (region plus ring)"
    assert lines[1] == "dem products: glo30 2, none 1"
    assert lines[2] == "osm snapshot: 2026-12-01T00:00:00Z (10 days old)"
    assert "generator versions: 0.1" in lines
    assert lines[-1] == (
        "work: planet absent; partial planet planet-261201.osm.pbf.part; extract absent"
    )


def test_status_extract_and_planet(cfg, store):
    cfg.paths.work.mkdir()
    (cfg.paths.work / "planet-261201.osm.pbf").write_bytes(b"x")
    (cfg.paths.work / "obstacles.sqlite").write_bytes(b"x")
    last = status_report(cfg, store, now=NOW).splitlines()[-1]
    assert last == (
        "work: planet planet-261201.osm.pbf; partial planet absent; extract obstacles.sqlite"
    )


class FakeTiles:
    def __init__(self, etags):
        self.etags = etags
        self.resolved = []

    def resolve_stored(self, product, lat, lon):
        self.resolved.append((product, lat, lon))
        return TileRef(product, f"tile_{lat}_{lon}", f"fake://{lat}/{lon}")

    def head(self, ref):
        etag = self.etags[ref.name]
        if isinstance(etag, Exception):
            raise etag
        return etag, None


def test_status_changed_etag(cfg, store):
    tiles = FakeTiles({"tile_10_20": "e1", "tile_10_21": "e2"})
    text = status_report(cfg, store, tiles, now=NOW)
    assert "tiles changed upstream: 1" in text
    assert "  10,21: ETag changed (e1 -> e2)" in text
    assert "10,20" not in text.split("tiles changed upstream")[1]
    # only sectors with a tile are checked, with the product stored for them
    assert sorted(tiles.resolved) == [("glo30", 10, 20), ("glo30", 10, 21)]


def test_status_all_current(cfg, store):
    tiles = FakeTiles({"tile_10_20": "e1", "tile_10_21": "e1"})
    lines = status_report(cfg, store, tiles, now=NOW).splitlines()
    assert lines[-2:] == ["tiles changed upstream: none", "tile checks failed: none"]


def test_status_counts_failed_checks_apart_from_changes(cfg, store):
    tiles = FakeTiles({"tile_10_20": TimeoutError("timed out"), "tile_10_21": "e2"})
    lines = status_report(cfg, store, tiles, now=NOW).splitlines()
    assert lines[-4:] == [
        "tiles changed upstream: 1",
        "  10,21: ETag changed (e1 -> e2)",
        "tile checks failed: 1",
        "  10,20: check failed (timed out)",
    ]
    tiles = FakeTiles({"tile_10_20": TimeoutError("timed out"), "tile_10_21": OSError("reset")})
    lines = status_report(cfg, store, tiles, now=NOW).splitlines()
    assert lines[-4:] == [
        "tiles changed upstream: none",
        "tile checks failed: 2",
        "  10,20: check failed (timed out)",
        "  10,21: check failed (reset)",
    ]


def test_clean_spares_store_and_output(cfg, store):
    (cfg.paths.work / "tiles").mkdir(parents=True)
    (cfg.paths.work / "tiles" / "a.tif.part").write_bytes(b"x")
    (cfg.paths.work / "planet-1.osm.pbf").write_bytes(b"x")
    cfg.paths.output.parent.mkdir()
    cfg.paths.output.write_text("{}")
    removed = clean(cfg)
    assert sorted(p.name for p in removed) == ["planet-1.osm.pbf", "tiles"]
    assert cfg.paths.work.is_dir()
    assert list(cfg.paths.work.iterdir()) == []
    assert cfg.paths.store.exists()
    assert cfg.paths.output.read_text() == "{}"


def test_clean_missing_work(cfg):
    assert clean(cfg) == []


def _refusal_cfg(cfg, tmp_path, work, store, output):
    paths = dataclasses.replace(
        cfg.paths, work=tmp_path / work, store=tmp_path / store, output=tmp_path / output
    )
    (tmp_path / work).mkdir(parents=True, exist_ok=True)
    (tmp_path / work / "keep.txt").write_text("k")
    return dataclasses.replace(cfg, paths=paths)


@pytest.mark.parametrize(
    "work, store, output",
    [
        ("w", "w/sub/s.sqlite", "out/m.json"),  # work contains the store
        ("w", "st/s.sqlite", "w/sub/m.json"),  # work contains the output
        ("st/w", "st/s.sqlite", "out/m.json"),  # work inside the store folder
        ("out/w", "st/s.sqlite", "out/m.json"),  # work inside the output folder
    ],
    ids=["contains-store", "contains-output", "inside-store-folder", "inside-output-folder"],
)
def test_clean_refuses_dangerous_work(cfg, tmp_path, work, store, output):
    bad = _refusal_cfg(cfg, tmp_path, work, store, output)
    with pytest.raises(CleanError):
        clean(bad)
    assert (tmp_path / work / "keep.txt").exists()


def test_clean_refuses_project_root(cfg, tmp_path):
    from msagen import status

    bad = dataclasses.replace(cfg, paths=dataclasses.replace(cfg.paths, work=status.PROJECT_ROOT))
    with pytest.raises(CleanError):
        clean(bad)


def test_clean_allows_sibling_work_folder(cfg, tmp_path):
    ok = _refusal_cfg(cfg, tmp_path, "work", "st/s.sqlite", "out/m.json")
    assert [p.name for p in clean(ok)] == ["keep.txt"]


def test_clean_refuses_work_equal_store(cfg, tmp_path):
    paths = dataclasses.replace(cfg.paths, work=tmp_path / "x", store=tmp_path / "x")
    with pytest.raises(CleanError):
        clean(dataclasses.replace(cfg, paths=paths))


def write_override(cfg, path):
    path.write_text(
        f'[region]\nsouth=10\nnorth=11\nwest=20\neast=21\n[paths]\n'
        f'work="{cfg.paths.work.as_posix()}"\nstore="{cfg.paths.store.as_posix()}"\n'
        f'output="{cfg.paths.output.as_posix()}"\n'
    )
    return path


def test_cli_status_without_store_does_not_create_it(cfg, tmp_path, capsys):
    override = write_override(cfg, tmp_path / "c.toml")
    assert cli.main(["--config", str(override), "status"]) == 0
    assert "no store yet" in capsys.readouterr().out
    assert not cfg.paths.store.exists()


def test_cli_status_with_store(cfg, store, tmp_path, capsys):
    override = write_override(cfg, tmp_path / "c.toml")
    assert cli.main(["--config", str(override), "status"]) == 0
    assert "sectors: 3 of 9 done" in capsys.readouterr().out


def test_cli_clean_refusal_is_one_line_exit_2(cfg, tmp_path, capsys):
    override = write_override(cfg, tmp_path / "c.toml")
    text = override.read_text().replace(
        f'work="{cfg.paths.work.as_posix()}"', f'work="{tmp_path.as_posix()}"'
    )
    override.write_text(text)
    assert cli.main(["--config", str(override), "clean"]) == 2
    assert capsys.readouterr().err.startswith("msagen: refusing to clean")


def test_cli_clean(cfg, tmp_path, capsys):
    override = write_override(cfg, tmp_path / "c.toml")
    cfg.paths.work.mkdir()
    (cfg.paths.work / "f").write_bytes(b"x")
    assert cli.main(["--config", str(override), "clean"]) == 0
    assert not (cfg.paths.work / "f").exists()
    assert "f" in capsys.readouterr().out


def test_cli_status_reads_while_collect_writes(cfg, store, tmp_path, capsys):
    override = write_override(cfg, tmp_path / "c.toml")
    writer = sqlite3.connect(cfg.paths.store, timeout=0.1)
    try:
        writer.execute("BEGIN IMMEDIATE")  # collect holds the write lock
        writer.execute("DELETE FROM sectors WHERE lat = 10")
        before = cfg.paths.store.read_bytes()
        assert cli.main(["--config", str(override), "status"]) == 0
        assert cfg.paths.store.read_bytes() == before
    finally:
        writer.rollback()
        writer.close()
    assert "sectors: 3 of 9 done" in capsys.readouterr().out


def test_status_peaks_line(cfg, store):
    assert "peaks: none" in status_report(cfg, store, now=NOW).splitlines()
    grid = np.full((10, 10), NONE, dtype=np.int16)
    grid[1, 1] = 3000
    store.replace_peaks(
        {(10, 20): (grid, 3, 1), (40, 40): (grid, 2, 0)}, "2026-12-09T00:00:00Z", "1", []
    )
    lines = status_report(cfg, store, now=NOW).splitlines()
    assert "peaks: 2026-12-09T00:00:00Z (5 accepted, 1 rejected)" in lines
    assert not any(line == "peaks: none" for line in lines)


def test_cli_status_on_a_version_1_store(cfg, tmp_path, capsys):
    from test_store import write_v1_store

    cfg.paths.store.parent.mkdir(parents=True)
    write_v1_store(cfg.paths.store)
    before = cfg.paths.store.read_bytes()
    override = write_override(cfg, tmp_path / "c.toml")
    assert cli.main(["--config", str(override), "status"]) == 0
    assert cfg.paths.store.read_bytes() == before
    lines = capsys.readouterr().out.splitlines()
    assert "peaks: none" in lines
    assert "doubtful objects: 0" in lines


def test_status_doubtful_line(cfg, store):
    assert "doubtful objects: 0" in status_report(cfg, store, now=NOW).splitlines()
    rec = record(10, 20)
    rec.doubtful = (
        Doubtful("w1", "obstacle", "building", 10.5, 20.5, 600.0, 6.0, "r"),
        Doubtful("n2", "obstacle", "mast", 10.5, 20.5, 700.0, None, "r"),
    )
    store.put(rec)
    assert "doubtful objects: 2" in status_report(cfg, store, now=NOW).splitlines()


def test_status_warns_about_mixed_obstacle_filters(cfg, store):
    warning = "sectors from different obstacle filters: collect into an empty store to redo them"
    assert warning not in status_report(cfg, store, now=NOW)
    rec = record(40, 40)  # outside the region, but collect would refuse it too
    rec.filter_version = "8"
    store.put(rec)
    assert status_report(cfg, store, now=NOW).splitlines().count(warning) == 1
