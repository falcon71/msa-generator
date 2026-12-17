"""Configuration loading: config.default.toml overridden by an optional config.toml."""

import math
import tomllib
from dataclasses import dataclass
from pathlib import Path

from msagen.rule import Rule
from msagen.sectors import SUB
from msagen.types import OBSTACLE_TYPES

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATH = PROJECT_ROOT / "config.default.toml"
OVERRIDE_PATH = PROJECT_ROOT / "config.toml"

DEM_PRODUCTS = ("glo30", "glo90")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Region:
    south: int
    north: int
    west: int
    east: int


@dataclass(frozen=True)
class Paths:
    work: Path
    store: Path
    output: Path
    reference: Path | None


@dataclass(frozen=True)
class Download:
    workers: int
    retries: int


@dataclass(frozen=True)
class Obstacles:
    building_min_height_m: float
    building_min_levels: int
    meters_per_level: float


@dataclass(frozen=True)
class Reference:
    table: str | None


@dataclass(frozen=True)
class Osm:
    planet_md5_url: str


@dataclass(frozen=True)
class Config:
    region: Region
    dem: str
    paths: Paths
    download: Download
    obstacles: Obstacles
    osm: Osm
    rule: Rule
    reference: Reference


def _read(path: Path) -> dict:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from e


def _merge(base: dict, over: dict) -> dict:
    """Override keys replace default keys; nested tables merge key by key."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _region(raw: dict) -> Region:
    vals = {}
    for key in ("south", "north", "west", "east"):
        v = raw.get(key)
        if not _is_int(v):
            raise ConfigError(f"region.{key} must be an integer, got {v!r}")
        vals[key] = v
    r = Region(**vals)
    if not (-90 <= r.south < r.north <= 90):
        raise ConfigError(f"region needs -90 <= south < north <= 90, got {r.south}, {r.north}")
    if not (-180 <= r.west < r.east <= 180):
        raise ConfigError(f"region needs -180 <= west < east <= 180, got {r.west}, {r.east}")
    return r


def _path(value: str, root: Path) -> Path:
    p = Path(value)
    return p if p.is_absolute() else root / p


# A margin covers at most a whole neighboring sector.
MAX_MARGIN = SUB


def validate_rule(rule: Rule) -> Rule:
    """The rule itself, or ConfigError naming the first parameter out of range.

    Feet values (the buffers, the allowances and the floor) are whole hundreds (the
    output unit), the step is positive, the margin counts 0 to MAX_MARGIN sub-cells,
    and default heights are finite and not negative.
    """
    for name in ("b_low", "b_high", "threshold", "step", "floor", "margin",
                 "terrain_allowance", "obstacle_allowance"):
        v = getattr(rule, name)
        if not _is_int(v):
            raise ConfigError(f"rule.{name} must be an integer, got {v!r}")
    if rule.step <= 0 or rule.step % 100:
        raise ConfigError(f"rule.step must be a positive multiple of 100, got {rule.step}")
    for name in ("floor", "b_low", "b_high", "terrain_allowance", "obstacle_allowance"):
        v = getattr(rule, name)
        if v < 0 or v % 100:
            raise ConfigError(f"rule.{name} must be a multiple of 100 and >= 0, got {v}")
    if rule.threshold < 0:
        raise ConfigError(f"rule.threshold must be >= 0, got {rule.threshold}")
    if not 0 <= rule.margin <= MAX_MARGIN:
        raise ConfigError(f"rule.margin must be within 0..{MAX_MARGIN}, got {rule.margin}")
    for t, v in rule.defaults_m.items():
        if t not in OBSTACLE_TYPES:
            raise ConfigError(f"unknown obstacle type in rule.defaults_m: {t!r}")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            raise ConfigError(f"rule.defaults_m.{t} must be a finite number >= 0, got {v!r}")
    return rule


def _rule(raw: dict) -> Rule:
    defaults = dict(raw.get("defaults_m", {}))
    for name, v in defaults.items():
        if name not in OBSTACLE_TYPES:
            raise ConfigError(f"unknown obstacle type in rule.defaults_m: {name!r}")
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ConfigError(f"rule.defaults_m.{name} must be a number, got {v!r}")
    fields = {k: v for k, v in raw.items() if k != "defaults_m"}
    try:
        rule = Rule(**fields, defaults_m={t: float(defaults.get(t, 0.0)) for t in OBSTACLE_TYPES})
    except TypeError as e:
        raise ConfigError(f"invalid [rule] table: {e}") from e
    return validate_rule(rule)


def _reference(raw: dict) -> Reference:
    table = raw.get("table")
    if table is not None and not isinstance(table, str):
        raise ConfigError(f"reference.table must be a string, got {table!r}")
    return Reference(table=table or None)


def load_config(default: Path = DEFAULT_PATH, override: Path | None = OVERRIDE_PATH) -> Config:
    raw = _read(default)
    if override is not None and Path(override).exists():
        raw = _merge(raw, _read(Path(override)))
    try:
        dem = raw["dem"]
        if dem not in DEM_PRODUCTS:
            raise ConfigError(f"dem must be one of {DEM_PRODUCTS}, got {dem!r}")
        p = raw["paths"]
        ref = p.get("reference")
        paths = Paths(
            work=_path(p["work"], PROJECT_ROOT),
            store=_path(p["store"], PROJECT_ROOT),
            output=_path(p["output"], PROJECT_ROOT),
            reference=_path(ref, PROJECT_ROOT) if ref else None,
        )
        d = raw["download"]
        o = raw["obstacles"]
        return Config(
            region=_region(raw["region"]),
            dem=dem,
            paths=paths,
            download=Download(workers=int(d["workers"]), retries=int(d["retries"])),
            obstacles=Obstacles(
                building_min_height_m=float(o["building_min_height_m"]),
                building_min_levels=int(o["building_min_levels"]),
                meters_per_level=float(o["meters_per_level"]),
            ),
            osm=Osm(planet_md5_url=raw["osm"]["planet_md5_url"]),
            rule=_rule(raw["rule"]),
            reference=_reference(raw.get("reference", {})),
        )
    except KeyError as e:
        raise ConfigError(f"missing configuration key {e}") from e
