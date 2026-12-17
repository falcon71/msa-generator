"""Copernicus DEM tile access: resolve, download, read, and reduce to sub-grid maxima."""

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import rasterio
import requests

from msagen.sectors import SUB

_BUCKETS = {
    "glo30": ("copernicus-dem-30m", "10"),
    "glo90": ("copernicus-dem-90m", "30"),
}
_METERS_PER_DEGREE = 111_320.0
_NODATA_BELOW = -1000.0
_TIMEOUT = 60
# Waits between attempts double from 1 s; with the default retries (config.default.toml)
# a download rides out an outage of about four minutes before it fails.
_BACKOFF_FIRST = 1
_BACKOFF_CAP = 128


def _retryable(exc: Exception) -> bool:
    """Server errors, 429 and connection trouble may pass; other client errors will not."""
    if isinstance(exc, requests.HTTPError):
        status = getattr(exc.response, "status_code", None)
        return status is None or status == 429 or status >= 500
    return isinstance(exc, (requests.RequestException, OSError))


def tile_name(base: str, lat: int, lon: int) -> str:
    _, code = _BUCKETS[base]
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"Copernicus_DSM_COG_{code}_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM"


def _base_url(base: str) -> str:
    return f"https://{_BUCKETS[base][0]}.s3.amazonaws.com"


def base_product(product: str) -> str:
    """The product whose bucket holds the tiles of a stored `dem_product`."""
    return "glo30" if product == "glo30" else "glo90"


def tile_url(base: str, lat: int, lon: int) -> str:
    name = tile_name(base, lat, lon)
    return f"{_base_url(base)}/{name}/{name}.tif"


def mask_url(base: str, lat: int, lon: int) -> str:
    """The filling mask of a tile: which pixels were measured and which filled."""
    name = tile_name(base, lat, lon)
    return f"{_base_url(base)}/{name}/AUXFILES/{name.removesuffix('_DEM')}_FLM.tif"


@dataclass(frozen=True)
class TileRef:
    product: str
    name: str
    url: str


@dataclass(frozen=True)
class DownloadedTile:
    path: Path
    etag: str | None
    last_modified: str | None


@dataclass
class Tile:
    heights: np.ndarray  # float32, north-up, NaN = no data
    lat: int
    lon: int


class TileSource:
    def __init__(
        self,
        product: str,
        session: requests.Session | None = None,
        tile_lists: dict[str, set[str]] | None = None,
        retries: int = 3,
    ):
        if product not in _BUCKETS:
            raise ValueError(f"unknown DEM product: {product}")
        self.product = product
        self.session = session or requests.Session()
        self.retries = retries
        self._lists = dict(tile_lists or {})
        self._lists_lock = threading.Lock()

    def _retrying(self, attempt: Callable[[], object]):
        """`attempt()`, repeated up to `retries` more times with doubling waits while
        it fails with an error that may pass."""
        for n in range(self.retries + 1):
            try:
                return attempt()
            except Exception as e:
                if n >= self.retries or not _retryable(e):
                    raise
                time.sleep(min(_BACKOFF_FIRST * 2**n, _BACKOFF_CAP))
        raise AssertionError("unreachable")

    def _tile_list(self, base: str) -> set[str]:
        # Workers resolve in parallel: one of them fetches, the others wait for it.
        with self._lists_lock:
            if base not in self._lists:

                def fetch() -> str:
                    resp = self.session.get(f"{_base_url(base)}/tileList.txt", timeout=_TIMEOUT)
                    resp.raise_for_status()
                    return resp.text

                text = self._retrying(fetch)
                self._lists[base] = {line.strip() for line in text.splitlines() if line.strip()}
            return self._lists[base]

    def _ref(self, base: str, product: str, lat: int, lon: int) -> TileRef | None:
        name = tile_name(base, lat, lon)
        if name not in self._tile_list(base):
            return None
        return TileRef(product, name, tile_url(base, lat, lon))

    def resolve(self, lat: int, lon: int) -> TileRef | None:
        ref = self._ref(self.product, self.product, lat, lon)
        if ref is None and self.product == "glo30":
            ref = self._ref("glo90", "glo90-fallback", lat, lon)
        return ref

    def resolve_stored(self, product: str, lat: int, lon: int) -> TileRef | None:
        """The tile a stored `dem_product` came from, whatever product is configured now."""
        return self._ref(base_product(product), product, lat, lon)

    def head(self, ref: TileRef) -> tuple[str | None, str | None]:
        resp = self.session.head(ref.url, timeout=_TIMEOUT, allow_redirects=True)
        resp.raise_for_status()
        return resp.headers.get("ETag"), resp.headers.get("Last-Modified")

    def download(self, ref: TileRef, dest_dir: Path) -> DownloadedTile:
        dest_dir.mkdir(parents=True, exist_ok=True)
        final = dest_dir / f"{ref.name}.tif"
        part = dest_dir / f"{ref.name}.tif.part"

        def attempt() -> DownloadedTile:
            try:
                resp = self.session.get(ref.url, stream=True, timeout=_TIMEOUT)
                try:
                    resp.raise_for_status()
                    with open(part, "wb") as fh:
                        for chunk in resp.iter_content(chunk_size=1 << 20):
                            fh.write(chunk)
                finally:
                    resp.close()
            except BaseException:
                part.unlink(missing_ok=True)
                raise
            part.replace(final)
            return DownloadedTile(final, resp.headers.get("ETag"), resp.headers.get("Last-Modified"))

        return self._retrying(attempt)


