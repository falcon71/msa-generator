import dataclasses

import numpy as np
import pytest

from msagen import osm, peaks
from msagen.config import load_config
from msagen.osm import OsmError
from msagen.peaks import Peak, peak_grids, run_peaks, scan_peaks
from msagen.probe import Local, ProbeError
from msagen.sectors import NONE, SUB
from msagen.store import Doubtful, SectorRecord, SectorStore
from msagen.types import OBSTACLE_TYPES

PEAKS_OSM = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6" generator="test">
  <node id="1" lat="47.2500000" lon="8.3500000">
    <tag k="natural" v="peak"/><tag k="ele" v="8848.86"/><tag k="name" v="High"/>
  </node>
  <node id="2" lat="47.5500000" lon="8.5500000">
    <tag k="natural" v="volcano"/><tag k="ele" v="2000 m"/>
  </node>
  <node id="3" lat="47.6500000" lon="8.6500000"><tag k="natural" v="peak"/></node>
  <node id="4" lat="47.7500000" lon="8.7500000">
    <tag k="place" v="village"/><tag k="ele" v="500"/>
  </node>
</osm>
"""


def write_osm(path, text=PEAKS_OSM):
    path.write_text(text, encoding="utf-8")
    return path


def record(lat, lon, terrain=0, product="glo30"):
    flat = lambda v: np.full((SUB, SUB), v, dtype=np.int16)  # noqa: E731
    return SectorRecord(
        lat, lon, flat(terrain),
        {t: flat(NONE) for t in OBSTACLE_TYPES}, {t: flat(NONE) for t in OBSTACLE_TYPES},
        {t: (0, 0) for t in OBSTACLE_TYPES}, product, None, None, None,
        "2026-12-01T00:00:00Z", "2", "0.1.0", "2026-12-14T10:00:00Z",
    )


def test_scan_tiny_osm(tmp_path):
    src = write_osm(tmp_path / "tiny.osm")
    got = list(scan_peaks([src]))
    assert got == [Peak(8848.86, 47.25, 8.35, "n1"), Peak(2000.0, 47.55, 8.55, "n2")]


def test_scan_keeps_a_peak_with_an_unusable_ele(tmp_path):
    src = write_osm(tmp_path / "feet.osm", PEAKS_OSM.replace('v="8848.86"', 'v="29032"'))
    got = list(scan_peaks([src]))
    assert got == [Peak(None, 47.25, 8.35, "n1"), Peak(2000.0, 47.55, 8.55, "n2")]


@pytest.fixture
def store(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    yield s
    s.close()


class FakeProbe:
    """Knows the terrain around some points, (lat, lon) -> Local; records every look."""

    def __init__(self, around=None):
        self.around = around or {}
        self.looks = []

    def look(self, points):
        self.looks.append(list(points))
        return [None if p == "none" else self.around[(lat, lon)] for p, lat, lon in points]

    @property
    def points(self):
        return [p for look in self.looks for p in look]


def doubted(osm_id, lat, lon, claimed, reason):
    return Doubtful(osm_id, "peak", "peak", lat, lon, claimed, None, reason)


def test_peaks_near_the_stored_terrain_are_not_checked(store):
    rec = record(47, 8)
    rec.terrain[2, 3] = 1000
    rec.terrain[7, 7] = NONE  # unknown terrain counts as sea level
    store.put(rec)
    store.put(record(10, 20, product="none"))
    probe = FakeProbe()
    grids, doubts = peak_grids(
        [
            Peak(1025, 47.25, 8.35, "n1"),  # row 2, column 3
            Peak(1029.2, 47.21, 8.31, "n2"),  # same cell, higher
            Peak(400, 47.29, 8.39, "n3"),  # same cell, below the terrain
            Peak(30, 47.75, 8.75, "n4"),  # row 7, column 7: 30 m above
            Peak(12.1, 10.5, 20.5, "n5"),  # an islet without a tile
        ],
        store, probe,
    )
    assert probe.points == []
    assert doubts == []
    grid, accepted, rejected = grids[(47, 8)]
    assert (accepted, rejected) == (4, 0)
    assert grid.dtype == np.int16 and grid.shape == (SUB, SUB)
    assert grid[2, 3] == 1030  # rounded up
    assert grid[7, 7] == 30
    assert int((grid != NONE).sum()) == 2
    assert grids[(10, 20)][0][5, 5] == 13  # rounded up, not to the nearest
    assert grids[(10, 20)][1:] == (1, 0)


def test_higher_peaks_are_checked_against_the_terrain_around_them(store):
    rec = record(47, 8, terrain=1000)
    store.put(rec)
    store.put(record(-34, -71, terrain=2000, product="glo90-fallback"))
    store.put(record(10, 20, product="none"))
    probe = FakeProbe({
        (47.25, 8.35): Local(990.0, 0.0),
        (47.55, 8.55): Local(700.0, 0.0),
        (47.95, 8.95): Local(1000.0, 1.0),
        (-33.5, -70.5): Local(1900.0, 0.5),
    })
    grids, doubts = peak_grids(
        [
            Peak(1031, 47.25, 8.35, "n1"),
            Peak(3000, -33.5, -70.5, "n2"),  # 1100 m above filled terrain
            Peak(1100, 47.55, 8.55, "n3"),  # 400 m above measured terrain
            Peak(1010, 47.51, 8.51, "n4"),  # same cell: near enough to the stored terrain
            Peak(1700.5, 47.95, 8.95, "n5"),  # 700.5 m above filled terrain
            Peak(99, 10.5, 20.5, "n6"),  # nothing to compare with
            Peak(None, 47.05, 8.05, "n7"),
            Peak(None, 10.6, 20.6, "n8"),
        ],
        store, probe,
    )
    assert len(probe.looks) == 1
    assert sorted(probe.points) == [
        ("glo30", 47.25, 8.35), ("glo30", 47.55, 8.55), ("glo30", 47.95, 8.95),
        ("glo90-fallback", -33.5, -70.5), ("none", 10.5, 20.5),
    ]
    assert sorted(doubts, key=lambda d: d.osm_id) == [
        doubted("n2", -33.5, -70.5, 3000, "too high above the terrain"),
        doubted("n3", 47.55, 8.55, 1100, "too high above the terrain"),
        doubted("n7", 47.05, 8.05, None, "unusable elevation"),
        doubted("n8", 10.6, 20.6, None, "unusable elevation"),
    ]
    grid, accepted, rejected = grids[(47, 8)]
    assert (accepted, rejected) == (3, 2)
    assert (grid[2, 3], grid[5, 5], grid[9, 9]) == (1031, 1010, 1701)
    assert int((grid != NONE).sum()) == 3
    grid, accepted, rejected = grids[(-34, -71)]
    assert (accepted, rejected) == (0, 1)
    assert (grid == NONE).all()
    grid, accepted, rejected = grids[(10, 20)]
    assert (accepted, rejected) == (1, 1)
    assert grid[5, 5] == 99
    assert int((grid != NONE).sum()) == 1


def test_island_the_terrain_model_lacks_is_accepted(store):
    store.put(record(47, 8))
    grids, doubts = peak_grids(
        [Peak(916, 47.25, 8.35, "n1")], store, FakeProbe({(47.25, 8.35): Local(0.0, 0.0)})
    )
    assert doubts == []
    assert grids[(47, 8)][0][2, 3] == 916
    assert grids[(47, 8)][1:] == (1, 0)


@pytest.mark.parametrize("order", [1, -1])
def test_cell_keeps_its_highest_accepted_peak(store, order):
    store.put(record(47, 8, terrain=1000))
    probe = FakeProbe({
        (47.25, 8.35): Local(1000.0, 0.0),
        (47.26, 8.36): Local(1000.0, 0.0),
        (47.27, 8.37): Local(1000.0, 0.0),
    })
    grids, doubts = peak_grids(
        [
            Peak(3281, 47.25, 8.35, "n1"),
            Peak(1200, 47.26, 8.36, "n2"),
            Peak(1100, 47.27, 8.37, "n3"),
            Peak(1010, 47.28, 8.38, "n4"),
        ][::order],
        store, probe,
    )
    assert grids[(47, 8)][0][2, 3] == 1200
    assert grids[(47, 8)][1:] == (3, 1)
    assert doubts == [doubted("n1", 47.25, 8.35, 3281, "feet entered as meters")]


def test_cells_clamp_at_the_edges(store):
    store.put(record(-17, 179))
    store.put(record(-33, -180))
    everywhere = Local(200.0, 0.0)
    probe = FakeProbe({(-16.95, 180.0): everywhere, (-33.0, -180.0): everywhere, (-32.01, -179.01): everywhere})
    grids, _ = peak_grids(
        [
            Peak(100, -16.95, 180.0, "n1"), Peak(200, -33.0, -180.0, "n2"),
            Peak(250, -32.01, -179.01, "n3"),
        ],
        store, probe,
    )
    assert grids[(-17, 179)][0][0, 9] == 100  # longitude 180 is the eastern edge of 179
    south_west = grids[(-33, -180)][0]
    assert south_west[0, 0] == 200
    assert south_west[9, 9] == 250


def test_sector_without_record_skipped(store):
    store.put(record(47, 8))
    probe = FakeProbe()
    grids, doubts = peak_grids(
        [
            Peak(100, 10.5, 10.5, "n1"), Peak(9000, 10.5, 10.5, "n2"), Peak(None, 10.5, 10.5, "n3"),
            Peak(20, 47.5, 8.5, "n4"),
        ],
        store, probe,
    )
    assert set(grids) == {(47, 8)}
    assert grids[(47, 8)][1:] == (1, 0)
    assert (probe.points, doubts) == ([], [])


def cfg_for(tmp_path):
    base = load_config(override=None)
    return dataclasses.replace(
        base,
        paths=dataclasses.replace(
            base.paths, work=tmp_path / "work", store=tmp_path / "store" / "s.sqlite",
            output=tmp_path / "output" / "msa.json",
        ),
    )


def seeded_store(cfg):
    cfg.paths.store.parent.mkdir(parents=True, exist_ok=True)
    s = SectorStore(cfg.paths.store)
    rec = record(47, 8)
    rec.terrain[2, 3] = 8738
    rec.terrain[5, 5] = 1000
    s.put(rec)
    s.close()


@pytest.fixture
def probe(monkeypatch):
    """The terrain around the peaks of PEAKS_OSM, in place of the network."""
    fake = FakeProbe({(47.25, 8.35): Local(8730.0, 0.0), (47.55, 8.55): Local(1000.0, 0.0)})
    monkeypatch.setattr(peaks, "TerrainProbe", lambda workers: fake)
    return fake


def test_the_probe_is_built_with_the_probe_workers(tmp_path, monkeypatch, probe):
    built = []

    def make(workers):
        built.append(workers)
        return probe

    monkeypatch.setattr(peaks, "TerrainProbe", make)
    cfg = cfg_for(tmp_path)
    seeded_store(cfg)
    run_peaks(cfg, inputs=[write_osm(tmp_path / "peaks-261211.osm")])
    assert built == [peaks.PROBE_WORKERS] == [16]


REVIEW_ROW = (
    "peak,peak,too high above the terrain,2000.0,,47.55,8.55,n2,https://www.openstreetmap.org/node/2"
)


def review_lines(cfg):
    path = cfg.paths.output.parent / "osm-review.csv"
    return path.read_text(encoding="utf-8").splitlines()[1:]


class _FakeSession:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def patch_download(monkeypatch):
    import requests

    calls = []
    monkeypatch.setattr(requests, "Session", _FakeSession)
    monkeypatch.setattr(
        osm, "resolve_planet", lambda url, s: ("http://x/planet-261210.osm", "planet-261210.osm", "m")
    )

    def fake_download(url, dest, md5, s, **kw):
        calls.append(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_osm(dest)
        return dest

    monkeypatch.setattr(osm, "download", fake_download)
    return calls


def test_run_peaks_planet_lifecycle(tmp_path, monkeypatch, probe):
    cfg = cfg_for(tmp_path)
    seeded_store(cfg)
    calls = patch_download(monkeypatch)
    summary = run_peaks(cfg)
    assert calls == [cfg.paths.work / "planet-261210.osm"]
    assert not calls[0].exists()  # the downloaded planet is deleted
    assert summary == "peaks 2026-12-10: 1 accepted, 1 rejected, 1 sectors with peaks"
    s = SectorStore(cfg.paths.store, readonly=True)
    try:
        assert s.peak_totals() == (1, 1, 1)
        assert s.peaks([(47, 8)])[(47, 8)][2, 3] == 8849
        assert s.get_meta("peaks_snapshot") == "2026-12-10"
        assert s.get_meta("peaks_filter_version") == "3"
        assert s.doubtful() == [doubted("n2", 47.55, 8.55, 2000.0, "too high above the terrain")]
    finally:
        s.close()

    assert review_lines(cfg) == [REVIEW_ROW]

    # The elevation was corrected: the rerun drops the doubt.
    src = write_osm(tmp_path / "peaks-261211.osm", PEAKS_OSM.replace("2000 m", "1200 m"))
    calls.clear()
    summary = run_peaks(cfg, inputs=[src])
    assert calls == []
    assert src.exists()  # an input is never deleted
    assert summary == "peaks 2026-12-11: 2 accepted, 0 rejected, 1 sectors with peaks"
    assert review_lines(cfg) == []


def test_run_peaks_survives_a_planet_that_cannot_be_deleted(tmp_path, monkeypatch, capsys, probe, locked_unlink):
    cfg = cfg_for(tmp_path)
    seeded_store(cfg)
    patch_download(monkeypatch)
    locked_unlink("planet-261210.osm")
    summary = run_peaks(cfg)
    assert summary == "peaks 2026-12-10: 1 accepted, 1 rejected, 1 sectors with peaks"
    assert stored(cfg)[1] == (1, 1, 1)
    err = capsys.readouterr().err
    path = cfg.paths.work / "planet-261210.osm"
    assert f"could not delete {path}: in use; remove it with `msagen clean`" in err


def test_progress_is_reported_while_probing(store, monkeypatch, capsys):
    monkeypatch.setattr(peaks, "PROGRESS_EVERY", 2)
    store.put(record(47, 8))
    probe = FakeProbe({(47.25 + i / 10, 8.35): Local(5000.0, 0.0) for i in range(3)})
    peak_grids([Peak(3000, 47.25 + i / 10, 8.35, f"n{i}") for i in range(3)], store, probe)
    assert capsys.readouterr().err.splitlines() == ["checked 2/3 peaks", "checked 3/3 peaks"]


def test_no_progress_without_a_peak_to_check(store, capsys):
    store.put(record(47, 8))
    peak_grids([Peak(10, 47.25, 8.35, "n1")], store, FakeProbe())
    assert capsys.readouterr().err == ""


SPREAD = [  # (lat, lon, ele, terrain around it); listed against the sorted order of the sectors
    (48.5, 7.5, 1000.0, Local(900.0, 0.0)),  # accepted: 100 m above
    (46.5, 9.5, 1000.0, Local(500.0, 0.0)),  # rejected: 500 m above
    (47.95, 8.95, 1000.0, Local(800.0, 0.0)),  # accepted: 200 m above
]


def spread_osm():
    nodes = "".join(
        f'<node id="{i}" lat="{lat}" lon="{lon}">'
        f'<tag k="natural" v="peak"/><tag k="ele" v="{ele}"/></node>'
        for i, (lat, lon, ele, _) in enumerate(SPREAD, 1)
    )
    return f"<?xml version='1.0' encoding='UTF-8'?><osm version=\"0.6\">{nodes}</osm>"


def test_each_peak_is_judged_by_its_own_terrain_across_batches(store, monkeypatch):
    monkeypatch.setattr(peaks, "PROGRESS_EVERY", 2)  # the batches cut the sorted order
    for lat, lon in ((48, 7), (46, 9), (47, 8)):
        store.put(record(lat, lon))
    probe = FakeProbe({(lat, lon): local for lat, lon, _, local in SPREAD})
    found = [Peak(ele, lat, lon, f"n{i}") for i, (lat, lon, ele, _) in enumerate(SPREAD, 1)]
    grids, doubts = peak_grids(found, store, probe)
    assert [len(look) for look in probe.looks] == [2, 1]
    counts = {key: g[1:] for key, g in grids.items()}
    assert counts == {(48, 7): (1, 0), (46, 9): (0, 1), (47, 8): (1, 0)}
    assert [(d.osm_id, d.reason) for d in doubts] == [("n2", "too high above the terrain")]


def test_failed_batch_changes_nothing(tmp_path, monkeypatch, probe):
    monkeypatch.setattr(peaks, "PROGRESS_EVERY", 2)
    cfg = cfg_for(tmp_path)
    seeded_store(cfg)
    s = SectorStore(cfg.paths.store)
    for lat, lon in ((48, 7), (46, 9)):
        s.put(record(lat, lon))
    s.close()
    run_peaks(cfg, inputs=[write_osm(tmp_path / "peaks-261211.osm")])
    before, rows = stored(cfg), review_lines(cfg)

    calls = []

    def second_fails(points):
        calls.append(points)
        if len(calls) == 2:
            raise ProbeError("cannot read the tile")
        return [Local(900.0, 0.0)] * len(points)

    probe.look = second_fails
    with pytest.raises(ProbeError):
        run_peaks(cfg, inputs=[write_osm(tmp_path / "peaks-261212.osm", spread_osm())])
    assert len(calls) == 2
    assert stored(cfg) == before
    assert review_lines(cfg) == rows


def test_same_peak_in_two_inputs(tmp_path, probe):
    cfg = cfg_for(tmp_path)
    seeded_store(cfg)
    run_peaks(cfg, inputs=[write_osm(tmp_path / n) for n in ("a-261211.osm", "b-261211.osm")])
    assert review_lines(cfg) == [REVIEW_ROW]


def stored(cfg):
    s = SectorStore(cfg.paths.store, readonly=True)
    try:
        meta = [s.get_meta(k) for k in ("peaks_snapshot", "peaks_filter_version")]
        return s.peaks([(47, 8)])[(47, 8)].tolist(), s.peak_totals(), meta, s.doubtful()
    finally:
        s.close()


def test_failed_probe_changes_nothing(tmp_path, monkeypatch, probe):
    cfg = cfg_for(tmp_path)
    seeded_store(cfg)
    run_peaks(cfg, inputs=[write_osm(tmp_path / "peaks-261211.osm")])
    before, rows = stored(cfg), review_lines(cfg)
    assert before[2] == ["2026-12-11", "3"]

    def fail(points):
        raise ProbeError("cannot read the tile")

    probe.look = fail
    calls = patch_download(monkeypatch)
    with pytest.raises(ProbeError):
        run_peaks(cfg)
    assert calls[0].exists()  # a rerun needs no new download
    assert stored(cfg) == before
    assert review_lines(cfg) == rows


def test_locked_review_does_not_fail_the_run(tmp_path, monkeypatch, capsys, probe):
    from msagen import review

    def locked(store, path):
        raise PermissionError("in use")

    monkeypatch.setattr(review, "write_review", locked)
    cfg = cfg_for(tmp_path)
    seeded_store(cfg)
    summary = run_peaks(cfg, inputs=[write_osm(tmp_path / "peaks-261211.osm")])
    assert summary.startswith("peaks 2026-12-11: 1 accepted")
    err = capsys.readouterr().err
    assert "osm-review.csv" in err and "in use" in err


def test_run_peaks_keeps_downloaded_planet_when_the_scan_fails(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    seeded_store(cfg)
    calls = patch_download(monkeypatch)

    def boom(*a, **kw):
        raise RuntimeError("scan died")

    monkeypatch.setattr(peaks, "scan_peaks", boom)
    with pytest.raises(RuntimeError, match="scan died"):
        run_peaks(cfg)
    assert calls[0].exists()


def test_run_peaks_without_store_refuses_before_downloading(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    calls = patch_download(monkeypatch)
    with pytest.raises(OsmError, match="no sector store"):
        run_peaks(cfg)
    assert calls == []
    assert not cfg.paths.store.exists()


def write_override(cfg, path):
    path.write_text(
        f'[paths]\nwork="{cfg.paths.work.as_posix()}"\nstore="{cfg.paths.store.as_posix()}"\n'
        f'output="{cfg.paths.output.as_posix()}"\n'
    )
    return path


def test_cli_peaks(tmp_path, capsys, probe):
    from msagen import cli

    cfg = cfg_for(tmp_path)
    override = write_override(cfg, tmp_path / "c.toml")
    src = write_osm(tmp_path / "peaks-261211.osm")
    assert cli.main(["--config", str(override), "peaks", "--input", str(src)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("msagen: no sector store") and err.count("\n") == 1

    seeded_store(cfg)
    assert cli.main(["--config", str(override), "peaks", "--input", str(src)]) == 0
    assert capsys.readouterr().out == (
        "peaks 2026-12-11: 1 accepted, 1 rejected, 1 sectors with peaks\n"
    )
    assert review_lines(cfg) == [REVIEW_ROW]

    def fail(points):
        raise ProbeError("cannot read the tile")

    probe.look = fail
    assert cli.main(["--config", str(override), "peaks", "--input", str(src)]) == 2
    assert capsys.readouterr().err == "msagen: cannot read the tile\n"
