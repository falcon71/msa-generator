"""Network smoke tests on a handful of sectors, working only in work/smoke."""

import dataclasses
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from msagen.build import run_build
from msagen.collect import collect_sector, run_collect
from msagen.config import Config
from msagen.dem import TileSource
from msagen.osm import ObstacleExtract, download, run_osm
from msagen.rule import mora_ft, obstacle_grid, sector_heights, terrain_grid
from msagen.sectors import NONE
from msagen.store import SectorRecord, SectorStore

EXTRACT_URLS = (
    "https://download.geofabrik.de/asia/gcc-states-latest.osm.pbf",
    "https://download.geofabrik.de/europe/denmark-latest.osm.pbf",
)


@dataclass(frozen=True)
class Scenario:
    name: str
    lat: int
    lon: int


RESOLUTION_SECTORS = (
    Scenario("Mont Blanc", 45, 6),
    Scenario("Everest", 27, 86),
    Scenario("Aconcagua", -33, -70),
    Scenario("Colorado Rockies", 39, -106),
    Scenario("Denali", 63, -152),
)

CHECK_SECTORS = {
    "Dubai": (25, 55),
    "Horns Rev": (55, 7),
    "open water": (0, -30),
    "GLO-30 gap": (40, 44),
    "reduced width": (70, 20),
    "antimeridian east": (65, -180),
    "antimeridian west": (65, 179),
}

# south, north, west, east
END_TO_END_REGION = (45, 50, 5, 10)


def _download_extracts(smoke_dir: Path) -> list[Path]:
    import requests

    paths = []
    with requests.Session() as session:
        for url in EXTRACT_URLS:
            resp = session.get(url + ".md5", timeout=60)
            resp.raise_for_status()
            md5 = resp.text.split()[0]
            print(f"downloading {url}")
            paths.append(download(url, smoke_dir / url.rsplit("/", 1)[1], md5, session))
    return paths


def _terrain_max(rec: SectorRecord) -> int:
    return int(rec.terrain.max())


def _mora(rec: SectorRecord, cfg: Config) -> int:
    """MORA of the sector alone (no neighbors), with the configured rule."""
    grids = (terrain_grid(rec), obstacle_grid(rec, cfg.rule.defaults_m))
    own = (rec.lat, rec.lon)
    terrain, obstacle = sector_heights(
        rec.lat, rec.lon, lambda a, b: grids if (a, b) == own else None, 0
    )
    return mora_ft(terrain, obstacle, cfg.rule)


def _resolution_table(cfg, extract, work, sources) -> None:
    print("\nResolution table (terrain maximum in m, MORA ft with the configured rule)")
    print(f"{'sector':<18}{'lat,lon':>10}{'GLO-30':>9}{'GLO-90':>9}{'diff m':>8}"
          f"{'MORA 30':>9}{'MORA 90':>9}")
    for s in RESOLUTION_SECTORS:
        recs = {
            p: collect_sector(
                s.lat, s.lon, sources[p], extract.in_sector(s.lat, s.lon), work,
                extract.snapshot, extract.filter_version,
            )
            for p in ("glo30", "glo90")
        }
        m30, m90 = _terrain_max(recs["glo30"]), _terrain_max(recs["glo90"])
        print(f"{s.name:<18}{f'{s.lat},{s.lon}':>10}{m30:>9}{m90:>9}{m30 - m90:>8}"
              f"{_mora(recs['glo30'], cfg):>9}{_mora(recs['glo90'], cfg):>9}")


