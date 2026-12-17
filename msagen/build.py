"""Apply the rule to the sector store and write msa.json."""

import json
import os
from collections.abc import Mapping
from dataclasses import asdict, fields
from datetime import date
from pathlib import Path

from msagen import notices
from msagen.config import Config, Obstacles, Region
from msagen.rule import Rule, mora_ft, obstacle_grid, sector_heights, terrain_grid
from msagen.sectors import sectors
from msagen.store import SectorStore


class MissingSectors(RuntimeError):
    def __init__(self, missing: list[tuple[int, int]]):
        self.missing = missing
        shown = ", ".join(f"({lat}, {lon})" for lat, lon in missing[:5])
        more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
        super().__init__(
            f"{len(missing)} sectors are not in the store (lat, lon): {shown}{more}; run collect first"
        )


def region_products(store: SectorStore, region: Region) -> set[str]:
    keys = sectors(region)
    return {rec.dem_product for rec in store.records(keys).values()}


def build_grid(store: SectorStore, region: Region, rule: Rule) -> list[list[int]]:
    needed = sectors(region, ring=1 if rule.margin > 0 else 0)
    done = store.done()
    missing = [k for k in needed if k not in done]
    if missing:
        raise MissingSectors(missing)

    cache: dict[tuple[int, int], object] = {}

    def grid_of(lat: int, lon: int):
        key = (lat, lon)
        if key not in cache:
            rec = store.get(lat, lon)
            cache[key] = (
                None
                if rec is None
                else (
                    terrain_grid(rec, store.peaks([key]).get(key)),
                    obstacle_grid(rec, rule.defaults_m),
                )
            )
        return cache[key]

    rows = []
    for lat in range(region.south, region.north):
        row = []
        for lon in range(region.west, region.east):
            terrain, obstacle = sector_heights(lat, lon, grid_of, rule.margin)
            row.append(mora_ft(terrain, obstacle, rule) // 100)
        rows.append(row)
        # Only the rows a sector can still reach stay cached.
        for key in [k for k in cache if k[0] < lat - 1]:
            del cache[key]
    return rows


UNKNOWN = "unknown"
NO_PEAKS = "none"


def obstacle_settings(store: SectorStore) -> dict:
    """The [obstacles] filter settings the store's obstacles were extracted with,
    typed as in the configuration; "unknown" where the store does not know them."""
    out = {}
    for f in fields(Obstacles):
        try:
            out[f.name] = f.type(store.get_meta(f.name))
        except (TypeError, ValueError):  # absent, or "unknown"
            out[f.name] = UNKNOWN
    try:  # the plausibility caps the sectors were collected with
        out["max_height_m"] = json.loads(store.get_meta("max_height_m"))
    except (TypeError, ValueError):
        out["max_height_m"] = UNKNOWN
    return out


def msa_document(
    grid: list[list[int]],
    region: Region,
    rule: Rule,
    products: set[str],
    osm_snapshot: str,
    generated: date,
    obstacles: Mapping | None = None,
    peaks_snapshot: str = NO_PEAKS,
) -> dict:
    """The msa.json object. `obstacles` holds the filter settings of the
    obstacle extract, which change the result too; missing ones are "unknown".
    `peaks_snapshot` is the OSM snapshot of the peak grids, "none" without any."""
    rule_fields = asdict(rule)
    rule_fields["defaults_m"] = dict(rule.defaults_m)
    obstacles = obstacles or {}
    rule_fields["obstacles"] = {
        name: obstacles.get(name, UNKNOWN) for name in [*(f.name for f in fields(Obstacles)), "max_height_m"]
    }
    return {
        "format": "msa-grid",
        "version": 1,
        "warning": f"{notices.WARNING} The values are derived from open elevation and obstacle "
        "data and are not validated aeronautical data.",
        "license": "ODbL-1.0",
        "attribution": notices.attribution(products),
        "liability": notices.liability(products),
        "source": notices.SOURCE_URL,
        "generated": generated.isoformat(),
        "data": {
            "dem": ",".join(sorted(products - {"none"})),
            "osm": osm_snapshot,
            "peaks": peaks_snapshot,
        },
        "rule": rule_fields,
        "south": region.south,
        "north": region.north,
        "west": region.west,
        "east": region.east,
        "unit": "100ft",
        "rows": grid,
    }


def write_json(path: Path, doc: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with open(part, "w", encoding="utf-8", newline="") as f:
        json.dump(doc, f, separators=(",", ":"), ensure_ascii=False)
    os.replace(part, path)


def run_build(cfg: Config) -> Path:
    if not cfg.paths.store.exists():
        raise MissingSectors(sectors(cfg.region))
    store = SectorStore(cfg.paths.store)
    try:
        grid = build_grid(store, cfg.region, cfg.rule)
        products = region_products(store, cfg.region)
        snapshot = store.get_meta("osm_snapshot") or UNKNOWN
        obstacles = obstacle_settings(store)
        peaks_snapshot = store.get_meta("peaks_snapshot") or NO_PEAKS
    finally:
        store.close()
    doc = msa_document(
        grid, cfg.region, cfg.rule, products, snapshot, date.today(),
        obstacles=obstacles, peaks_snapshot=peaks_snapshot,
    )
    write_json(cfg.paths.output, doc)
    return cfg.paths.output
