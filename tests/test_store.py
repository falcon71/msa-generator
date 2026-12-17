import sqlite3

import numpy as np
import pytest

from msagen import store as store_mod
from msagen.sectors import NONE, SUB
from msagen.store import Doubtful, Highest, SectorRecord, SectorStore
from msagen.types import OBSTACLE_TYPES


def make_rec(lat=47, lon=8, seed=1, product="glo30"):
    rng = np.random.default_rng(seed)

    def arr():
        return rng.integers(-500, 9000, (SUB, SUB)).astype(np.int16)

    tagged = {t: np.full((SUB, SUB), NONE, dtype=np.int16) for t in OBSTACLE_TYPES}
    untagged = {t: np.full((SUB, SUB), NONE, dtype=np.int16) for t in OBSTACLE_TYPES}
    tagged["mast"] = arr()
    untagged["building"] = arr()
    counts = {t: (0, 0) for t in OBSTACLE_TYPES}
    counts["mast"] = (12, 3)
    counts["building"] = (0, 7)
    return SectorRecord(
        lat, lon, arr(), tagged, untagged, counts, product, "tile_N47_E008",
        'W/"etag"', "Mon, 01 Jan 2024", "2026-12-01T00:00:00Z", "f1", "0.1.0",
        "2026-12-14T10:00:00Z",
    )


def assert_same(a, b):
    assert (a.lat, a.lon) == (b.lat, b.lon)
    assert a.terrain.dtype == np.int16
    assert np.array_equal(a.terrain, b.terrain)
    for t in OBSTACLE_TYPES:
        assert a.tagged_top[t].dtype == np.int16
        assert np.array_equal(a.tagged_top[t], b.tagged_top[t])
        assert np.array_equal(a.untagged_ground[t], b.untagged_ground[t])
    assert a.counts == b.counts
    for f in ("dem_product", "tile", "etag", "last_modified", "osm_timestamp",
              "filter_version", "generator_version", "processed_at"):
        assert getattr(a, f) == getattr(b, f)


