import math
import threading

import numpy as np
import pytest
import rasterio
from rasterio.errors import RasterioIOError
from rasterio.transform import from_origin

from msagen.probe import Local, ProbeError, TerrainProbe

S3 = "https://copernicus-dem-{}m.s3.amazonaws.com"


def urls(lat, lon, product="glo30"):
    """The DEM tile and its filling mask, spelled out independently of the code."""
    meters, code = ("30", "10") if product == "glo30" else ("90", "30")
    ns, ew = "N" if lat >= 0 else "S", "E" if lon >= 0 else "W"
    stem = f"Copernicus_DSM_COG_{code}_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00"
    folder = f"/vsicurl/{S3.format(meters)}/{stem}_DEM"
    return f"{folder}/{stem}_DEM.tif", f"{folder}/AUXFILES/{stem}_FLM.tif"


class Bucket:
    """An opener that serves synthetic tiles; records what it was asked for."""

    def __init__(self, root):
        self.root = root
        self.files = {}
        self.opened = []
        self.lock = threading.Lock()

    def __call__(self, url):
        with self.lock:
            self.opened.append(url)
        if url not in self.files:
            raise RasterioIOError("HTTP response code: 404")
        return rasterio.open(self.files[url])

    def add(self, lat, lon, heights, mask, rows=3600, cols=3600, product="glo30", nodata=None):
        """`heights` and `mask`: (row, column) -> value or (slice, slice) -> value;
        0 m and code 1 (measured) elsewhere."""
        for url, dtype, background, spots in zip(
            urls(lat, lon, product), ("float32", "uint8"), (0, 1), (heights, mask)
        ):
            data = np.full((rows, cols), background, dtype=dtype)
            for where, value in spots.items():
                data[where] = value
            path = self.root / f"{len(self.files)}.tif"
            # As Copernicus tiles: pixel centers on the north and west edges.
            transform = from_origin(lon - 0.5 / cols, lat + 1 + 0.5 / rows, 1 / cols, 1 / rows)
            with rasterio.open(
                path, "w", driver="GTiff", height=rows, width=cols, count=1, dtype=dtype,
                crs="EPSG:4326", transform=transform, nodata=nodata if dtype == "float32" else None,
                tiled=True, compress="deflate", zlevel=1,
            ) as dst:
                dst.write(data, 1)
            self.files[url] = path


@pytest.fixture
def bucket(tmp_path):
    return Bucket(tmp_path)


def at(lat, lon, row, col, rows=3600, cols=3600):
    """The center of a pixel."""
    return lat + 1 - row / rows, lon + col / cols


def test_window_of_a_30_m_tile(bucket):
    cos = math.cos(math.radians(47.5))
    half_cols = round(17 / cos)  # 25
    assert half_cols == 25
    bucket.add(47, 8, {
        (1800 - 17, 1800 - 25): 100.0, (1800 + 17, 1800 + 25): 200.0,  # the far corners
        (1000 - 18, 1000): 900.0, (1000 + 18, 1000): 900.0,  # one pixel outside the next
        (1000, 1000 - 26): 900.0, (1000, 1000 + 26): 900.0, (1000, 1000): 50.0,
    }, {
        (slice(1783, 1818), slice(1775, 1780)): 3,  # 5 of 51 columns
        (slice(1783, 1818), slice(1780, 1790)): 2,  # measured
        (slice(1783, 1818), slice(1790, 1792)): 0,  # void: not filled
        (slice(1783, 1818), slice(1792, 1794)): 7,
        (slice(1700, 1783), slice(1700, 1900)): 5,  # outside
    })
    probe = TerrainProbe(2, bucket)
    north, south = probe.look([
        ("glo30", *at(47, 8, 1800, 1800)), ("glo30", *at(47, 8, 1000, 1000)),
    ])
    assert north == Local(200.0, pytest.approx(7 / 51))
    assert south == Local(50.0, 0.0)
    assert sorted(bucket.opened) == sorted(urls(47, 8))  # each file once for both points


def test_window_is_clipped_at_the_corners(bucket):
    # Values across the tile would show up if the window wrapped around.
    bucket.add(-1, -1, {
        (3599, 0): 10.0, (3599, 3599): 20.0, (0, 0): 30.0, (0, 3599): 40.0,
    }, {(slice(3590, 3600), slice(0, 10)): 4})
    probe = TerrainProbe(1, bucket)
    got = probe.look([
        ("glo30", -1.0, -1.0), ("glo30", -1.0, -1e-9), ("glo30", -1e-9, -1.0), ("glo30", -1e-9, -1e-9),
    ])
    assert [g.max_m for g in got] == [10.0, 20.0, 30.0, 40.0]
    # 18 rows and 18 columns are left in the corner
    assert got[0].filled == pytest.approx(100 / 18**2)
    assert [g.filled for g in got[1:]] == [0.0, 0.0, 0.0]


def test_outer_edges_of_the_world(bucket):
    # Longitude 180 is looked up in the last column of the tile to its west.
    bucket.add(-17, 179, {(1800, 3599 - 18): 70.0, (1800, 3599 - 19): 999.0}, {})
    assert TerrainProbe(1, bucket).look([("glo30", *at(-17, 179, 1800, 3600))]) == [Local(70.0, 0.0)]