def clean_partials(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    parts = list(directory.glob("*.part"))
    for p in parts:
        p.unlink()
    return len(parts)


def mask_nodata(heights: np.ndarray, nodata: float | None) -> np.ndarray:
    """`heights` as float32 with NaN wherever there is no data."""
    heights = heights.astype(np.float32)
    bad = np.isnan(heights) | (heights < _NODATA_BELOW)
    if nodata is not None and not math.isnan(nodata):
        bad |= heights == np.float32(nodata)
    heights[bad] = np.nan
    return heights


def read_tile(path: Path, lat: int, lon: int) -> Tile:
    with rasterio.open(path) as ds:
        left, bottom, right, top = ds.bounds
        half_x = abs(ds.res[0]) / 2
        half_y = abs(ds.res[1]) / 2
        eps = 1e-9
        if not (
            left <= lon + half_x + eps
            and right >= lon + 1 - half_x - eps
            and bottom <= lat + half_y + eps
            and top >= lat + 1 - half_y - eps
        ):
            raise ValueError(
                f"{path.name} covers {ds.bounds}, expected lat {lat}..{lat + 1}, lon {lon}..{lon + 1}"
            )
        heights = mask_nodata(ds.read(1), ds.nodata)
    return Tile(heights, lat, lon)


def _edges(n: int) -> np.ndarray:
    return np.linspace(0, n, SUB + 1).astype(int)[:-1]


def subgrid_max(heights: np.ndarray) -> np.ndarray:
    """Per sub-cell ceil of the maximum; (SUB, SUB) int16, row 0 = south, column 0 = west."""
    rows, cols = heights.shape
    by_rows = np.fmax.reduceat(heights, _edges(rows), axis=0)
    cells = np.fmax.reduceat(by_rows, _edges(cols), axis=1)
    cells = cells[::-1]
    out = np.ceil(np.nan_to_num(cells, nan=0.0))
    return out.astype(np.int16)


def ground_min(tile: Tile, lat: float, lon: float, radius_m: float = 100.0) -> float:
    rows, cols = tile.heights.shape
    dlat = radius_m / _METERS_PER_DEGREE
    dlon = radius_m / (_METERS_PER_DEGREE * max(math.cos(math.radians(lat)), 1e-6))
    # fractional pixel coordinates of the point (north-up, tile covers lat..lat+1)
    y = (tile.lat + 1 - lat) * rows
    x = (lon - tile.lon) * cols
    r0 = max(int(math.floor(y - dlat * rows)), 0)
    r1 = min(int(math.floor(y + dlat * rows)), rows - 1)
    c0 = max(int(math.floor(x - dlon * cols)), 0)
    c1 = min(int(math.floor(x + dlon * cols)), cols - 1)
    r0, r1 = min(r0, rows - 1), max(r1, 0)
    c0, c1 = min(c0, cols - 1), max(c1, 0)
    window = tile.heights[r0 : r1 + 1, c0 : c1 + 1]
    if window.size == 0 or np.isnan(window).all():
        return 0.0
    return float(np.nanmin(window))