def test_roundtrip(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    rec = make_rec()
    s.put(rec)
    assert_same(s.get(47, 8), rec)
    assert s.get(47, 9) is None
    s.close()
    s = SectorStore(tmp_path / "s.db")
    assert_same(s.get(47, 8), rec)


def test_roundtrip_none_metadata(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    rec = make_rec(product="none")
    rec.tile = rec.etag = rec.last_modified = None
    s.put(rec)
    assert_same(s.get(47, 8), rec)


def test_replace(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    s.put(make_rec(seed=1))
    new = make_rec(seed=2, product="glo90")
    s.put(new)
    assert_same(s.get(47, 8), new)
    assert s.done() == {(47, 8)}


def test_done_and_has(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    assert s.done() == set()
    s.put(make_rec(47, 8))
    s.put(make_rec(-33, -180))
    assert s.done() == {(47, 8), (-33, -180)}
    assert s.has(-33, -180) and not s.has(0, 0)
    got = s.records([(47, 8), (0, 0), (-33, -180)])
    assert set(got) == {(47, 8), (-33, -180)}


def test_meta(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    assert s.get_meta("schema_version") == "3"
    assert s.get_meta("osm_snapshot") is None
    s.set_meta("osm_snapshot", "a")
    s.set_meta("osm_snapshot", "b")
    s.close()
    assert SectorStore(tmp_path / "s.db").get_meta("osm_snapshot") == "b"


def test_uncommitted_sector_absent(tmp_path, monkeypatch):
    path = tmp_path / "s.db"
    s = SectorStore(path)
    calls = []
    real = store_mod._encode

    def failing(arr):
        calls.append(1)
        if len(calls) == 4:
            raise RuntimeError("boom")
        return real(arr)

    monkeypatch.setattr(store_mod, "_encode", failing)
    with pytest.raises(RuntimeError):
        s.put(make_rec())
    assert len(calls) == 4  # failed after the sector row and a type row were written
    s.close()
    s = SectorStore(path)
    assert not s.has(47, 8)
    assert s.done() == set()
    assert s._conn.execute("SELECT COUNT(*) FROM sector_types").fetchone()[0] == 0


def test_failed_replace_keeps_old_record(tmp_path, monkeypatch):
    s = SectorStore(tmp_path / "s.db")
    old = make_rec(seed=1)
    s.put(old)
    real = store_mod._encode
    n = []

    def failing(arr):
        n.append(1)
        if len(n) == 5:
            raise RuntimeError("boom")
        return real(arr)

    monkeypatch.setattr(store_mod, "_encode", failing)
    with pytest.raises(RuntimeError):
        s.put(make_rec(seed=2))
    assert_same(s.get(47, 8), old)


def test_readonly_store_reads_while_another_connection_writes(tmp_path):
    path = tmp_path / "s.db"
    s = SectorStore(path)
    s.put(make_rec(47, 8))
    s.set_meta("osm_snapshot", "a")
    s.close()
    writer = sqlite3.connect(path)
    try:
        writer.execute("BEGIN IMMEDIATE")  # like collect in the middle of a put
        writer.execute("DELETE FROM sectors")
        before = path.read_bytes()
        ro = SectorStore(path, readonly=True)
        try:
            assert ro.done() == {(47, 8)}  # the committed state
            assert ro.get_meta("osm_snapshot") == "a"
            assert len(ro.provenance()) == 1
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                ro.set_meta("osm_snapshot", "b")
        finally:
            ro.close()
        assert path.read_bytes() == before
    finally:
        writer.rollback()
        writer.close()


def test_readonly_store_never_creates_a_file(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        SectorStore(tmp_path / "absent.db", readonly=True)
    assert not (tmp_path / "absent.db").exists()


def peak_grid(cell=None, value=0):
    grid = np.full((SUB, SUB), NONE, dtype=np.int16)
    if cell is not None:
        grid[cell] = value
    return grid


def test_replace_peaks_replaces(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    assert s.peaks([(47, 8)]) == {}
    assert s.peak_totals() == (0, 0, 0)
    s.replace_peaks(
        {(47, 8): (peak_grid((2, 3), 4000), 2, 1), (46, 8): (peak_grid(), 0, 3)}, "snap-a", "1", []
    )
    got = s.peaks([(47, 8), (46, 8), (0, 0)])
    assert set(got) == {(47, 8), (46, 8)}
    assert got[(47, 8)].dtype == np.int16
    assert np.array_equal(got[(47, 8)], peak_grid((2, 3), 4000))
    assert s.peak_totals() == (2, 4, 1)  # only (47, 8) has an accepted peak
    s.replace_peaks({(-33, -180): (peak_grid((0, 9), 120), 1, 0)}, "snap-b", "1", [])
    s.close()
    s = SectorStore(tmp_path / "s.db")  # reopening keeps them
    assert s.peaks([(47, 8), (46, 8)]) == {}
    assert np.array_equal(s.peaks([(-33, -180)])[(-33, -180)], peak_grid((0, 9), 120))
    assert s.peak_totals() == (1, 0, 1)
    assert s.get_meta("peaks_snapshot") == "snap-b"
    assert s.get_meta("peaks_filter_version") == "1"


def test_replace_peaks_atomic(tmp_path, monkeypatch):
    path = tmp_path / "s.db"
    s = SectorStore(path)
    doubted = peak_doubt("n1")
    s.put(rec_with([doubt("w1")]))
    s.replace_peaks({(47, 8): (peak_grid((2, 3), 4000), 2, 1)}, "snap-a", "1", [doubted])
    real = store_mod._encode
    calls = []

    def failing(arr):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("boom")
        return real(arr)

    monkeypatch.setattr(store_mod, "_encode", failing)
    with pytest.raises(RuntimeError, match="boom"):
        s.replace_peaks(
            {(10, 10): (peak_grid((0, 0), 1), 1, 0), (11, 10): (peak_grid((0, 0), 2), 1, 0)},
            "snap-b",
            "2",
            [peak_doubt("n2")],
        )
    assert len(calls) == 2  # failed after the old rows were deleted and a new one written
    s.close()
    s = SectorStore(path)
    got = s.peaks([(47, 8), (10, 10), (11, 10)])
    assert set(got) == {(47, 8)}
    assert np.array_equal(got[(47, 8)], peak_grid((2, 3), 4000))
    assert s.peak_totals() == (2, 1, 1)
    assert s.get_meta("peaks_snapshot") == "snap-a"
    assert s.get_meta("peaks_filter_version") == "1"
    assert s.doubtful() == [doubted, doubt("w1")]


# The schema as version 1 of the store created it, kept verbatim: stores collected
# before the peak table existed look exactly like this.
V1_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sectors (
    lat INTEGER NOT NULL, lon INTEGER NOT NULL,
    terrain BLOB NOT NULL,
    dem_product TEXT NOT NULL, tile TEXT, etag TEXT, last_modified TEXT,
    osm_timestamp TEXT NOT NULL, filter_version TEXT NOT NULL,
    generator_version TEXT NOT NULL, processed_at TEXT NOT NULL,
    PRIMARY KEY (lat, lon)
);
CREATE TABLE sector_types (
    lat INTEGER NOT NULL, lon INTEGER NOT NULL, type TEXT NOT NULL,
    tagged_top BLOB NOT NULL, untagged_ground BLOB NOT NULL,
    tagged_count INTEGER NOT NULL, untagged_count INTEGER NOT NULL,
    PRIMARY KEY (lat, lon, type)
);
"""


def write_v1_store(path):
    db = sqlite3.connect(path)
    db.executescript(V1_SCHEMA)
    db.executemany(
        "INSERT INTO meta VALUES (?, ?)",
        [("schema_version", "1"), ("osm_snapshot", "2026-12-01"), ("meters_per_level", "3.0")],
    )
    for lat, lon in [(47, 8), (47, 9), (-33, -180)]:
        terrain = np.full((SUB, SUB), lat * 10 + lon, dtype="<i2").tobytes()
        db.execute(
            "INSERT INTO sectors VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (lat, lon, terrain, "glo30", f"t{lat}{lon}", "e", None, "2026-12-01", "2", "0.1.0",
             "2026-12-02"),
        )
        for i, t in enumerate(OBSTACLE_TYPES):
            blob = np.full((SUB, SUB), i, dtype="<i2").tobytes()
            db.execute(
                "INSERT INTO sector_types VALUES (?,?,?,?,?,?,?)", (lat, lon, t, blob, blob, i, 1)
            )
    db.commit()
    db.close()


def dump(path):
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return {
            table: sorted(db.execute(f"SELECT * FROM {table}"))
            for table in ("meta", "sectors", "sector_types")
        }
    finally:
        db.close()


def test_v1_store_migrates(tmp_path):
    path = tmp_path / "s.db"
    write_v1_store(path)
    before = dump(path)
    raw = path.read_bytes()

    ro = SectorStore(path, readonly=True)
    try:
        assert ro.peaks([(47, 8), (0, 0)]) == {}
        assert ro.peak_totals() == (0, 0, 0)
        assert ro.get_meta("schema_version") == "1"
        assert ro.done() == {(47, 8), (47, 9), (-33, -180)}
        assert int(ro.get(47, 9).terrain[0, 0]) == 479
    finally:
        ro.close()
    assert path.read_bytes() == raw  # the read-only open wrote nothing
    assert sorted(p.name for p in tmp_path.iterdir()) == ["s.db"]

    s = SectorStore(path)
    s.close()
    after = dump(path)
    assert after["sectors"] == before["sectors"]
    assert after["sector_types"] == before["sector_types"]
    meta_before, meta_after = dict(before["meta"]), dict(after["meta"])
    assert meta_after == {**meta_before, "schema_version": "3"}
    s = SectorStore(path)
    try:
        assert s.peaks([(47, 8)]) == {}
        assert s.peak_totals() == (0, 0, 0)
        columns = [r[1] for r in s._conn.execute("PRAGMA table_info(sector_peaks)")]
        assert columns == ["lat", "lon", "grid", "accepted", "rejected"]
    finally:
        s.close()


# What version 2 added to version 1, kept verbatim.
V2_PEAKS = """
CREATE TABLE sector_peaks (
    lat INTEGER NOT NULL, lon INTEGER NOT NULL,
    grid BLOB NOT NULL,
    accepted INTEGER NOT NULL, rejected INTEGER NOT NULL,
    PRIMARY KEY (lat, lon)
);
UPDATE meta SET value = '2' WHERE key = 'schema_version';
"""


def test_v2_store_migrates(tmp_path):
    path = tmp_path / "s.db"
    write_v1_store(path)
    db = sqlite3.connect(path)
    db.executescript(V2_PEAKS)
    db.execute(
        "INSERT INTO sector_peaks VALUES (47, 8, ?, 2, 1)",
        (peak_grid((2, 3), 4000).astype("<i2").tobytes(),),
    )
    db.commit()
    db.close()
    before = dump(path)
    raw = path.read_bytes()

    ro = SectorStore(path, readonly=True)
    try:
        assert ro.doubtful() == []
        assert ro.highest(47, 8) is None
        assert ro.get_meta("schema_version") == "2"
        assert ro.peak_totals() == (2, 1, 1)
    finally:
        ro.close()
    assert path.read_bytes() == raw  # the read-only open wrote nothing
    assert sorted(p.name for p in tmp_path.iterdir()) == ["s.db"]

    s = SectorStore(path)
    try:
        assert s.doubtful() == []
        assert s.highest(47, 8) is None
        assert s.peak_totals() == (2, 1, 1)
        assert np.array_equal(s.peaks([(47, 8)])[(47, 8)], peak_grid((2, 3), 4000))
        columns = {
            table: [r[1] for r in s._conn.execute(f"PRAGMA table_info({table})")]
            for table in ("sector_highest", "doubtful")
        }
        assert columns == {
            "sector_highest": [
                "lat", "lon", "osm_id", "type", "height_m", "ground_m", "obj_lat", "obj_lon",
            ],
            "doubtful": [
                "osm_id", "source", "type", "lat", "lon", "claimed_m", "used_m", "reason",
            ],
        }
    finally:
        s.close()
    after = dump(path)
    assert after["sectors"] == before["sectors"]
    assert after["sector_types"] == before["sector_types"]
    assert dict(after["meta"]) == {**dict(before["meta"]), "schema_version": "3"}


def doubt(osm_id, lat=47.5, lon=8.5, source="obstacle", used=None, reason="r"):
    return Doubtful(osm_id, source, "building", lat, lon, 600.0, used, reason)


def peak_doubt(osm_id, claimed=9000.0, reason="too high above the terrain"):
    return Doubtful(osm_id, "peak", "peak", 47.5, 8.5, claimed, None, reason)


def rec_with(doubts=(), highest=None, lat=47, lon=8):
    rec = make_rec(lat, lon)
    rec.doubtful, rec.highest = tuple(doubts), highest
    return rec


def test_put_replaces_the_doubts_of_its_sector(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    corner = doubt("w5", 47.0, 8.0)
    s.put(rec_with([corner, doubt("w1")]))
    s.put(rec_with([doubt("w2", 48.0, 8.5)], lat=48))  # the sectors around keep theirs
    s.put(rec_with([doubt("w3", 47.5, 9.0)], lon=9))
    s.put(rec_with([doubt("w4", 46.99, 8.5)], lat=46))
    s.put(rec_with([corner, doubt("w1")]))  # again: no duplicates
    assert sorted(d.osm_id for d in s.doubtful()) == ["w1", "w2", "w3", "w4", "w5"]
    s.put(rec_with([doubt("w1", used=6.0, reason="other")]))  # w5 is no longer doubted
    got = {d.osm_id: d for d in s.doubtful()}
    assert sorted(got) == ["w1", "w2", "w3", "w4"]
    assert got["w1"] == doubt("w1", used=6.0, reason="other")
    s.close()


def test_doubt_follows_an_object_that_moved(tmp_path):
    # Its old sector was collected from an earlier extract and is not collected again.
    s = SectorStore(tmp_path / "s.db")
    s.put(rec_with([doubt("w1", 47.5, 8.5)]))
    moved = doubt("w1", 48.1, 8.5, used=6.0)
    s.put(rec_with([moved], lat=48))
    assert s.doubtful() == [moved]
    s.close()


def test_negative_coordinates_belong_to_their_sector(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    s.put(rec_with([doubt("w1", -0.5, -0.5)], lat=-1, lon=-1))
    s.put(rec_with(lat=0, lon=0))
    assert [d.osm_id for d in s.doubtful()] == ["w1"]
    s.put(rec_with(lat=-1, lon=-1))
    assert s.doubtful() == []
    s.close()


def test_peak_doubts_survive_a_put(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    peak = peak_doubt("n1")
    s.replace_peaks({}, "snap", "2", [peak])
    s.put(rec_with([doubt("n1")]))  # the same object, doubted as an obstacle too
    assert sorted(s.doubtful(), key=lambda d: d.source) == [doubt("n1"), peak]
    s.put(rec_with())
    assert s.doubtful() == [peak]
    s.close()


def test_replace_peaks_replaces_the_peak_doubts_only(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    s.put(rec_with([doubt("n1")]))
    s.replace_peaks({}, "snap-a", "2", [peak_doubt("n1"), peak_doubt("n2")])
    # Overlapping input files hold the same peak twice.
    s.replace_peaks({}, "snap-b", "2", [peak_doubt("n2", 8000.0), peak_doubt("n2", 8000.0)])
    assert s.doubtful() == [doubt("n1"), peak_doubt("n2", 8000.0)]
    s.replace_peaks({}, "snap-c", "2", [])
    assert s.doubtful() == [doubt("n1")]
    s.close()


def test_object_found_twice_in_a_sector_is_stored_once(tmp_path):
    # Overlapping input files hold the same object twice.
    s = SectorStore(tmp_path / "s.db")
    s.put(rec_with([doubt("w1"), doubt("w1")]))
    assert s.doubtful() == [doubt("w1")]
    s.close()


def test_doubt_without_an_id_is_not_stored(tmp_path):
    # Obstacles of an extract older than the ids cannot be told apart or looked up.
    s = SectorStore(tmp_path / "s.db")
    s.put(rec_with([doubt(""), doubt("w1")]))
    assert [d.osm_id for d in s.doubtful()] == ["w1"]
    s.close()


def test_put_replaces_the_highest(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    high = Highest("w7", "building", 300.0, 12.5, 47.25, 8.75)
    s.put(rec_with(highest=high))
    s.put(rec_with(highest=Highest("n8", "mast", 100.0, 0.0, 47.5, 9.5), lon=9))
    assert s.highest(47, 8) == high
    assert s.highest(47, 9).osm_id == "n8"
    assert s.highest(0, 0) is None
    s.put(rec_with())
    assert s.highest(47, 8) is None
    assert s.highest(47, 9).osm_id == "n8"
    s.close()


def test_failed_put_keeps_doubts_and_highest(tmp_path, monkeypatch):
    s = SectorStore(tmp_path / "s.db")
    high = Highest("w7", "building", 300.0, 12.5, 47.25, 8.75)
    s.put(rec_with([doubt("w1")], high))
    real, calls = store_mod._encode, []

    def failing(arr):
        calls.append(1)
        if len(calls) == 17:  # the last grid of the sector
            raise RuntimeError("boom")
        return real(arr)

    monkeypatch.setattr(store_mod, "_encode", failing)
    with pytest.raises(RuntimeError):
        s.put(rec_with([doubt("w2")]))
    assert s.doubtful() == [doubt("w1")]
    assert s.highest(47, 8) == high
    s.close()
