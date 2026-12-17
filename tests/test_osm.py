import dataclasses
import hashlib
import http.server
import threading
from collections import namedtuple
from pathlib import Path

import pytest

from msagen import osm
from msagen.config import Obstacles
from msagen.osm import Obstacle, ObstacleExtract, OsmError

CFG = Obstacles(building_min_height_m=30.0, building_min_levels=10, meters_per_level=3.0)

TINY_OSM = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6" generator="test">
  <node id="1" lat="25.1000000" lon="55.1000000">
    <tag k="man_made" v="mast"/><tag k="height" v="120"/>
  </node>
  <node id="2" lat="25.2000000" lon="55.2000000">
    <tag k="power" v="generator"/><tag k="generator:source" v="wind"/>
  </node>
  <node id="3" lat="25.3000000" lon="55.3000000"><tag k="highway" v="crossing"/></node>
  <node id="10" lat="26.0000000" lon="56.0000000"/>
  <node id="11" lat="26.0000000" lon="56.0010000"/>
  <node id="12" lat="26.0020000" lon="56.0010000"/>
  <node id="13" lat="26.0020000" lon="56.0000000"/>
  <node id="20" lat="27.0000000" lon="57.0000000"/>
  <node id="21" lat="27.0000000" lon="57.0010000"/>
  <node id="22" lat="27.0010000" lon="57.0010000"/>
  <node id="23" lat="27.0010000" lon="57.0000000"/>
  <node id="30" lat="28.0000000" lon="58.0000000"/>
  <way id="100">
    <nd ref="10"/><nd ref="11"/><nd ref="12"/><nd ref="13"/><nd ref="10"/>
    <tag k="building" v="yes"/><tag k="building:levels" v="40"/>
  </way>
  <way id="101">
    <nd ref="20"/><nd ref="21"/><nd ref="22"/><nd ref="23"/><nd ref="20"/>
    <tag k="building" v="yes"/><tag k="building:levels" v="3"/>
  </way>
</osm>
"""


PART_OSM = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6" generator="test">
  <node id="10" lat="25.1000000" lon="55.1000000"/>
  <node id="11" lat="25.1000000" lon="55.1010000"/>
  <node id="12" lat="25.1020000" lon="55.1010000"/>
  <node id="13" lat="25.1020000" lon="55.1000000"/>
  <way id="200">
    <nd ref="10"/><nd ref="11"/><nd ref="12"/><nd ref="13"/><nd ref="10"/>
    <tag k="building:part" v="yes"/><tag k="height" v="140"/>
  </way>
</osm>
"""


