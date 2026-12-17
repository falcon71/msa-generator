import json
import re
import sqlite3
from contextlib import closing

import pytest

from msagen.config import load_config
from msagen.notices import WARNING
from msagen.reference import MORA_COLUMNS, ValidationError, read_reference, to_sectors
from msagen.validate import MIN_SECTORS, Comparison, compare, report, run_validate

TABLE = "ref_grid"


def make_db(path, rows, table=TABLE):
    """rows: (starting_latitude, starting_longitude, [text per moraNN, short rows padded])."""
    cols = ", ".join(f"{c} TEXT" for c in MORA_COLUMNS)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(f"CREATE TABLE {table} (starting_latitude INTEGER, starting_longitude INTEGER, {cols})")
        conn.execute("CREATE TABLE y (a INTEGER)")
        for lat, lon, values in rows:
            padded = list(values) + [None] * (30 - len(values))
            conn.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * 32)})", (lat, lon, *padded))
        conn.commit()


def make_doc(south, north, west, east, fn):
    """msa.json stand-in; fn(lat, lon) gives hundreds of feet."""
    return {
        "south": south, "north": north, "west": west, "east": east,
        "rows": [[fn(south + i, west + j) for j in range(east - west)] for i in range(north - south)],
    }


def full_reference(south, north, west, east, ft):
    return {(lat, lon): ft for lat in range(south, north) for lon in range(west, east)}


def test_excludes_both_floor():
    doc = make_doc(0, 24, 0, 25, lambda lat, lon: 10 if lat < 4 else 30)  # 100 floor sectors
    ref = full_reference(0, 24, 0, 25, 3000)
    for lon in range(25):
        for lat in range(4):
            ref[(lat, lon)] = 1000
    assert len(ref) == 600
    assert compare(doc, ref, 0).n == 500


def test_floor_vs_higher_counts():
    doc = make_doc(0, 24, 0, 25, lambda lat, lon: 10 if (lat, lon) == (0, 0) else 30)
    ref = full_reference(0, 24, 0, 25, 3000)
    ref[(0, 0)] = 1200
    c = compare(doc, ref, 0)
    assert c.n == 600
    assert c.lower == pytest.approx(1 / 600)
    assert c.within == pytest.approx(599 / 600)


def test_match_within_100():
    offsets = [-200, -100, 0, 100, 200]
    doc = make_doc(0, 20, 0, 50, lambda lat, lon: 50 + offsets[(lat * 50 + lon) % 5] // 100)
    c = compare(doc, full_reference(0, 20, 0, 50, 5000), 7)
    assert c.n == 1000
    assert c.within == pytest.approx(0.6)
    assert c.lower == pytest.approx(0.2)
    assert c.higher == pytest.approx(0.2)
    assert c.mae == pytest.approx(120.0)
    assert c.left_out == 7


def test_left_out():
    rows = [
        (0, 0, [3000, None, 4000, 5000]),
        (0, 0, [3000, None, 4100, 5000]),  # identical except sector (0, 2)
        (1, 0, [None, None, 6000, 6000]),
    ]
    values, left_out = to_sectors(rows)
    assert left_out == 4  # (0,1) unknown, (0,2) disagrees, (1,0) and (1,1) unknown
    assert values == {(0, 0): 3000, (0, 3): 5000, (1, 2): 6000, (1, 3): 6000}


def test_longitude_wraps_and_latitude_is_south_edge():
    values, left_out = to_sectors([(-90, 178, [1000, 2000, 3000])])
    assert left_out == 0
    assert values == {(-90, 178): 1000, (-90, 179): 2000, (-90, -180): 3000}


def test_too_few_sectors():
    doc = make_doc(0, 20, 0, 25, lambda lat, lon: 30)
    ref = full_reference(0, 20, 0, 25, 3000)
    ref.pop((0, 0))
    assert len(ref) == MIN_SECTORS - 1
    with pytest.raises(ValidationError) as e:
        compare(doc, ref, 0)
    assert re.findall(r"\d+", str(e.value)) == ["499", "500"]
    ref[(0, 0)] = 3000
    assert compare(doc, ref, 0).n == MIN_SECTORS


@pytest.mark.parametrize("table", ["x; DROP TABLE y", "missing_table"])
def test_bad_table_name(tmp_path, table):
    db = tmp_path / "ref.sqlite"
    make_db(db, [(0, 0, ["30"])])
    before = db.read_bytes()
    with pytest.raises(ValidationError):
        read_reference(db, table)
    assert db.read_bytes() == before
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM y").fetchone() == (0,)


def test_read_only(tmp_path):
    db = tmp_path / "ref.sqlite"
    make_db(db, [(0, 0, ["30", "UNK", "45"])])
    before, mtime = db.read_bytes(), db.stat().st_mtime_ns
    rows = read_reference(db, TABLE)
    assert rows == [(0, 0, [3000, None, 4500] + [None] * 27)]
    assert db.read_bytes() == before and db.stat().st_mtime_ns == mtime


def test_unexpected_cell_is_not_echoed(tmp_path):
    db = tmp_path / "ref.sqlite"
    make_db(db, [(0, 0, ["secret77"])])
    with pytest.raises(ValidationError) as e:
        read_reference(db, TABLE)
    assert "secret77" not in str(e.value)


def _config(tmp_path, output=None, reference=None, table=None):
    lines = ["[paths]"]
    if output is not None:
        lines.append(f'output = "{output.as_posix()}"')
    if reference is not None:
        lines.append(f'reference = "{reference.as_posix()}"')
    if table is not None:
        lines += ["[reference]", f'table = "{table}"']
    path = tmp_path / "config.toml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return load_config(override=path)


def test_missing_output_or_reference(tmp_path):
    db = tmp_path / "ref.sqlite"
    make_db(db, [(0, 0, ["30"])])
    out = tmp_path / "msa.json"
    out.write_text(json.dumps(make_doc(0, 1, 0, 1, lambda a, b: 30)), encoding="utf-8")
    with pytest.raises(ValidationError, match="does not exist"):
        run_validate(_config(tmp_path, output=tmp_path / "none.json", reference=db, table=TABLE))
    with pytest.raises(ValidationError, match="paths.reference"):
        run_validate(_config(tmp_path, output=out, table=TABLE))
    with pytest.raises(ValidationError, match="reference.table"):
        run_validate(_config(tmp_path, output=out, reference=db))


def test_run_validate_end_to_end(tmp_path):
    db = tmp_path / "ref.sqlite"
    make_db(db, [(lat, 0, ["30"] * 25) for lat in range(24)])
    out = tmp_path / "msa.json"
    out.write_text(json.dumps(make_doc(0, 24, 0, 25, lambda lat, lon: 30)), encoding="utf-8")
    text = run_validate(_config(tmp_path, output=out, reference=db, table=TABLE))
    assert text.splitlines()[0] == WARNING
    assert "compared sectors: 600" in text and "within +-100 ft: 100.0%" in text


def test_report_aggregates_only():
    text = report(Comparison(n=600, within=0.5, lower=0.25, higher=0.25, mae=123.4, left_out=3))
    lines = text.splitlines()
    assert lines[0] == WARNING
    assert len(lines) == 7  # warning plus six aggregates; nothing per sector
    assert not re.search(r"-?\d+,\s*-?\d+", text)


def test_other_region_overlap_only():
    doc = make_doc(0, 30, 0, 40, lambda lat, lon: 30)
    ref = full_reference(5, 40, 10, 60, 3000)  # overlaps lat 5..30, lon 10..40
    assert compare(doc, ref, 0).n == 25 * 30
