import numpy as np
import pytest
import rasterio
import requests
from rasterio.transform import from_bounds

from msagen import dem
from msagen.dem import (
    Tile,
    TileRef,
    TileSource,
    clean_partials,
    ground_min,
    read_tile,
    subgrid_max,
    tile_name,
)


def write_tif(path, data, lat, lon, nodata=None, pad=0.0, shift=(0.0, 0.0)):
    rows, cols = data.shape
    dx, dy = shift
    transform = from_bounds(
        lon - pad + dx, lat - pad + dy, lon + 1 + pad + dx, lat + 1 + pad + dy, cols, rows
    )
    with rasterio.open(
        path, "w", driver="GTiff", height=rows, width=cols, count=1,
        dtype="float32", crs="EPSG:4326", transform=transform, nodata=nodata,
    ) as dst:
        dst.write(data.astype("float32"), 1)


def test_tile_name():
    assert tile_name("glo30", 47, 11) == "Copernicus_DSM_COG_10_N47_00_E011_00_DEM"
    assert tile_name("glo90", 47, -11) == "Copernicus_DSM_COG_30_N47_00_W011_00_DEM"
    assert tile_name("glo30", -33, -70) == "Copernicus_DSM_COG_10_S33_00_W070_00_DEM"
    assert tile_name("glo90", -1, 179) == "Copernicus_DSM_COG_30_S01_00_E179_00_DEM"
    assert tile_name("glo30", 0, 0) == "Copernicus_DSM_COG_10_N00_00_E000_00_DEM"


def test_resolve_fallback():
    lists = {"glo30": set(), "glo90": {tile_name("glo90", 40, 44)}}
    src = TileSource("glo30", tile_lists=lists)
    ref = src.resolve(40, 44)
    assert ref.product == "glo90-fallback"
    assert ref.name == tile_name("glo90", 40, 44)
    assert ref.url == (
        "https://copernicus-dem-90m.s3.amazonaws.com/"
        f"{ref.name}/{ref.name}.tif"
    )
    assert src.resolve(10, 10) is None


def test_resolve_primary_and_glo90_only():
    lists = {"glo30": {tile_name("glo30", 47, 11)}, "glo90": {tile_name("glo90", 47, 11)}}
    ref = TileSource("glo30", tile_lists=lists).resolve(47, 11)
    assert ref.product == "glo30"
    assert ref.url.startswith("https://copernicus-dem-30m.s3.amazonaws.com/")
    ref90 = TileSource("glo90", tile_lists=lists).resolve(47, 11)
    assert ref90.product == "glo90"
    assert TileSource("glo90", tile_lists={"glo30": set(), "glo90": set()}).resolve(47, 11) is None


class FakeResponse:
    def __init__(self, body=b"", headers=None, fail_after=None, status=200):
        self.body = body
        self.headers = headers or {}
        self.fail_after = fail_after
        self.status_code = status
        self.text = body.decode() if isinstance(body, bytes) else body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def iter_content(self, chunk_size=1):
        half = len(self.body) // 2
        yield self.body[:half]
        if self.fail_after:
            raise ConnectionError("dropped")
        yield self.body[half:]

    def close(self):
        pass


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(("GET", url))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def head(self, url, **kw):
        self.calls.append(("HEAD", url))
        return self.responses.pop(0)


REF = TileRef("glo30", "n", "https://example.invalid/n/n.tif")


def test_tile_list_loaded_once_with_crlf():
    name30 = tile_name("glo30", 47, 11)
    name90 = tile_name("glo90", 47, 11)
    sess = FakeSession([
        FakeResponse(f"{name30}\r\nother\r\n\r\n".encode()),
        FakeResponse(f"{name90}\n".encode()),
    ])
    src = TileSource("glo30", session=sess)
    assert src.resolve(47, 11).product == "glo30"
    assert src.resolve(1, 1) is None
    assert src.resolve(47, 11).product == "glo30"
    urls = [c[1] for c in sess.calls]
    assert sorted(urls) == [
        "https://copernicus-dem-30m.s3.amazonaws.com/tileList.txt",
        "https://copernicus-dem-90m.s3.amazonaws.com/tileList.txt",
    ]


