"""Resumable collection of per-sector terrain and obstacle maxima into the store."""

import json
import math
import sys
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from msagen import VERSION
from msagen.config import Config
from msagen.dem import TileSource, clean_partials, ground_min, read_tile, subgrid_max
from msagen.heights import MAX_HEIGHT_M
from msagen.osm import Obstacle, ObstacleExtract, remove_finished
from msagen.plausible import doubt_height
from msagen.review import update_review
from msagen.sectors import NONE, SUB, sectors
from msagen.store import Doubtful, Highest, SectorRecord, SectorStore
from msagen.types import OBSTACLE_TYPES

PROGRESS_EVERY = 100
_INT16_MAX = np.iinfo(np.int16).max


class CollectError(RuntimeError):
    pass


def _cell(lat: int, lon: int, o: Obstacle) -> tuple[int, int]:
    row = min(max(int((o.lat - lat) * SUB), 0), SUB - 1)
    col = min(max(int((o.lon - lon) * SUB), 0), SUB - 1)
    return row, col


def _meters(value: float) -> int:
    return int(min(math.ceil(value), _INT16_MAX))


def collect_sector(
    lat: int,
    lon: int,
    tiles: TileSource,
    obstacles: list[Obstacle],
    work: Path,
    osm_snapshot: str,
    filter_version: str,
) -> SectorRecord:
    """Reduce one sector to its record; the tile file is gone when this returns.

    SQLite connections belong to the thread that opened them, so the caller reads
    the sector's obstacles and hands the list in, together with the extract's
    snapshot and filter version.
    """
    tile = None
    product, name, etag, last_modified = "none", None, None, None
    terrain = np.zeros((SUB, SUB), dtype=np.int16)
    ref = tiles.resolve(lat, lon)
    if ref is not None:
        downloaded = tiles.download(ref, Path(work) / "tiles")
        try:
            tile = read_tile(downloaded.path, lat, lon)
        finally:
            downloaded.path.unlink(missing_ok=True)
        terrain = subgrid_max(tile.heights)
        product, name = ref.product, ref.name
        etag, last_modified = downloaded.etag, downloaded.last_modified

    tagged_top = {t: np.full((SUB, SUB), NONE, dtype=np.int16) for t in OBSTACLE_TYPES}
    untagged_ground = {t: np.full((SUB, SUB), NONE, dtype=np.int16) for t in OBSTACLE_TYPES}
    tagged_n = dict.fromkeys(OBSTACLE_TYPES, 0)
    untagged_n = dict.fromkeys(OBSTACLE_TYPES, 0)
    highest: Highest | None = None
    doubtful: list[Doubtful] = []
    for o in obstacles:
        ground = ground_min(tile, o.lat, o.lon) if tile is not None else 0.0
        r, c = _cell(lat, lon, o)
        height, claimed, doubt = o.height_m, o.claimed_m, o.doubt
        if height is not None:
            here = doubt_height(o.type, height, ground, o.named, o.support)
            if here is not None:
                # `claimed` is set if the extract had already changed the height.
                height, claimed, doubt = None, height if claimed is None else claimed, here
        if doubt is not None:
            doubtful.append(
                Doubtful(o.osm_id, "obstacle", o.type, o.lat, o.lon, claimed, height, doubt)
            )
        if height is None:
            untagged_n[o.type] += 1
            arr, value = untagged_ground[o.type], _meters(ground)
        else:
            tagged_n[o.type] += 1
            arr, value = tagged_top[o.type], _meters(ground + height)
            if highest is None or ground + height > highest.ground_m + highest.height_m:
                highest = Highest(o.osm_id, o.type, height, ground, o.lat, o.lon)
        arr[r, c] = max(arr[r, c], value)

    return SectorRecord(
        lat=lat,
        lon=lon,
        terrain=terrain,
        tagged_top=tagged_top,
        untagged_ground=untagged_ground,
        counts={t: (tagged_n[t], untagged_n[t]) for t in OBSTACLE_TYPES},
        dem_product=product,
        tile=name,
        etag=etag,
        last_modified=last_modified,
        osm_timestamp=osm_snapshot,
        filter_version=filter_version,
        generator_version=VERSION,
        processed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        highest=highest,
        doubtful=tuple(doubtful),
    )


def _remove_tile_files(directory: Path) -> None:
    if directory.is_dir():
        for p in list(directory.glob("*.part")) + list(directory.glob("*.tif")):
            p.unlink(missing_ok=True)


