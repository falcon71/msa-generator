import pytest
from test_store import make_rec

from msagen import review
from msagen.review import write_review
from msagen.store import Doubtful, SectorStore

HEADER = "source,type,reason,claimed_m,used_m,lat,lon,osm_id,url"


@pytest.fixture
def store(tmp_path):
    s = SectorStore(tmp_path / "s.db")
    yield s
    s.close()


def put(store, *doubts):
    rec = make_rec(47, 8)
    rec.doubtful = doubts
    store.put(rec)


def test_rows_order_and_urls(store, tmp_path):
    put(
        store,
        Doubtful("w22", "obstacle", "building", 47.5, 8.25, 600.0, 6.0, "reason a"),
        Doubtful("n9", "obstacle", "tower", 47.123456789, 8.5, None, None, "reason, b"),
        Doubtful("n7", "obstacle", "mast", 47.1, 8.1, 2000.0 * 0.3048, None, "reason c"),
        Doubtful("w3", "obstacle", "building", 47.1, 8.1, 90.0, 6.0, "reason d"),
        Doubtful("n4", "peak", "peak", 47.2, 8.2, -5.0, None, "reason e"),
    )
    path = tmp_path / "new" / "osm-review.csv"
    assert write_review(store, path) == 5
    assert path.read_text(encoding="utf-8").splitlines() == [
        HEADER,
        "obstacle,mast,reason c,609.6,,47.1,8.1,n7,https://www.openstreetmap.org/node/7",
        "obstacle,building,reason a,600.0,6.0,47.5,8.25,w22,https://www.openstreetmap.org/way/22",
        "obstacle,building,reason d,90.0,6.0,47.1,8.1,w3,https://www.openstreetmap.org/way/3",
        "peak,peak,reason e,-5.0,,47.2,8.2,n4,https://www.openstreetmap.org/node/4",
        'obstacle,tower,"reason, b",,,47.1234568,8.5,n9,https://www.openstreetmap.org/node/9',
    ]
    assert [p.name for p in path.parent.iterdir()] == ["osm-review.csv"]


def test_rerun_overwrites(store, tmp_path):
    path = tmp_path / "osm-review.csv"
    put(store, Doubtful("w22", "obstacle", "building", 47.5, 8.25, 600.0, 6.0, "r"))
    assert write_review(store, path) == 1
    put(store)
    assert write_review(store, path) == 0
    assert path.read_text(encoding="utf-8").splitlines() == [HEADER]


def test_failed_write_keeps_the_old_file(store, tmp_path, monkeypatch):
    path = tmp_path / "osm-review.csv"
    put(store, Doubtful("w22", "obstacle", "building", 47.5, 8.25, 600.0, 6.0, "r"))
    write_review(store, path)
    before = path.read_bytes()
    put(store)

    def locked(src, dst):  # as on Windows while a spreadsheet has the file open
        raise PermissionError("in use")

    monkeypatch.setattr(review.os, "replace", locked)
    with pytest.raises(PermissionError):
        write_review(store, path)
    assert path.read_bytes() == before
    assert not path.with_name(path.name + ".part").exists()