def test_download_and_head(tmp_path):
    sess = FakeSession([
        FakeResponse(b"abcdef", {"ETag": '"e1"', "Last-Modified": "Mon"}),
        FakeResponse(headers={"ETag": '"e1"', "Last-Modified": "Mon"}),
    ])
    src = TileSource("glo30", session=sess, tile_lists={"glo30": set(), "glo90": set()})
    got = src.download(REF, tmp_path)
    assert got.path == tmp_path / "n.tif"
    assert got.path.read_bytes() == b"abcdef"
    assert (got.etag, got.last_modified) == ('"e1"', "Mon")
    assert list(tmp_path.iterdir()) == [got.path]
    assert src.head(REF) == ('"e1"', "Mon")


def test_download_failure_leaves_no_part(tmp_path, monkeypatch):
    monkeypatch.setattr(dem.time, "sleep", lambda s: None)
    sess = FakeSession([FakeResponse(b"abcdef", fail_after=True) for _ in range(2)])
    src = TileSource("glo30", session=sess, tile_lists={"glo30": set(), "glo90": set()}, retries=1)
    with pytest.raises(ConnectionError):
        src.download(REF, tmp_path)
    assert len(sess.calls) == 2
    assert list(tmp_path.iterdir()) == []


def test_download_retry_succeeds(tmp_path, monkeypatch):
    monkeypatch.setattr(dem.time, "sleep", lambda s: None)
    sess = FakeSession([FakeResponse(b"abcdef", fail_after=True), FakeResponse(b"abcdef")])
    src = TileSource("glo30", session=sess, tile_lists={"glo30": set(), "glo90": set()}, retries=3)
    got = src.download(REF, tmp_path)
    assert got.path.read_bytes() == b"abcdef"
    assert [p.name for p in tmp_path.iterdir()] == ["n.tif"]


def test_clean_partials(tmp_path):
    (tmp_path / "a.tif.part").write_bytes(b"x")
    (tmp_path / "b.tif.part").write_bytes(b"x")
    (tmp_path / "c.tif").write_bytes(b"x")
    assert clean_partials(tmp_path) == 2
    assert [p.name for p in tmp_path.iterdir()] == ["c.tif"]
    assert clean_partials(tmp_path) == 0
    assert clean_partials(tmp_path / "missing") == 0


def test_subgrid_max_orientation():
    a = np.zeros((100, 100), dtype="float32")
    a[0, 0] = 500
    out = subgrid_max(a)
    assert out.shape == (10, 10)
    assert out.dtype == np.int16
    assert out[9, 0] == 500
    out[9, 0] = 0
    assert not out.any()


def test_subgrid_east_is_last_column():
    a = np.zeros((100, 100), dtype="float32")
    a[99, 99] = 7
    out = subgrid_max(a)
    assert out[0, 9] == 7
    assert out.sum() == 7


def test_subgrid_reduced_width():
    a = np.full((3600, 1800), 3.0, dtype="float32")
    out = subgrid_max(a)
    assert out.shape == (10, 10)
    assert (out == 3).all()


def test_subgrid_ceil():
    a = np.full((100, 100), 10.2, dtype="float32")
    assert (subgrid_max(a) == 11).all()


def test_negative_and_nodata():
    a = np.full((100, 100), -410.2, dtype="float32")
    a[3, 3] = -32767
    a[55, 12] = np.nan
    a[99, 99] = np.nan
    out = subgrid_max(a)
    assert (out == -410).all()


def test_all_nan_subcell_is_zero():
    a = np.full((100, 100), 50.0, dtype="float32")
    a[0:10, 0:10] = np.nan
    out = subgrid_max(a)
    assert out[9, 0] == 0
    assert out[0, 0] == 50


def test_read_tile_nodata(tmp_path):
    a = np.full((100, 100), 20.0, dtype="float32")
    a[1, 1] = -9999   # dataset nodata
    a[2, 2] = np.nan
    a[3, 3] = -32767  # below -1000
    a[4, 4] = -420    # Dead Sea, kept
    p = tmp_path / "t.tif"
    write_tif(p, a, 31, 35, nodata=-9999)
    t = read_tile(p, 31, 35)
    assert (t.lat, t.lon) == (31, 35)
    assert t.heights.dtype == np.float32
    assert np.isnan(t.heights[[1, 2, 3], [1, 2, 3]]).all()
    assert t.heights[4, 4] == -420
    assert t.heights[0, 0] == 20


