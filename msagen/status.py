"""Progress report on the sector store and cleanup of the work folder."""

import shutil
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from msagen.config import PROJECT_ROOT, Config
from msagen.sectors import sectors
from msagen.store import SectorStore


class CleanError(ValueError):
    pass


def _work_files(cfg: Config) -> str:
    work = cfg.paths.work
    planets = sorted(p.name for p in work.glob("planet-*.osm.pbf"))
    partial = sorted(p.name for p in work.glob("planet-*.osm.pbf.part"))
    extract = [n for n in ("obstacles.sqlite", "obstacles.sqlite.part") if (work / n).exists()]
    return (
        f"work: planet {', '.join(planets) if planets else 'absent'}; "
        f"partial planet {', '.join(partial) if partial else 'absent'}; "
        f"extract {', '.join(extract) if extract else 'absent'}"
    )


def _age_days(stamp: str, now: datetime) -> str:
    try:
        then = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return "age unknown"
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return f"{(now - then).days} days old"


def _check_tiles(cfg, rows, tiles) -> tuple[list[str], list[str]]:
    """Lines for the tiles changed upstream (ETag changed or no longer listed) and
    for those whose check failed, each sorted."""
    jobs = []
    changed, failed = [], []
    for lat, lon, product, tile, etag in rows:
        ref = tiles.resolve_stored(product, lat, lon)
        if ref is None:
            changed.append(f"  {lat},{lon}: tile {tile} is no longer listed")
        else:
            jobs.append((lat, lon, ref, etag))

    def check(job):
        lat, lon, ref, etag = job
        try:
            current, _ = tiles.head(ref)
        except Exception as e:  # network trouble must not hide the other sectors
            return failed, f"  {lat},{lon}: check failed ({e})"
        if current != etag:
            return changed, f"  {lat},{lon}: ETag changed ({etag} -> {current})"
        return None, None

    with ThreadPoolExecutor(max_workers=max(cfg.download.workers, 1)) as pool:
        for target, line in pool.map(check, jobs):
            if target is not None:
                target.append(line)
    return sorted(changed), sorted(failed)


def _counted(title: str, lines: list[str]) -> list[str]:
    return [f"{title}: {len(lines) if lines else 'none'}"] + lines


def status_report(cfg: Config, store: SectorStore, tiles=None, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    wanted = sectors(cfg.region, ring=1)
    wanted_set = set(wanted)
    done = [r for r in store.provenance() if (r[0], r[1]) in wanted_set]
    out = [f"sectors: {len(done)} of {len(wanted)} done (region plus ring)"]
    products = Counter(r[2] for r in done)
    out.append(
        "dem products: " + (", ".join(f"{k} {v}" for k, v in sorted(products.items())) or "none")
    )
    stamps = sorted({r[5] for r in done})
    snapshot = store.get_meta("osm_snapshot")
    if snapshot:
        out.append(f"osm snapshot: {snapshot} ({_age_days(snapshot, now)})")
    else:
        out.append("osm snapshot: none")
    if stamps and stamps != [snapshot]:
        out.append("sector osm timestamps: " + ", ".join(stamps))
    peaks_snapshot = store.get_meta("peaks_snapshot")
    if peaks_snapshot:
        accepted, rejected, _ = store.peak_totals()
        out.append(f"peaks: {peaks_snapshot} ({accepted} accepted, {rejected} rejected)")
    else:
        out.append("peaks: none")
    out.append(f"doubtful objects: {len(store.doubtful())}")
    versions = sorted({r[6] for r in done})
    out.append("generator versions: " + (", ".join(versions) if versions else "none"))
    if len(store.filter_versions()) > 1:
        out.append(
            "sectors from different obstacle filters: collect into an empty store to redo them"
        )
    out.append(_work_files(cfg))
    if tiles is not None:
        rows = [(r[0], r[1], r[2], r[3], r[4]) for r in done if r[3]]
        changed, failed = _check_tiles(cfg, rows, tiles)
        out += _counted("tiles changed upstream", changed)
        out += _counted("tile checks failed", failed)
    return "\n".join(out)


def clean(cfg: Config) -> list[Path]:
    work = cfg.paths.work.resolve()
    if work == PROJECT_ROOT.resolve() or PROJECT_ROOT.resolve().is_relative_to(work):
        raise CleanError(f"refusing to clean {work}: it is or contains the project folder")
    for name in ("store", "output"):
        keep = getattr(cfg.paths, name).resolve()
        if keep.is_relative_to(work):
            raise CleanError(f"refusing to clean {work}: it is or contains paths.{name} ({keep})")
    for name in ("store", "output"):
        folder = getattr(cfg.paths, name).resolve().parent
        if folder != PROJECT_ROOT.resolve() and work.is_relative_to(folder):
            raise CleanError(
                f"refusing to clean {work}: it is inside the folder of paths.{name} ({folder})"
            )
    if not work.is_dir():
        return []
    removed = []
    for entry in sorted(work.iterdir()):
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
        removed.append(entry)
    return removed
