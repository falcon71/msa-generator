"""The terrain around single points, read from small windows of the DEM tiles on the
server (the `peaks` command).

Beside each tile lies a filling mask, which tells measured pixels from those filled
from other sources because the radar saw nothing. A filled summit can be hundreds of
meters too low.
"""

import math
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

import numpy as np
import rasterio
from rasterio.errors import RasterioError
from rasterio.windows import Window

from msagen.dem import base_product, mask_nodata, mask_url, tile_url
from msagen.sectors import sector_of

# Rows of the window on each side of the point: about 500 m.
_HALF_ROWS = {"glo30": 17, "glo90": 6}
_FILLED_FROM = 3  # mask codes: 0 void, 1 and 2 measured, the others name the filling source

_GDAL = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
    "GDAL_HTTP_MAX_RETRY": 4,
    "GDAL_HTTP_RETRY_DELAY": 2,
    "GDAL_HTTP_CONNECTTIMEOUT": 30,  # seconds; without limits a dead connection
    "GDAL_HTTP_TIMEOUT": 60,  # would hang the run instead of failing it
    "VSI_CACHE": True,
}


class ProbeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Local:
    """The terrain within about 500 m of a point."""

    max_m: float  # the highest terrain; 0 where nothing is known
    filled: float  # share of the pixels filled from other sources


def _window(ds, half_rows: int, lat: float, lon: float) -> Window:
    """The pixels around the point, as wide as high on the ground and clipped to the
    tile. Tiles have fewer columns at high latitudes."""
    rows, cols = ds.shape
    half_cols = round(half_rows * cols / rows / max(math.cos(math.radians(lat)), 1e-6))
    row, col = ds.index(lon, lat)
    # The southern and eastern edges of a sector lie half a pixel outside its tile.
    row, col = min(max(row, 0), rows - 1), min(max(col, 0), cols - 1)
    top, left = max(row - half_rows, 0), max(col - half_cols, 0)
    bottom, right = min(row + half_rows + 1, rows), min(col + half_cols + 1, cols)
    return Window(left, top, right - left, bottom - top)


def _highest(heights: np.ndarray) -> float:
    return 0.0 if np.isnan(heights).all() else float(np.nanmax(heights))


class TerrainProbe:
    def __init__(self, workers: int, opener: Callable = rasterio.open):
        self._workers = workers
        self._opener = opener

    def look(self, points: Sequence[tuple[str, float, float]]) -> list[Local | None]:
        """The terrain around each point (stored `dem_product` of its sector, lat, lon),
        None where the sector has no tile. Raises ProbeError if a file cannot be read."""
        by_tile: dict[tuple[str, int, int], list[int]] = {}
        for i, (product, lat, lon) in enumerate(points):
            if product != "none":
                by_tile.setdefault((product, *sector_of(lat, lon)), []).append(i)
        out: list[Local | None] = [None] * len(points)
        pool = ThreadPoolExecutor(max_workers=self._workers)
        try:
            futures = {
                pool.submit(self._look_in_tile, *tile, [points[i][1:] for i in indices]): indices
                for tile, indices in by_tile.items()
            }
            for future in as_completed(futures):
                for i, local in zip(futures[future], future.result()):
                    out[i] = local
        finally:  # after a failure the other tiles are of no use
            pool.shutdown(wait=True, cancel_futures=True)
        return out

    def _look_in_tile(
        self, product: str, lat: int, lon: int, points: list[tuple[float, float]]
    ) -> list[Local]:
        base = base_product(product)
        half_rows = _HALF_ROWS[base]
        heights = self._read(tile_url(base, lat, lon), half_rows, points)
        codes = self._read(mask_url(base, lat, lon), half_rows, points)
        return [
            Local(_highest(mask_nodata(h, nodata)), float((c >= _FILLED_FROM).mean()))
            for (h, nodata), (c, _) in zip(heights, codes)
        ]

    def _read(
        self, url: str, half_rows: int, points: list[tuple[float, float]]
    ) -> list[tuple[np.ndarray, float | None]]:
        """The window around each point and the no-data value of the file."""
        try:
            with rasterio.Env(**_GDAL), self._opener(f"/vsicurl/{url}") as ds:
                return [
                    (ds.read(1, window=_window(ds, half_rows, lat, lon)), ds.nodata)
                    for lat, lon in points
                ]
        except (OSError, RasterioError) as e:
            raise ProbeError(f"cannot read {url}: {e}") from e
