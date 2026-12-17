import argparse
import sys
from pathlib import Path

from msagen import VERSION, notices
from msagen.build import MissingSectors, run_build
from msagen.collect import CollectError, run_collect
from msagen.config import OVERRIDE_PATH, ConfigError, load_config
from msagen.dem import TileSource
from msagen.osm import OsmError, run_osm
from msagen.peaks import run_peaks
from msagen.probe import ProbeError
from msagen.reference import ValidationError
from msagen.smoke import run_smoke
from msagen.status import CleanError, clean, status_report
from msagen.store import SectorStore
from msagen.validate import run_validate


COMMANDS = {
    "smoke": "run the smoke tests on a handful of sectors",
    "osm": "download the planet file and extract obstacles",
    "collect": "collect terrain and obstacle maxima into the sector store",
    "peaks": "download the planet file and store OSM peak elevations beside the terrain",
    "status": "report progress and data freshness",
    "validate": "compare msa.json with a reference grid; aggregates only",
    "build": "build msa.json from the sector store",
    "clean": "delete temporary files",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="msagen",
        description=f"Generates msa.json for flight simulators. {notices.WARNING}",
        epilog=notices.WARNING,
    )
    parser.add_argument("--version", action="version", version=f"msagen {VERSION}")
    parser.add_argument("--config", metavar="PATH", help="override configuration file")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for name, text in COMMANDS.items():
        p = sub.add_parser(name, help=text, description=text)
        if name in ("osm", "peaks"):
            p.add_argument(
                "--input", type=Path, action="append", metavar="PBF",
                help="use this OSM file instead of downloading the planet (repeatable)",
            )
        elif name == "collect":
            p.add_argument("--limit", type=int, metavar="N", help="process at most N sectors")
        elif name == "smoke":
            p.add_argument("--keep", action="store_true", help="keep work/smoke afterwards")
        elif name == "status":
            p.add_argument(
                "--check-tiles", action="store_true",
                help="HEAD every stored DEM tile and list those changed upstream",
            )
    return parser


def _override(args) -> Path:
    """The override configuration in effect: --config, else config.toml."""
    return OVERRIDE_PATH if args.config is None else Path(args.config)


def _load(args):
    if args.config is None:
        return load_config()
    path = _override(args)
    if not path.is_file():
        raise ConfigError(f"configuration file not found: {path}")
    return load_config(override=path)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "osm":
            cfg = _load(args)
            out = run_osm(cfg, args.input)
            print(f"obstacle extract written to {out}")
        elif args.command == "peaks":
            print(run_peaks(_load(args), args.input))
        elif args.command == "collect":
            cfg = _load(args)
            cfg.paths.store.parent.mkdir(parents=True, exist_ok=True)
            store = SectorStore(cfg.paths.store)
            try:
                n = run_collect(cfg, store, limit=args.limit)
            finally:
                store.close()
            print(f"collected {n} sectors")
        elif args.command == "smoke":
            return 0 if run_smoke(_load(args), keep=args.keep) else 1
        elif args.command == "status":
            cfg = _load(args)
            if not cfg.paths.store.exists():
                print("no store yet; run msagen collect")
                return 0
            tiles = None
            if args.check_tiles:
                tiles = TileSource(product=cfg.dem, retries=cfg.download.retries)
            store = SectorStore(cfg.paths.store, readonly=True)  # collect may be running
            try:
                print(status_report(cfg, store, tiles))
            finally:
                store.close()
        elif args.command == "clean":
            removed = clean(_load(args))
            for path in removed:
                print(f"deleted {path}")
            print(f"cleaned {len(removed)} entries")
        elif args.command == "validate":
            print(run_validate(_load(args)))
        elif args.command == "build":
            cfg = _load(args)
            print(f"msa.json written to {run_build(cfg)}")
        else:
            print(f"{args.command}: not implemented")
    except (
        ConfigError, OsmError, CollectError, ProbeError, CleanError, MissingSectors, ValidationError,
    ) as e:
        print(f"msagen: {e}", file=sys.stderr)
        return 2
    return 0