def _checks(cfg, extract, work, source) -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []

    def record(key: str) -> SectorRecord:
        lat, lon = CHECK_SECTORS[key]
        return collect_sector(
            lat, lon, source, extract.in_sector(lat, lon), work,
            extract.snapshot, extract.filter_version,
        )

    def add(name: str, ok: bool, detail: str) -> None:
        results.append((name, ok, detail))

    rec = record("Dubai")
    mora = _mora(rec, cfg)
    top = int(rec.tagged_top["building"].max())
    # 828 m = 2717 ft, +100 ft obstacle allowance, +1000 ft -> 3900
    add("Dubai MORA 3900", mora == 3900, f"MORA {mora} ft, product {rec.dem_product}")
    add("Dubai tagged building >= 800 m", top >= 800,
        f"highest tagged building top {top} m, counts {rec.counts['building']}")

    rec = record("Horns Rev")
    turbines = rec.counts["wind_turbine"]
    add("Horns Rev has no DEM tile", rec.dem_product == "none", f"product {rec.dem_product}")
    add("Horns Rev has wind turbines", turbines[0] + turbines[1] > 0,
        f"wind_turbine (tagged, untagged) {turbines}")

    rec = record("open water")
    mora = _mora(rec, cfg)
    add("open water has no DEM tile", rec.dem_product == "none", f"product {rec.dem_product}")
    add("open water MORA 1000", mora == 1000, f"MORA {mora} ft")

    rec = record("GLO-30 gap")
    add("GLO-30 gap falls back to GLO-90", rec.dem_product == "glo90-fallback",
        f"product {rec.dem_product}, tile {rec.tile}")

    for key in ("reduced width", "antimeridian east", "antimeridian west"):
        rec = record(key)
        top = _terrain_max(rec)
        add(f"{key} reads", rec.dem_product != "none" and top > NONE,
            f"product {rec.dem_product}, tile {rec.tile}, terrain maximum {top} m")
    return results


def _end_to_end(cfg, extract_path, smoke_dir) -> list[tuple[str, bool, str]]:
    south, north, west, east = END_TO_END_REGION
    region = dataclasses.replace(cfg.region, south=south, north=north, west=west, east=east)
    out = smoke_dir / "msa.json"
    sub = dataclasses.replace(
        cfg,
        region=region,
        paths=dataclasses.replace(
            cfg.paths, work=smoke_dir, store=smoke_dir / "smoke.sqlite", output=out
        ),
    )
    store = SectorStore(sub.paths.store)
    try:
        n = run_collect(sub, store, extract_path=extract_path, delete_extract_when_done=False)
    finally:
        store.close()
    run_build(sub)
    doc = json.loads(out.read_text(encoding="utf-8"))
    rows = doc["rows"]
    shape = (len(rows), {len(r) for r in rows})
    ok = shape == (north - south, {east - west})
    values = [v for r in rows for v in r]
    return [("end to end 5x5 grid", ok,
             f"collected {n} sectors, shape {shape[0]}x{sorted(shape[1])}, "
             f"MORA range {min(values)}..{max(values)} (hundreds of ft)")]


def run_smoke(cfg: Config, keep: bool = False) -> bool:
    smoke_dir = Path(cfg.paths.work) / "smoke"
    tiles_dir = smoke_dir / "tiles"
    smoke_dir.mkdir(parents=True, exist_ok=True)
    results: list[tuple[str, bool, str]] = []
    try:
        sub = dataclasses.replace(cfg, paths=dataclasses.replace(cfg.paths, work=smoke_dir))
        pbfs = _download_extracts(smoke_dir)
        extract_path = run_osm(sub, inputs=pbfs, out=smoke_dir / "obstacles.sqlite")
        for p in pbfs:
            p.unlink(missing_ok=True)

        sources = {p: TileSource(product=p, retries=cfg.download.retries)
                   for p in ("glo30", "glo90")}
        extract = ObstacleExtract(extract_path)
        try:
            _resolution_table(cfg, extract, smoke_dir, sources)
            results += _checks(cfg, extract, smoke_dir, sources["glo30"])
        finally:
            extract.close()
        results += _end_to_end(cfg, extract_path, smoke_dir)
        leftovers = sorted(p.name for p in tiles_dir.glob("*")) if tiles_dir.is_dir() else []
        results.append(("tile folder is empty", not leftovers, f"left over: {leftovers}"))
    finally:
        print("\nChecks")
        for name, ok, detail in results:
            print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
        if keep:
            print(f"kept {smoke_dir}")
        else:
            shutil.rmtree(smoke_dir, ignore_errors=True)
    return bool(results) and all(ok for _, ok, _ in results)