def write_osm(tmp_path, text=TINY_OSM, name="tiny.osm"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_filter_tiny_osm(tmp_path):
    src = write_osm(tmp_path)
    out = tmp_path / "obstacles.sqlite"
    assert osm.filter_obstacles([src], out, CFG) == 3
    ex = ObstacleExtract(out)
    try:
        found = {}
        for lat, lon in ((25, 55), (26, 56), (27, 57), (28, 58)):
            for o in ex.in_sector(lat, lon):
                found[o.type] = o
        assert sorted(found) == ["building", "mast", "wind_turbine"]
        assert found["mast"].height_m == 120.0
        assert found["wind_turbine"].height_m is None
        b = found["building"]
        assert b.height_m == 120.0
        assert b.lat == pytest.approx(26.001, abs=1e-6)
        assert b.lon == pytest.approx(56.0005, abs=1e-6)
    finally:
        ex.close()


def test_filter_snapshot_from_file_name(tmp_path):
    src = write_osm(tmp_path, name="planet-261201.osm")
    out = tmp_path / "o.sqlite"
    osm.filter_obstacles([src], out, CFG)
    ex = ObstacleExtract(out)
    assert ex.snapshot == "2026-12-01"
    assert ex.filter_version == osm.FILTER_VERSION
    ex.close()


def test_filter_snapshot_from_header(tmp_path):
    import osmium

    pbf = tmp_path / "x.osm.pbf"
    header = osmium.io.Header()
    header.set("osmosis_replication_timestamp", "2026-12-07T01:02:03Z")
    with osmium.SimpleWriter(str(pbf), 0, header) as w:
        w.add_node(osmium.osm.mutable.Node(id=1, location=(55.1, 25.1), tags={"man_made": "mast"}))
    out = tmp_path / "o.sqlite"
    assert osm.filter_obstacles([pbf], out, CFG) == 1
    ex = ObstacleExtract(out)
    assert ex.snapshot == "2026-12-07T01:02:03Z"
    ex.close()


def test_filter_records_settings_and_source(tmp_path):
    src = write_osm(tmp_path)
    out = tmp_path / "o.sqlite"
    osm.filter_obstacles([src], out, CFG)
    ex = ObstacleExtract(out)
    assert ex.source == {
        "building_min_height_m": "30.0",
        "building_min_levels": "10",
        "meters_per_level": "3.0",
        "planet_file": "tiny.osm",
        "planet_md5": "unknown",
    }
    ex.close()
    other = Obstacles(building_min_height_m=50.0, building_min_levels=15, meters_per_level=3.5)
    osm.filter_obstacles([src], out, other, planet_md5="0" * 32)
    ex = ObstacleExtract(out)
    assert ex.source == {
        "building_min_height_m": "50.0",
        "building_min_levels": "15",
        "meters_per_level": "3.5",
        "planet_file": "tiny.osm",
        "planet_md5": "0" * 32,
    }
    ex.close()


def write_legacy_extract(path, snapshot="2026-12-08", filter_version="2"):
    """An extract as the code of FILTER_VERSION "2" wrote it: snapshot and filter
    version are its only meta."""
    import sqlite3

    db = sqlite3.connect(path)
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute(
        "CREATE TABLE obstacle (type TEXT NOT NULL, height_m REAL, lat REAL NOT NULL,"
        " lon REAL NOT NULL, lat_i INTEGER NOT NULL, lon_i INTEGER NOT NULL)"
    )
    db.executemany("INSERT INTO meta VALUES (?, ?)", [("snapshot", snapshot), ("filter_version", filter_version)])
    db.execute("INSERT INTO obstacle VALUES ('mast', 50.0, 25.5, 55.5, 25, 55)")
    db.execute("CREATE INDEX obstacle_sector ON obstacle (lat_i, lon_i)")
    db.commit()
    db.close()


def test_legacy_extract_reads_with_unknown_source(tmp_path):
    path = tmp_path / "obstacles.sqlite"
    write_legacy_extract(path)
    ex = ObstacleExtract(path)
    assert (ex.snapshot, ex.filter_version) == ("2026-12-08", "2")
    assert ex.source == dict.fromkeys(osm.SOURCE_KEYS, "unknown")
    assert ex.in_sector(25, 55) == [Obstacle("mast", 50.0, 25.5, 55.5)]
    ex.close()


def test_in_sector(tmp_path):
    out = tmp_path / "o.sqlite"
    ObstacleExtract.create(
        out, "snap", "1",
        [Obstacle("mast", 50.0, 25.19, 55.27), Obstacle("tower", None, 25.9, 56.1),
         Obstacle("mast", 10.0, -0.5, -0.5)],
    )
    assert not Path(str(out) + ".part").exists()
    ex = ObstacleExtract(out)
    assert ex.in_sector(25, 55) == [Obstacle("mast", 50.0, 25.19, 55.27)]
    assert ex.in_sector(-1, -1) == [Obstacle("mast", 10.0, -0.5, -0.5)]
    assert ex.in_sector(0, 0) == []
    assert ex.snapshot == "snap"
    ex.close()


def test_resolve_planet():
    body = "0123456789abcdef0123456789abcdef  planet-261201.osm.pbf\n"

    class Resp:
        text = body

        def raise_for_status(self):
            pass

    class Sess:
        def get(self, url, **kw):
            assert url == "https://x.example/pbf/planet-latest.osm.pbf.md5"
            return Resp()

    url, name, md5 = osm.resolve_planet(
        "https://x.example/pbf/planet-latest.osm.pbf.md5", Sess()
    )
    assert url == "https://x.example/pbf/planet-261201.osm.pbf"
    assert name == "planet-261201.osm.pbf"
    assert md5 == "0123456789abcdef0123456789abcdef"


# --- download tests against a local server -------------------------------

PAYLOAD = bytes(range(256)) * 400  # 102400 bytes


class Server:
    def __init__(self, payload, claimed_length=None, ranges=True):
        outer = self
        self.gets = []
        self.range_headers = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", str(claimed_length or len(payload)))
                self.end_headers()

            def do_GET(self):
                outer.gets.append(self.path)
                rng = self.headers.get("Range")
                outer.range_headers.append(rng)
                if rng and ranges:
                    start = int(rng.split("=")[1].split("-")[0])
                    body = payload[start:]
                    self.send_response(206)
                    self.send_header(
                        "Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}"
                    )
                else:
                    body = payload
                    self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/planet-261201.osm.pbf"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    made = []

    def make(*a, **kw):
        s = Server(*a, **kw)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


Usage = namedtuple("Usage", "total used free")
GB = 1024**3


def plenty(_path):
    return Usage(100 * GB, 0, 100 * GB)


def session():
    import requests

    return requests.Session()


def test_download_resume(tmp_path, server):
    srv = server(PAYLOAD)
    dest = tmp_path / "planet.osm.pbf"
    part = Path(str(dest) + ".part")
    part.write_bytes(PAYLOAD[: len(PAYLOAD) // 2])
    md5 = hashlib.md5(PAYLOAD).hexdigest()
    result = osm.download(srv.url, dest, md5, session(), free_space=plenty)
    assert result == dest
    assert dest.read_bytes() == PAYLOAD
    assert not part.exists()
    assert srv.range_headers == [f"bytes={len(PAYLOAD) // 2}-"]


def test_download_restarts_when_server_ignores_range(tmp_path, server):
    srv = server(PAYLOAD, ranges=False)
    dest = tmp_path / "planet.osm.pbf"
    Path(str(dest) + ".part").write_bytes(PAYLOAD[:1000])
    osm.download(srv.url, dest, hashlib.md5(PAYLOAD).hexdigest(), session(), free_space=plenty)
    assert dest.read_bytes() == PAYLOAD


def test_download_complete_part_is_not_refetched(tmp_path, server):
    srv = server(PAYLOAD)
    dest = tmp_path / "planet.osm.pbf"
    Path(str(dest) + ".part").write_bytes(PAYLOAD)
    osm.download(srv.url, dest, hashlib.md5(PAYLOAD).hexdigest(), session(), free_space=plenty)
    assert dest.read_bytes() == PAYLOAD
    assert srv.gets == []


def test_download_bad_md5(tmp_path, server):
    srv = server(PAYLOAD)
    dest = tmp_path / "planet.osm.pbf"
    with pytest.raises(OsmError, match="md5"):
        osm.download(srv.url, dest, "0" * 32, session(), free_space=plenty)
    assert not dest.exists()
    assert not Path(str(dest) + ".part").exists()


def test_download_insufficient_space(tmp_path, server):
    srv = server(PAYLOAD, claimed_length=10 * GB)
    dest = tmp_path / "planet.osm.pbf"

    def tiny(_path):
        return Usage(10 * GB, 9 * GB, 1 * GB)

    with pytest.raises(OsmError, match="need .* GB free"):
        osm.download(srv.url, dest, "0" * 32, session(), free_space=tiny)
    assert srv.gets == []
    assert not dest.exists()


def test_run_osm_with_inputs_keeps_the_input(tmp_path):
    from msagen.config import load_config

    cfg = load_config(override=None)
    src = write_osm(tmp_path)
    out = tmp_path / "custom.sqlite"
    assert osm.run_osm(cfg, inputs=[src], out=out) == out
    assert src.exists()
    ex = ObstacleExtract(out)
    assert [o.type for o in ex.in_sector(25, 55)] == ["mast", "wind_turbine"]
    ex.close()


def test_download_existing_dest_is_verified_and_kept(tmp_path, server):
    srv = server(PAYLOAD)
    dest = tmp_path / "planet.osm.pbf"
    dest.write_bytes(PAYLOAD)
    osm.download(srv.url, dest, hashlib.md5(PAYLOAD).hexdigest(), session(), free_space=plenty)
    assert dest.read_bytes() == PAYLOAD
    assert srv.gets == []


def test_download_existing_corrupt_dest_is_fetched_again(tmp_path, server):
    srv = server(PAYLOAD)
    dest = tmp_path / "planet.osm.pbf"
    dest.write_bytes(PAYLOAD[:-1] + b"X")
    osm.download(srv.url, dest, hashlib.md5(PAYLOAD).hexdigest(), session(), free_space=plenty)
    assert dest.read_bytes() == PAYLOAD
    assert len(srv.gets) == 1


class _FakeSession:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _patch_download_branch(monkeypatch, tmp_path):
    import requests

    from msagen.config import load_config

    cfg = load_config(override=None)
    work = tmp_path / "work"
    cfg = cfg.__class__(**{**cfg.__dict__, "paths": cfg.paths.__class__(
        **{**cfg.paths.__dict__, "work": work})})
    monkeypatch.setattr(requests, "Session", _FakeSession)
    monkeypatch.setattr(
        osm, "resolve_planet", lambda url, s: ("http://x/planet-261201.osm", "planet-261201.osm", "m")
    )

    def fake_download(url, dest, md5, s, **kw):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(TINY_OSM, encoding="utf-8")
        return dest

    monkeypatch.setattr(osm, "download", fake_download)
    return cfg, work


def test_run_osm_deletes_downloaded_planet_after_filtering(tmp_path, monkeypatch):
    cfg, work = _patch_download_branch(monkeypatch, tmp_path)
    out = osm.run_osm(cfg)
    assert out == work / "obstacles.sqlite"
    assert not (work / "planet-261201.osm").exists()
    ex = ObstacleExtract(out)
    assert [o.type for o in ex.in_sector(25, 55)] == ["mast", "wind_turbine"]
    assert (ex.source["planet_file"], ex.source["planet_md5"]) == ("planet-261201.osm", "m")
    assert ex.source["building_min_levels"] == str(cfg.obstacles.building_min_levels)
    ex.close()


def test_run_osm_survives_a_planet_that_cannot_be_deleted(tmp_path, monkeypatch, capsys, locked_unlink):
    cfg, work = _patch_download_branch(monkeypatch, tmp_path)
    locked_unlink("planet-261201.osm")
    out = osm.run_osm(cfg)
    assert out == work / "obstacles.sqlite"
    ex = ObstacleExtract(out)
    assert [o.type for o in ex.in_sector(25, 55)] == ["mast", "wind_turbine"]
    ex.close()
    err = capsys.readouterr().err
    assert f"could not delete {work / 'planet-261201.osm'}: in use; remove it with `msagen clean`" in err


def test_run_osm_keeps_downloaded_planet_when_filtering_fails(tmp_path, monkeypatch):
    cfg, work = _patch_download_branch(monkeypatch, tmp_path)

    def boom(*a, **kw):
        raise RuntimeError("filter died")

    monkeypatch.setattr(osm, "filter_obstacles", boom)
    with pytest.raises(RuntimeError, match="filter died"):
        osm.run_osm(cfg)
    assert (work / "planet-261201.osm").exists()


def test_filter_keeps_tall_building_part(tmp_path):
    src = write_osm(tmp_path, text=PART_OSM)
    out = tmp_path / "parts.sqlite"
    assert osm.filter_obstacles([src], out, CFG) == 1
    ex = ObstacleExtract(out)
    try:
        (o,) = ex.in_sector(25, 55)
        assert (o.type, o.height_m) == ("building", 140.0)
    finally:
        ex.close()


def test_filter_version_bumped_for_judged_heights():
    assert osm.FILTER_VERSION == "4"


def test_extract_round_trips_every_field(tmp_path):
    out = tmp_path / "o.sqlite"
    obstacles = [
        Obstacle("mast", 50.0, 25.1, 55.1, osm_id="n17", named=True),
        Obstacle("building", 6.0, 25.2, 55.2, "w18", False, 600.0, "height does not fit the floors"),
        Obstacle("building", None, 25.3, 55.3, "w19", True, 800.0, "tall building without support"),
        Obstacle("building", 300.0, 25.4, 55.4, "w20", True, support="weak"),
        Obstacle("wind_turbine", 280.0, 25.5, 55.5, "n21", support="strong"),
    ]
    ObstacleExtract.create(out, "snap", "4", obstacles)
    ex = ObstacleExtract(out)
    found = ex.in_sector(25, 55)
    ex.close()
    assert found == obstacles
    assert [o.named for o in found] == [True, False, True, True, False]
    assert all(type(o.named) is bool for o in found)


TALL_OSM = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6" generator="test">
  <node id="10" lat="25.1000000" lon="55.1000000"/>
  <node id="11" lat="25.1000000" lon="55.1002000"/>
  <node id="12" lat="25.1002000" lon="55.1002000"/>
  <node id="20" lat="25.5000000" lon="55.5000000"/>
  <node id="21" lat="25.5000000" lon="55.5002000"/>
  <node id="22" lat="25.5002000" lon="55.5002000"/>
  <node id="30" lat="25.7000000" lon="55.7000000">
    <tag k="building" v="house"/><tag k="height" v="600"/><tag k="building:levels" v="2"/>
    <tag k="name" v="Villa"/>
  </node>
  <node id="31" lat="25.8000000" lon="55.8000000">
    <tag k="power" v="tower"/><tag k="height" v="300"/>
  </node>
  <node id="32" lat="25.8000000" lon="55.8100000">
    <tag k="man_made" v="mast"/><tag k="height" v="300"/><tag k="wikidata" v="Q2"/>
  </node>
  <way id="40">
    <nd ref="10"/><nd ref="11"/><nd ref="12"/><nd ref="10"/>
    <tag k="building" v="yes"/><tag k="building:levels" v="163"/><tag k="wikidata" v="Q1"/>
  </way>
  <way id="41">
    <nd ref="10"/><nd ref="11"/><nd ref="12"/><nd ref="10"/>
    <tag k="building:part" v="yes"/><tag k="height" v="828"/>
  </way>
  <way id="42">
    <nd ref="20"/><nd ref="21"/><nd ref="22"/><nd ref="20"/>
    <tag k="building" v="yes"/><tag k="height" v="800"/><tag k="name" v="Alone"/>
  </way>
  <way id="43">
    <nd ref="20"/><nd ref="21"/><nd ref="22"/><nd ref="20"/>
    <tag k="man_made" v="chimney"/><tag k="height" v="200"/><tag k="wikipedia" v="en:Chimney"/>
  </way>
</osm>
"""


def test_filter_judges_tall_buildings(tmp_path):
    src = write_osm(tmp_path, text=TALL_OSM)
    out = tmp_path / "o.sqlite"
    assert osm.filter_obstacles([src], out, CFG) == 7
    ex = ObstacleExtract(out)
    found = {o.osm_id: o for o in ex.in_sector(25, 55)}
    ex.close()
    assert {
        k: (o.type, o.height_m, o.named, o.claimed_m, o.doubt, o.support) for k, o in found.items()
    } == {
        "w40": ("building", 489.0, True, None, None, "strong"),
        "w41": ("building", 828.0, False, None, None, "strong"),
        # a name does not support that much
        "w42": ("building", None, True, 800.0, "tall building without support", None),
        "n30": ("building", 6.0, True, 600.0, "height does not fit the floors", None),
        "n31": ("power_tower", 300.0, False, None, None, None),
        "n32": ("mast", 300.0, True, None, None, None),
        "w43": ("chimney", 200.0, True, None, None, None),
    }
    assert (found["n30"].lat, found["n30"].lon) == pytest.approx((25.7, 55.7))
    assert (found["w42"].lat, found["w42"].lon) == pytest.approx((25.5 + 0.0002 / 3, 55.5 + 0.0004 / 3))


def test_filter_uses_the_configured_meters_per_level(tmp_path):
    text = TALL_OSM.replace('<tag k="height" v="800"/>', '<tag k="building:levels" v="1000"/>')
    out = tmp_path / "o.sqlite"
    cfg = dataclasses.replace(CFG, meters_per_level=4.0)
    osm.filter_obstacles([write_osm(tmp_path, text=text)], out, cfg)
    ex = ObstacleExtract(out)
    found = {o.osm_id: (o.height_m, o.claimed_m) for o in ex.in_sector(25, 55)}
    ex.close()
    assert found["w40"] == (652.0, None)
    assert found["n30"] == (8.0, 600.0)
    assert found["w42"] == (None, 4000.0)


def test_claim_from_floors_is_recorded(tmp_path):
    text = TALL_OSM.replace('<tag k="height" v="800"/>', '<tag k="building:levels" v="1000"/>')
    out = tmp_path / "o.sqlite"
    osm.filter_obstacles([write_osm(tmp_path, text=text)], out, CFG)
    ex = ObstacleExtract(out)
    (o,) = [o for o in ex.in_sector(25, 55) if o.osm_id == "w42"]
    ex.close()
    assert (o.height_m, o.claimed_m, o.doubt) == (None, 3000.0, "implausible floor count")


def extract_nodes(tmp_path, *tags):
    """The obstacles of one node per tag dictionary, half a degree apart so that no
    building stands near another; by the index of the dictionary."""
    nodes = "".join(
        f'<node id="{i}" lat="{i / 2}" lon="55.5">'
        + "".join(f'<tag k="{k}" v="{v}"/>' for k, v in t.items())
        + "</node>"
        for i, t in enumerate(tags)
    )
    src = write_osm(tmp_path, f"<?xml version='1.0' encoding='UTF-8'?><osm version=\"0.6\">{nodes}</osm>")
    out = tmp_path / "o.sqlite"
    osm.filter_obstacles([src], out, CFG)
    ex = ObstacleExtract(out)
    found = {int(o.osm_id[1:]): o for lat in range(len(tags)) for o in ex.in_sector(lat, 55)}
    ex.close()
    return [found[i] for i in range(len(tags))]


def test_filter_reads_what_supports_a_building(tmp_path):
    found = extract_nodes(
        tmp_path,
        {"building:part": "yes", "height": "634"},
        {"building:part": "roof", "building": "yes", "height": "314"},
        {"building:part": "no", "building": "yes", "height": "314"},
        {"building": "yes", "height": "314"},
        {"building": "yes", "height": "400", "name": "Pharmacy"},
        {"building": "chapel", "height": "800", "name": "Chapel"},
        {"building": "yes", "height": "314", "wikipedia": "en:Tower"},
        {"building": "yes", "height": "654", "building:levels": "42", "wikidata": "Q1"},
        {"building": "yes", "height": "500", "building:levels": "199"},
        {"building": "yes", "height": "140", "name": "Low"},
    )
    unsupported = "tall building without support"
    assert [(o.height_m, o.claimed_m, o.doubt, o.support) for o in found] == [
        (634.0, None, None, "strong"),
        (314.0, None, None, "strong"),
        (None, 314.0, unsupported, None),
        (None, 314.0, unsupported, None),
        (400.0, None, None, "weak"),
        (None, 800.0, unsupported, None),
        (314.0, None, None, "strong"),
        (pytest.approx(199.3392), 654.0, "height does not fit the floors", "strong"),
        (None, 500.0, unsupported, None),
        (140.0, None, None, None),
    ]


def test_filter_judges_turbines_by_their_rotor(tmp_path):
    turbine = {"power": "generator", "generator:source": "wind"}
    found = extract_nodes(
        tmp_path,
        turbine | {"height": "280", "rotor:diameter": "236"},
        turbine | {"height": "285 m", "rotor:diameter": "172 m"},
        turbine | {"height": "308", "rotor:diameter": "87"},
        turbine | {"height": "308", "rotor:diameter": "big"},
        turbine | {"height": "308"},
        turbine | {"height": "140", "rotor:diameter": "53"},
        turbine | {"rotor:diameter": "53"},
        {"man_made": "mast", "height": "308", "rotor:diameter": "87"},
    )
    assert [(o.height_m, o.claimed_m, o.doubt, o.support) for o in found] == [
        (280.0, None, None, "strong"),
        (285.0, None, None, "strong"),
        (None, 308.0, "height does not fit the rotor", None),
        (308.0, None, None, None),
        (308.0, None, None, None),
        (140.0, None, None, None),
        (None, None, None, None),
        (308.0, None, None, None),
    ]


def test_filter_judges_a_turbine_mapped_as_a_way(tmp_path):
    text = TALL_OSM.replace(
        '<tag k="man_made" v="chimney"/>',
        '<tag k="power" v="generator"/><tag k="generator:source" v="wind"/><tag k="rotor:diameter" v="80"/>',
    ).replace('<tag k="height" v="200"/>', '<tag k="height" v="300"/>')
    out = tmp_path / "o.sqlite"
    osm.filter_obstacles([write_osm(tmp_path, text=text)], out, CFG)
    ex = ObstacleExtract(out)
    (o,) = [o for o in ex.in_sector(25, 55) if o.osm_id == "w43"]
    ex.close()
    assert (o.type, o.height_m, o.named, o.claimed_m, o.doubt) == (
        "wind_turbine", None, True, 300.0, "height does not fit the rotor"
    )