def test_read_tile_half_pixel_alignment(tmp_path):
    # first pixel center on the whole degree: bounds stick out half a pixel
    a = np.zeros((100, 100), dtype="float32")
    p = tmp_path / "t.tif"
    write_tif(p, a, 31, 35, pad=0.005)
    read_tile(p, 31, 35)


@pytest.mark.parametrize("dx,dy", [(-0.005, -0.005), (0.005, 0.005), (-0.005, 0.005), (0.005, -0.005)])
def test_read_tile_half_pixel_shift(tmp_path, dx, dy):
    # first pixel center on the whole degree: the grid is shifted by half a pixel
    a = np.zeros((100, 100), dtype="float32")
    p = tmp_path / "t.tif"
    write_tif(p, a, 31, 35, shift=(dx, dy))
    read_tile(p, 31, 35)


@pytest.mark.parametrize("dx,dy", [(-0.006, 0.0), (0.006, 0.0), (0.0, -0.006), (0.0, 0.006)])
def test_read_tile_more_than_half_pixel_shift(tmp_path, dx, dy):
    a = np.zeros((100, 100), dtype="float32")
    p = tmp_path / "t.tif"
    write_tif(p, a, 31, 35, shift=(dx, dy))
    with pytest.raises(ValueError):
        read_tile(p, 31, 35)


def test_read_tile_wrong_bounds(tmp_path):
    a = np.zeros((100, 100), dtype="float32")
    p = tmp_path / "t.tif"
    write_tif(p, a, 31, 35)
    with pytest.raises(ValueError):
        read_tile(p, 32, 35)
    with pytest.raises(ValueError):
        read_tile(p, 31, 36)


def test_ground_min():
    h = np.full((3600, 3600), 5.0, dtype="float32")
    h[1800, 1800] = 400.0  # the tower pixel
    tile = Tile(h, 47, 11)
    lat = 47 + 1 - 1800.5 / 3600
    lon = 11 + 1800.5 / 3600
    assert ground_min(tile, lat, lon) == 5.0


def test_ground_min_rows_run_north_to_south():
    h = np.tile(np.arange(3600, dtype="float32")[:, None], (1, 3600))  # height = row index
    tile = Tile(h, 0, 0)
    lat = 1 - 900.5 / 3600  # a quarter of the way down from the north edge
    lon = 1800.5 / 3600
    assert ground_min(tile, lat, lon) == 897.0  # the rows around 900, not around 2700


def test_ground_min_window_is_local():
    h = np.full((3600, 3600), 5.0, dtype="float32")
    h[1795:1806, 1795:1806] = 400.0  # wider than 100 m
    h[1000, 1000] = -3.0             # far away
    tile = Tile(h, 0, 0)
    lat = 1 - 1800.5 / 3600
    lon = 1800.5 / 3600
    assert ground_min(tile, lat, lon) == 400.0


def test_ground_min_all_nan_and_edge():
    h = np.full((100, 100), np.nan, dtype="float32")
    assert ground_min(Tile(h, 10, 10), 10.5, 10.5) == 0.0
    h = np.full((100, 100), 8.0, dtype="float32")
    assert ground_min(Tile(h, 10, 10), 10.0, 10.0) == 8.0
    assert ground_min(Tile(h, 10, 10), 11.0, 11.0) == 8.0


def test_resolve_stored_uses_stored_product_bucket():
    from msagen.dem import TileSource, tile_name

    n30, n90 = tile_name("glo30", 10, 20), tile_name("glo90", 10, 20)
    src = TileSource("glo30", tile_lists={"glo30": set(), "glo90": {n90}})
    assert src.resolve_stored("glo30", 10, 20) is None
    ref = src.resolve_stored("glo90-fallback", 10, 20)
    assert ref.product == "glo90-fallback" and ref.name == n90
    src30 = TileSource("glo90", tile_lists={"glo30": {n30}, "glo90": set()})
    assert src30.resolve_stored("glo30", 10, 20).name == n30


