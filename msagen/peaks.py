"""OSM peak elevations stored beside the DEM terrain (the `peaks` command).

The DEM reads sharp summits too low. `natural=peak` and `natural=volcano` nodes
with an `ele` raise the terrain of their sub-cell, kept as a separate peak grid per
sector so they can be refreshed without collecting the DEM again. Only nodes pass
pyosmium's C++ tag filter, so Python sees the peaks and volcanoes, never the
billions of other nodes. A peak well above the stored terrain is checked against the
terrain model around it, read over the network.
"""

import math
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import osmium
import osmium.filter

from msagen import osm
from msagen.config import Config
from msagen.heights import parse_ele
from msagen.plausible import doubt_peak
from msagen.probe import TerrainProbe
from msagen.review import update_review
from msagen.sectors import NONE, SUB, sector_of
from msagen.store import Doubtful, SectorRecord, SectorStore

PEAKS_FILTER_VERSION = "3"

# A peak may stand this far above the stored terrain maximum of its cell without a
# look at the terrain around it.
UNCHECKED_M = 30
PROGRESS_EVERY = 1000  # peaks checked between two progress lines
PROBE_WORKERS = 16  # small reads that mostly wait for the server

UNUSABLE = "unusable elevation"


@dataclass(frozen=True)
class Peak:
    ele_m: float | None  # None: `ele` is present but unparseable or implausible
    lat: float
    lon: float
    osm_id: str  # n<id>


def scan_peaks(inputs: list[Path]) -> Iterator[Peak]:
    """Yield every peak or volcano node that carries an `ele` tag."""
    for path in inputs:
        fp = osmium.FileProcessor(str(path), osmium.osm.osm_entity_bits.NODE).with_filter(
            osmium.filter.TagFilter(("natural", "peak"), ("natural", "volcano"))
        )
        for node in fp:
            ele = node.tags.get("ele")
            if ele is None or not node.location.valid():
                continue
            yield Peak(parse_ele(ele), node.location.lat, node.location.lon, f"n{node.id}")


def _cell(peak: Peak, sector: tuple[int, int]) -> tuple[int, int]:
    row = min(max(math.floor((peak.lat - sector[0]) * SUB), 0), SUB - 1)
    col = min(max(math.floor((peak.lon - sector[1]) * SUB), 0), SUB - 1)
    return row, col


class _SectorPeaks:
    """What the peaks of one stored sector add up to."""

    def __init__(self, rec: SectorRecord):
        self.terrain = rec.terrain
        self.dem_product = rec.dem_product
        self.grid = np.full((SUB, SUB), NONE, dtype=np.int16)
        self.accepted = 0
        self.rejected = 0

    def ground(self, cell: tuple[int, int]) -> int:
        ground = int(self.terrain[cell])
        return 0 if ground == NONE else ground  # unknown terrain counts as sea level

    def accept(self, cell: tuple[int, int], ele_m: float) -> None:
        self.accepted += 1
        self.grid[cell] = max(int(self.grid[cell]), math.ceil(ele_m))


def _look(probe: TerrainProbe, high: list) -> list:
    """The terrain around each peak of `high`, in its order, read in batches of
    PROGRESS_EVERY with a progress line on stderr after each. A batch holds the peaks
    of neighboring tiles, so that a tile is opened about once."""
    order = sorted(range(len(high)), key=lambda i: (high[i][1].dem_product, *sector_of(
        high[i][0].lat, high[i][0].lon)))
    around: list = [None] * len(high)
    for start in range(0, len(order), PROGRESS_EVERY):
        batch = order[start : start + PROGRESS_EVERY]
        points = [(high[i][1].dem_product, high[i][0].lat, high[i][0].lon) for i in batch]
        for i, local in zip(batch, probe.look(points), strict=True):
            around[i] = local
        print(f"checked {start + len(batch)}/{len(high)} peaks", file=sys.stderr)
    return around


def peak_grids(
    peaks: Iterable[Peak], store: SectorStore, probe: TerrainProbe
) -> tuple[dict[tuple[int, int], tuple[np.ndarray, int, int]], list[Doubtful]]:
    """(lat, lon) -> (peak grid, accepted, rejected) for every stored sector with a
    peak, and the rejected peaks.

    A peak at most UNCHECKED_M above the stored terrain of its cell is accepted. A
    higher one is judged by the terrain around it, which `probe` reads, and accepted
    where there is no terrain tile. One with an unusable `ele` is rejected. A cell keeps
    the highest accepted `ele` in whole meters rounded up, NONE where it has none. Peaks
    in sectors the store lacks are skipped and not counted."""
    sectors: dict[tuple[int, int], _SectorPeaks | None] = {}
    high: list[tuple[Peak, _SectorPeaks, tuple[int, int]]] = []
    doubts: list[Doubtful] = []

    def reject(peak: Peak, sector: _SectorPeaks, reason: str) -> None:
        sector.rejected += 1
        doubts.append(
            Doubtful(peak.osm_id, "peak", "peak", peak.lat, peak.lon, peak.ele_m, None, reason)
        )

    for peak in peaks:
        key = sector_of(peak.lat, peak.lon)
        if key not in sectors:
            rec = store.get(*key)
            sectors[key] = None if rec is None else _SectorPeaks(rec)
        sector = sectors[key]
        if sector is None:
            continue
        cell = _cell(peak, key)
        if peak.ele_m is None:
            reject(peak, sector, UNUSABLE)
        elif peak.ele_m <= sector.ground(cell) + UNCHECKED_M:
            sector.accept(cell, peak.ele_m)
        else:
            high.append((peak, sector, cell))

    around = _look(probe, high)
    for (peak, sector, cell), local in zip(high, around, strict=True):
        # Without a tile the terrain model has no land there, as around a missed island.
        reason = None if local is None else doubt_peak(peak.ele_m, local.max_m, local.filled)
        if reason is None:
            sector.accept(cell, peak.ele_m)
        else:
            reject(peak, sector, reason)

    grids = {
        key: (s.grid, s.accepted, s.rejected) for key, s in sectors.items() if s is not None
    }
    return grids, doubts


def _store_peaks(cfg: Config, inputs: list[Path]) -> str:
    snapshot = max(osm._snapshot_of(p) for p in inputs)
    store = SectorStore(cfg.paths.store)
    try:
        grids, doubts = peak_grids(scan_peaks(inputs), store, TerrainProbe(PROBE_WORKERS))
        store.replace_peaks(grids, snapshot, PEAKS_FILTER_VERSION, doubts)
        update_review(cfg, store)
        accepted, rejected, sectors = store.peak_totals()
    finally:
        store.close()
    return f"peaks {snapshot}: {accepted} accepted, {rejected} rejected, {sectors} sectors with peaks"


def run_peaks(cfg: Config, inputs: list[Path] | None = None) -> str:
    """Replace the store's peak grids from `inputs`, or from the downloaded planet,
    which is deleted afterwards (an input never is). A failed read of the terrain
    raises ProbeError and leaves the stored peaks and the planet file as they were.
    Returns a one-line summary."""
    import requests

    if not cfg.paths.store.exists():
        raise osm.OsmError(f"no sector store at {cfg.paths.store}; run msagen collect first")
    if inputs:
        return _store_peaks(cfg, [Path(p) for p in inputs])
    with requests.Session() as session:
        url, name, md5 = osm.resolve_planet(cfg.osm.planet_md5_url, session)
        planet = osm.download(url, cfg.paths.work / name, md5, session)
    summary = _store_peaks(cfg, [planet])
    osm.remove_finished(planet)
    return summary