def test_tile_with_fewer_columns(bucket):
    # 1800 columns at 65.5 N: a pixel is 25.6 m wide and 30.9 m high.
    half_cols = round(17 * 0.5 / math.cos(math.radians(65.5)))
    assert half_cols == 20
    bucket.add(65, 20, {
        (1800, 900 - 20): 300.0, (1800, 900 + 21): 999.0, (1800, 900 - 21): 999.0,
    }, {(slice(1783, 1818), slice(880, 921)): 3}, cols=1800)
    probe = TerrainProbe(1, bucket)
    (got,) = probe.look([("glo30", *at(65, 20, 1800, 900, cols=1800))])
    assert got == Local(300.0, 1.0)
    # at the eastern edge
    (got,) = probe.look([("glo30", *at(65, 20, 1800, 1799, cols=1800))])
    assert got == Local(0.0, 0.0)


@pytest.mark.parametrize("product", ["glo90", "glo90-fallback"])
def test_90_m_product(bucket, product):
    bucket.add(0, 44, {
        (600 - 6, 600 + 6): 300.0, (600 + 7, 600): 999.0, (600, 600 - 7): 999.0,
    }, {(600, slice(594, 607)): 3}, rows=1200, cols=1200, product=product)
    (got,) = TerrainProbe(1, bucket).look([(product, *at(0, 44, 600, 600, 1200, 1200))])
    assert got == Local(300.0, pytest.approx(1 / 13))
    assert sorted(bucket.opened) == sorted(urls(0, 44, product))


def test_no_data_is_not_terrain(bucket):
    bucket.add(47, 8, {
        (1800, 1800): -5.0, (1800, 1801): np.nan, (1800, 1802): 32767.0,
        (slice(1700, 1800), slice(1700, 1900)): -9999.0, (slice(1801, 1900), slice(1700, 1900)): -9999.0,
        (1800, slice(1700, 1800)): -9999.0, (1800, slice(1803, 1900)): -9999.0,
        (slice(500, 600), slice(500, 600)): np.nan,
    }, {}, nodata=32767.0)
    got = TerrainProbe(1, bucket).look(
        [("glo30", *at(47, 8, 1800, 1800)), ("glo30", *at(47, 8, 550, 550))]
    )
    assert [g.max_m for g in got] == [-5.0, 0.0]  # nothing known counts as sea level


def test_order_is_kept_across_tiles(bucket):
    for lon in range(3):
        bucket.add(0, lon, {(60, 60): 100.0 + lon, (180, 180): 200.0 + lon}, {}, rows=240, cols=240)
    points = [
        ("glo30", *at(0, lon, p, p, 240, 240)) for p in (60, 180) for lon in (2, 0, 1)
    ]
    points.insert(2, ("none", 10.5, 10.5))
    got = TerrainProbe(3, bucket).look(points)
    assert [g and g.max_m for g in got] == [102.0, 100.0, None, 101.0, 202.0, 200.0, 201.0]
    assert len(bucket.opened) == 6


def test_sector_without_a_tile_opens_nothing(bucket):
    probe = TerrainProbe(2, bucket)
    assert probe.look([("none", 10.5, 10.5)]) == [None]
    assert probe.look([]) == []
    assert bucket.opened == []


def test_unreadable_tile_fails(bucket):
    with pytest.raises(ProbeError, match=r"N47_00_E008_00_DEM\.tif.*404"):
        TerrainProbe(2, bucket).look([("glo30", 47.5, 8.5)])


def test_unreadable_mask_fails(bucket):
    bucket.add(47, 8, {}, {}, rows=100, cols=100)
    del bucket.files[urls(47, 8)[1]]
    with pytest.raises(ProbeError, match="FLM"):
        TerrainProbe(2, bucket).look([("glo30", 47.5, 8.5)])


def test_failed_read_fails(bucket):
    bucket.add(47, 8, {}, {}, rows=100, cols=100)

    def opener(url):
        ds = bucket(url)

        class Broken:
            nodata, transform, shape, index = ds.nodata, ds.transform, ds.shape, ds.index
            height, width = ds.height, ds.width

            def __enter__(self):
                return self

            def __exit__(self, *a):
                ds.close()

            def read(self, *a, **kw):
                raise RasterioIOError("Read failed")

        return Broken()

    with pytest.raises(ProbeError, match="Read failed"):
        TerrainProbe(2, opener).look([("glo30", 47.5, 8.5)])


def test_a_failure_stops_the_remaining_tiles(bucket):
    with pytest.raises(ProbeError):
        TerrainProbe(1, bucket).look([("glo30", 0.5, lon + 0.5) for lon in range(100)])
    assert len(bucket.opened) < 50


def test_tiles_are_read_in_parallel(bucket):
    both = threading.Barrier(2, timeout=10)

    def opener(url):
        both.wait()  # passes only while another tile is being opened
        return bucket(url)

    for lon in (0, 1):
        bucket.add(0, lon, {}, {}, rows=100, cols=100)
    points = [("glo30", 0.5, 0.5), ("glo30", 0.5, 1.5)]
    assert TerrainProbe(2, opener).look(points) == [Local(0.0, 0.0)] * 2


def test_gdal_settings_apply_to_the_reads(bucket):
    bucket.add(47, 8, {}, {}, rows=100, cols=100)
    seen = []

    def opener(url):
        seen.append(rasterio.env.getenv())
        return bucket(url)

    TerrainProbe(1, opener).look([("glo30", 47.5, 8.5)])
    assert len(seen) == 2
    for env in seen:
        assert env["GDAL_DISABLE_READDIR_ON_OPEN"] == "EMPTY_DIR"
        assert env["CPL_VSIL_CURL_ALLOWED_EXTENSIONS"] == ".tif"
        assert env["GDAL_HTTP_MAX_RETRY"] == 4
        assert env["GDAL_HTTP_RETRY_DELAY"] == 2
        assert env["GDAL_HTTP_CONNECTTIMEOUT"] == 30
        assert env["GDAL_HTTP_TIMEOUT"] == 60
        assert env["VSI_CACHE"] is True
