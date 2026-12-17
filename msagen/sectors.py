"""1 degree sector iteration with ring neighbors and antimeridian wrap."""

import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # config imports rule, which imports this module
    from msagen.config import Region

SUB = 10
NONE = -32768


def _wrap_lon(lon: int) -> int:
    return (lon + 180) % 360 - 180


def sector_of(lat: float, lon: float) -> tuple[int, int]:
    """The sector of a point. Latitude 90 and longitude 180 are the outer edges of
    the last sectors."""
    return min(math.floor(lat), 89), min(math.floor(lon), 179)


def sectors(region: "Region", ring: int = 0) -> list[tuple[int, int]]:
    """South-west corners (lat, lon), south to north, west to east.

    The ring widens the region on every side. Latitudes are clamped to
    -90..89; longitudes wrap and the widened span is capped at a full circle.
    """
    lat_lo = max(region.south - ring, -90)
    lat_hi = min(region.north + ring, 90)
    lon_lo = region.west - ring
    lon_hi = region.east + ring
    lon_hi = min(lon_hi, lon_lo + 360)
    return [
        (lat, _wrap_lon(lon))
        for lat in range(lat_lo, lat_hi)
        for lon in range(lon_lo, lon_hi)
    ]


def neighbor(lat: int, lon: int, dlat: int, dlon: int) -> tuple[int, int] | None:
    nlat = lat + dlat
    if nlat < -90 or nlat > 89:
        return None
    return nlat, _wrap_lon(lon + dlon)