@pytest.fixture
def sleeps(monkeypatch):
    waited = []
    monkeypatch.setattr(dem.time, "sleep", waited.append)
    return waited


NO_LISTS = {"glo30": set(), "glo90": set()}


@pytest.mark.parametrize("status", [400, 403, 404, 410])
def test_download_does_not_retry_client_errors(tmp_path, sleeps, status):
    sess = FakeSession([FakeResponse(status=status), FakeResponse(b"abcdef")])
    src = TileSource("glo30", session=sess, tile_lists=NO_LISTS, retries=5)
    with pytest.raises(requests.HTTPError, match=str(status)):
        src.download(REF, tmp_path)
    assert len(sess.calls) == 1 and sleeps == []
    assert list(tmp_path.iterdir()) == []


def test_download_retries_429_5xx_and_connection_errors(tmp_path, sleeps):
    sess = FakeSession([
        FakeResponse(status=429),
        FakeResponse(status=503),
        requests.ConnectionError("no route"),
        requests.Timeout("slow"),
        FakeResponse(status=500),
        FakeResponse(b"abcdef", fail_after=True),
        FakeResponse(b"abcdef"),
    ])
    src = TileSource("glo30", session=sess, tile_lists=NO_LISTS, retries=6)
    assert src.download(REF, tmp_path).path.read_bytes() == b"abcdef"
    assert len(sess.calls) == 7
    assert sleeps == [1, 2, 4, 8, 16, 32]  # doubling waits between attempts


def test_default_retries_ride_out_about_five_minutes(tmp_path, sleeps):
    from msagen.config import load_config

    retries = load_config(override=None).download.retries
    sess = FakeSession([FakeResponse(status=503) for _ in range(retries + 1)])
    src = TileSource("glo30", session=sess, tile_lists=NO_LISTS, retries=retries)
    with pytest.raises(requests.HTTPError):
        src.download(REF, tmp_path)
    assert len(sess.calls) == retries + 1 and len(sleeps) == retries
    assert all(b == 2 * a for a, b in zip(sleeps, sleeps[1:]))
    assert 4 * 60 <= sum(sleeps) <= 5 * 60


def test_tile_list_is_retried(sleeps):
    name30 = tile_name("glo30", 47, 11)
    sess = FakeSession([
        FakeResponse(status=503),
        requests.ConnectionError("reset"),
        FakeResponse(f"{name30}\n".encode()),
    ])
    src = TileSource("glo30", session=sess, retries=3)
    assert src.resolve(47, 11).product == "glo30"
    assert len(sess.calls) == 3 and sleeps == [1, 2]
    assert {url for _, url in sess.calls} == {"https://copernicus-dem-30m.s3.amazonaws.com/tileList.txt"}


def test_tile_list_client_error_is_not_retried(sleeps):
    sess = FakeSession([FakeResponse(status=403), FakeResponse(b"")])
    src = TileSource("glo30", session=sess, retries=3)
    with pytest.raises(requests.HTTPError, match="403"):
        src.resolve(47, 11)
    assert len(sess.calls) == 1 and sleeps == []


def test_ground_min_scales_east_west_radius_by_latitude():
    # A reduced-width tile at 70 N: 3600 rows, 1200 columns. At 70.5 N a degree of
    # longitude is about 37.2 km, so a column is about 31 m wide and 100 m reach
    # 3.2 columns either side; without the 1/cos(lat) widening it would be 1.1.
    rows, cols = 3600, 1200
    lat = 70 + 1 - 1800.5 / rows  # centre of row 1800
    lon = 20 + 600.5 / cols  # centre of column 600
    for col, inside in ((603, True), (604, False), (597, True), (596, False)):
        h = np.full((rows, cols), 50.0, dtype="float32")
        h[1800, col] = 7.0  # about 93 m (3 columns) or 124 m (4 columns) away
        got = ground_min(Tile(h, 70, 20), lat, lon)
        assert got == (7.0 if inside else 50.0), col