def _say_if_from_another_filter(store: SectorStore, extract_path: Path) -> None:
    """A complete store has nothing to collect, so a newer extract would go unnoticed."""
    if not extract_path.exists():
        return
    extract = ObstacleExtract(extract_path)
    try:
        other = extract.filter_version not in store.filter_versions()
    finally:
        extract.close()
    if other:
        print(
            "the store is complete but comes from another obstacle filter;"
            " move it away to collect again",
            file=sys.stderr,
        )


def run_collect(
    cfg: Config,
    store: SectorStore,
    tiles: TileSource | None = None,
    extract_path: Path | None = None,
    limit: int | None = None,
    delete_extract_when_done: bool = True,
) -> int:
    work = Path(cfg.paths.work)
    tile_dir = work / "tiles"
    extract_path = Path(extract_path) if extract_path else work / "obstacles.sqlite"
    clean_partials(tile_dir)

    # The ring is always collected: the margin is a rule setting that may change later.
    done = store.done()
    todo = [s for s in sectors(cfg.region, ring=1) if s not in done]
    if not todo:
        update_review(cfg, store)
        _say_if_from_another_filter(store, extract_path)
        return 0
    if not extract_path.exists():
        raise CollectError(f"{extract_path} not found; run `msagen osm` first")
    _remove_tile_files(tile_dir)  # whole tiles left behind by a killed run
    if tiles is None:
        tiles = TileSource(product=cfg.dem, retries=cfg.download.retries)
    batch = todo if limit is None else todo[: max(limit, 0)]

    extract = ObstacleExtract(extract_path)
    processed = 0
    failed: list[tuple[int, int]] = []
    try:
        others = sorted(store.filter_versions() - {extract.filter_version})
        if others:
            raise CollectError(
                f"{cfg.paths.store} holds sectors of obstacle filter version {', '.join(others)},"
                f" the extract has {extract.filter_version}; move or delete the store to collect"
                " into an empty store"
            )
        store.set_meta("osm_snapshot", extract.snapshot)
        store.set_meta("filter_version", extract.filter_version)
        store.set_meta("max_height_m", json.dumps(MAX_HEIGHT_M))
        for key, value in extract.source.items():  # filter settings, planet file and md5
            store.set_meta(key, value)
        workers = max(cfg.download.workers, 1)
        pending: dict[Future, tuple[int, int]] = {}
        queue = deque(batch)
        pool = ThreadPoolExecutor(max_workers=workers)
        try:
            while queue or pending:
                while queue and len(pending) < workers * 2:
                    lat, lon = queue.popleft()
                    # Read on this thread: the extract connection is bound to it.
                    obstacles = extract.in_sector(lat, lon)
                    fut = pool.submit(
                        collect_sector, lat, lon, tiles, obstacles, work,
                        extract.snapshot, extract.filter_version,
                    )
                    pending[fut] = (lat, lon)
                finished, _ = wait(pending, return_when=FIRST_COMPLETED)
                for fut in finished:
                    lat, lon = pending.pop(fut)
                    try:
                        record = fut.result()
                    except Exception as e:  # download after retries, corrupt tile, ...
                        # The other sectors go on; a rerun retries this one.
                        failed.append((lat, lon))
                        print(f"sector {lat},{lon} failed: {e}", file=sys.stderr)
                        continue
                    store.put(record)  # only this thread writes
                    processed += 1
                    if processed % PROGRESS_EVERY == 0:
                        print(f"collected {processed}/{len(batch)} sectors", file=sys.stderr)
        except BaseException:
            # Ctrl-C or a failure of this thread: stop submitting, let running workers
            # finish (each deletes its own tile), keep what is already committed.
            for fut in pending:
                fut.cancel()
            pool.shutdown(wait=True)
            _remove_tile_files(tile_dir)
            raise
        pool.shutdown(wait=True)
    finally:
        extract.close()

    update_review(cfg, store)
    if failed:
        _remove_tile_files(tile_dir)  # whatever a failed worker left behind
        print(
            "failed sectors (lat,lon): " + " ".join(f"{lat},{lon}" for lat, lon in sorted(failed)),
            file=sys.stderr,
        )
        raise CollectError(
            f"{len(failed)} of {len(batch)} sectors failed; the obstacle extract is kept,"
            " run collect again to retry them"
        )
    if delete_extract_when_done and processed == len(todo):
        remove_finished(extract_path)
        remove_finished(Path(str(extract_path) + ".part"))
    return processed
