"""The review list: every doubtful object with a link to it in OpenStreetMap."""

import csv
import os
import sys
from pathlib import Path

from msagen.config import Config
from msagen.store import Doubtful, SectorStore

REVIEW_NAME = "osm-review.csv"
COLUMNS = ("source", "type", "reason", "claimed_m", "used_m", "lat", "lon", "osm_id", "url")

_KINDS = {"n": "node", "w": "way"}


def _url(osm_id: str) -> str:
    return f"https://www.openstreetmap.org/{_KINDS[osm_id[0]]}/{osm_id[1:]}"


def _row(d: Doubtful) -> tuple:
    def meters(value: float | None) -> float | str:
        return "" if value is None else round(value, 1)

    return (
        d.source, d.type, d.reason, meters(d.claimed_m), meters(d.used_m),
        round(d.lat, 7), round(d.lon, 7), d.osm_id, _url(d.osm_id),
    )


def write_review(store: SectorStore, path: Path) -> int:
    """Write the store's doubtful objects to `path`, the highest claim first and
    those without a readable one last. Returns the number of rows."""
    doubts = sorted(
        store.doubtful(),
        key=lambda d: (d.claimed_m is None, -(d.claimed_m or 0.0), d.osm_id, d.source),
    )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with open(part, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(COLUMNS)
        writer.writerows(_row(d) for d in doubts)
    try:
        os.replace(part, path)
    except OSError:
        part.unlink(missing_ok=True)
        raise
    return len(doubts)


def update_review(cfg: Config, store: SectorStore) -> None:
    """Write the review list beside `msa.json`."""
    path = cfg.paths.output.parent / REVIEW_NAME
    try:
        write_review(store, path)
    except OSError as e:  # e.g. open in a spreadsheet: no reason to fail the run
        print(f"could not write {path}: {e}", file=sys.stderr)
