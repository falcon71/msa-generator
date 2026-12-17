"""OSM planet download and the obstacle extract (work/obstacles.sqlite).

The planet has billions of nodes, so Python never sees them all: pyosmium's C++
filters pass only objects carrying a relevant key, and the node locations needed for
way centroids come from a second pass restricted to exactly the referenced node IDs.
"""

import hashlib
import math
import re
import shutil
import sqlite3
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, fields
from pathlib import Path

import osmium
import osmium.filter

from msagen.config import Config, Obstacles
from msagen.heights import classify, is_tall_building, levels, parse_height
from msagen.plausible import Building, claimed_height, judge_buildings, judge_turbine

FILTER_VERSION = "4"

# Keys that can make an object an obstacle. Plain `building` is deliberately absent:
# it would let hundreds of millions of buildings through. A tall building is
# recognised by `height` or `building:levels`; classify() then insists on `building` or
# `building:part`.
RELEVANT_KEYS = ("man_made", "power", "aerialway", "height", "building:levels")

RESERVE_BYTES = 5 * 1024**3
CHUNK = 1 << 20
_PLANET_LINE = re.compile(r"^([0-9a-fA-F]{32})\s+\*?(\S+)\s*$")
_NAME_DATE = re.compile(r"(\d{2})(\d{2})(\d{2})")


# Run-wide facts an extract records besides its snapshot and filter version: the
# filter settings of [obstacles] and the planet file it came from. collect copies
# them into the store. Extracts written before these existed read as "unknown".
FILTER_SETTINGS = tuple(f.name for f in fields(Obstacles))
SOURCE_KEYS = FILTER_SETTINGS + ("planet_file", "planet_md5")
UNKNOWN = "unknown"


class OsmError(RuntimeError):
    pass


@dataclass(frozen=True)
class Obstacle:
    type: str
    height_m: float | None
    lat: float
    lon: float
    osm_id: str = ""  # n<id> or w<id>; empty in extracts older than the ids
    named: bool = False  # has `name`, `wikidata` or `wikipedia`
    claimed_m: float | None = None  # the height of the tags, if judging changed it
    doubt: str | None = None  # why judging changed it
    support: str | None = None  # "strong" or "weak": what a tall height stands on


_COLUMNS = tuple(f.name for f in fields(Obstacle))


# --- the extract ----------------------------------------------------------


class ObstacleExtract:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._db = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True)
        meta = dict(self._db.execute("SELECT key, value FROM meta"))
        self.snapshot: str = meta["snapshot"]
        self.filter_version: str = meta["filter_version"]
        self.source: dict[str, str] = {k: meta.get(k, UNKNOWN) for k in SOURCE_KEYS}
        present = {row[1] for row in self._db.execute("PRAGMA table_info(obstacle)")}
        # An extract written before a column existed reads with its default.
        self._columns = [c for c in _COLUMNS if c in present]

    def in_sector(self, lat: int, lon: int) -> list[Obstacle]:
        rows = self._db.execute(
            f"SELECT {', '.join(self._columns)} FROM obstacle WHERE lat_i = ? AND lon_i = ?"
            " ORDER BY rowid",
            (lat, lon),
        )
        found = []
        for row in rows:
            values = dict(zip(self._columns, row))
            values["named"] = bool(values.get("named"))
            found.append(Obstacle(**values))
        return found

    def close(self) -> None:
        self._db.close()

    @staticmethod
    def create(
        path: Path,
        snapshot: str,
        filter_version: str,
        obstacles: Iterable[Obstacle],
        source: Mapping[str, str] | None = None,
    ) -> int:
        """Write `<path>.part`, then rename. Returns the number of obstacles written.

        `source` holds values for SOURCE_KEYS; keys left out read back as "unknown"."""
        extra = dict(source or {})
        unexpected = set(extra) - set(SOURCE_KEYS)
        if unexpected:
            raise ValueError(f"unexpected extract meta keys: {sorted(unexpected)}")
        path = Path(path)
        part = Path(str(path) + ".part")
        part.unlink(missing_ok=True)
        db = sqlite3.connect(part)
        try:
            db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute(
                "CREATE TABLE obstacle (type TEXT NOT NULL, height_m REAL, lat REAL NOT NULL,"
                " lon REAL NOT NULL, osm_id TEXT NOT NULL, named INTEGER NOT NULL,"
                " claimed_m REAL, doubt TEXT, support TEXT,"
                " lat_i INTEGER NOT NULL, lon_i INTEGER NOT NULL)"
            )
            insert = f"INSERT INTO obstacle VALUES ({','.join('?' * (len(_COLUMNS) + 2))})"
            db.executemany(
                "INSERT INTO meta VALUES (?, ?)",
                [("snapshot", snapshot), ("filter_version", filter_version), *extra.items()],
            )
            count = 0
            batch: list[tuple] = []
            for o in obstacles:
                batch.append(
                    (
                        o.type, o.height_m, o.lat, o.lon, o.osm_id, o.named, o.claimed_m, o.doubt,
                        o.support, math.floor(o.lat), math.floor(o.lon),
                    )
                )
                if len(batch) >= 50_000:
                    db.executemany(insert, batch)
                    count += len(batch)
                    batch = []
            db.executemany(insert, batch)
            count += len(batch)
            db.execute("CREATE INDEX obstacle_sector ON obstacle (lat_i, lon_i)")
            db.commit()
        except BaseException:
            db.close()
            part.unlink(missing_ok=True)
            raise
        db.close()
        part.replace(path)
        return count


# --- download -------------------------------------------------------------


def resolve_planet(md5_url: str, session) -> tuple[str, str, str]:
    """Read the `.md5` file and return (url of the dated planet file, file name, md5)."""
    resp = session.get(md5_url, timeout=60)
    resp.raise_for_status()
    for line in resp.text.splitlines():
        m = _PLANET_LINE.match(line)
        if m:
            md5, name = m.group(1).lower(), m.group(2)
            return md5_url.rsplit("/", 1)[0] + "/" + name, name, md5
    raise OsmError(f"no 'md5  file name' line in {md5_url}")


def _gb(n: float) -> str:
    return f"{n / 1024**3:.1f}"


def _hash_file(path: Path, h) -> None:
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)


def download(
    url: str, dest: Path, md5: str, session, free_space: Callable = shutil.disk_usage
) -> Path:
    """Fetch `url` to `dest`, resuming `dest.part` by HTTP range, verifying the md5."""
    dest = Path(dest)
    part = Path(str(dest) + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)

    if dest.exists():  # finished earlier, e.g. filtering died afterwards
        h = hashlib.md5()
        _hash_file(dest, h)
        if h.hexdigest() == md5.lower():
            return dest
        dest.unlink()

    head = session.head(url, allow_redirects=True, timeout=60)
    head.raise_for_status()
    try:
        total = int(head.headers["Content-Length"])
    except (KeyError, ValueError) as e:
        raise OsmError(f"{url} does not report its size") from e

    have = part.stat().st_size if part.exists() else 0
    if have > total:
        part.unlink()
        have = 0
    remaining = total - have
    free = free_space(dest.parent).free
    if remaining > free - RESERVE_BYTES:
        drive = dest.resolve().drive or str(dest.resolve().anchor)
        raise OsmError(
            f"need {_gb(remaining + RESERVE_BYTES)} GB free on {drive}, have {_gb(free)} GB"
        )

    h = hashlib.md5()
    if have < total:
        headers = {"Range": f"bytes={have}-"} if have else {}
        with session.get(url, headers=headers, stream=True, timeout=60) as resp:
            resp.raise_for_status()
            if have and resp.status_code == 206:
                _hash_file(part, h)
                mode = "ab"
            else:  # fresh download, or the server ignored the range: start over
                mode = "wb"
            with open(part, mode) as f:
                for chunk in resp.iter_content(CHUNK):
                    h.update(chunk)
                    f.write(chunk)
    else:
        _hash_file(part, h)

    if h.hexdigest() != md5.lower():
        part.unlink(missing_ok=True)
        raise OsmError(f"md5 mismatch for {url}: expected {md5}, got {h.hexdigest()}")
    part.replace(dest)
    return dest


# --- filtering ------------------------------------------------------------


def _snapshot_of(path: Path) -> str:
    reader = osmium.io.Reader(str(path), osmium.osm.osm_entity_bits.NOTHING)
    try:
        header = reader.header()
        for key in ("osmosis_replication_timestamp", "timestamp"):
            value = header.get(key)
            if value:
                return value
    finally:
        reader.close()
    m = _NAME_DATE.search(path.name)
    if m:
        yy, mm, dd = (int(g) for g in m.groups())
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            return f"{2000 + yy:04d}-{mm:02d}-{dd:02d}"
    return "unknown"


@dataclass(frozen=True, slots=True)
class _Tags:
    """What the tags of an obstacle say, kept until its position is known."""

    type: str
    height_m: float | None
    levels: float | None  # buildings only
    rotor_m: float | None  # wind turbines only
    osm_id: str
    named: bool
    notable: bool
    part: bool


def _obstacle(t: _Tags, lat: float, lon: float) -> Obstacle:
    """The obstacle of an object that is not a building; a turbine is judged by its rotor."""
    height, doubt, support = judge_turbine(t.height_m, t.rotor_m)
    claimed = None if doubt is None else t.height_m
    return Obstacle(t.type, height, lat, lon, t.osm_id, t.named, claimed, doubt, support)


def _judged(
    found: list[tuple[_Tags, float, float]], meters_per_level: float
) -> Iterator[Obstacle]:
    """The obstacles of the buildings `found` (tags, lat, lon), with implausible
    heights replaced."""
    buildings = [
        Building(t.height_m, t.levels, t.notable, lat, lon, t.named, t.part)
        for t, lat, lon in found
    ]
    verdicts = judge_buildings(buildings, meters_per_level)
    for (t, lat, lon), building, (height, doubt, support) in zip(found, buildings, verdicts):
        claimed = None if doubt is None else claimed_height(building, meters_per_level)
        yield Obstacle(t.type, height, lat, lon, t.osm_id, t.named, claimed, doubt, support)


def _scan(path: Path, cfg: Obstacles) -> Iterator[Obstacle]:
    """Yield the obstacles of one file: nodes at once, ways after the centroid pass,
    and the buildings last, since they are judged among themselves."""
    wanted = osmium.osm.osm_entity_bits.NODE | osmium.osm.osm_entity_bits.WAY
    ways: list[tuple[_Tags, list[int]]] = []
    buildings: list[tuple[_Tags, float, float]] = []
    needed: set[int] = set()

    fp = osmium.FileProcessor(str(path), wanted).with_filter(
        osmium.filter.KeyFilter(*RELEVANT_KEYS)
    )
    for obj in fp:
        tags = {t.k: t.v for t in obj.tags}
        kind = classify(tags)
        if kind is None:
            continue
        if kind == "building" and not is_tall_building(
            tags, cfg.building_min_height_m, cfg.building_min_levels
        ):
            continue
        notable = bool(tags.get("wikidata") or tags.get("wikipedia"))
        found = _Tags(
            kind,
            parse_height(tags.get("height")),
            levels(tags) if kind == "building" else None,
            parse_height(tags.get("rotor:diameter")) if kind == "wind_turbine" else None,
            f"{'n' if obj.is_node() else 'w'}{obj.id}",
            notable or bool(tags.get("name")),
            notable,
            tags.get("building:part", "no") != "no",
        )
        if obj.is_node():
            if not obj.location.valid():
                continue
            lat, lon = obj.location.lat, obj.location.lon
            if kind == "building":
                buildings.append((found, lat, lon))
            else:
                yield _obstacle(found, lat, lon)
        elif obj.is_way():
            refs = list(dict.fromkeys(n.ref for n in obj.nodes))  # closed ring: drop repeat
            if refs:
                ways.append((found, refs))
                needed.update(refs)

    coords: dict[int, tuple[float, float]] = {}
    if needed:
        fp = osmium.FileProcessor(str(path), osmium.osm.osm_entity_bits.NODE).with_filter(
            osmium.filter.IdFilter(needed)
        )
        for node in fp:
            if node.location.valid():
                coords[node.id] = (node.location.lat, node.location.lon)
    for found, refs in ways:
        pts = [coords[r] for r in refs if r in coords]
        if not pts:
            continue
        lat = sum(p[0] for p in pts) / len(pts)
        lon = sum(p[1] for p in pts) / len(pts)
        if found.type == "building":
            buildings.append((found, lat, lon))
        else:
            yield _obstacle(found, lat, lon)
    yield from _judged(buildings, cfg.meters_per_level)


def filter_obstacles(
    inputs: list[Path], out: Path, obstacles_cfg: Obstacles, planet_md5: str | None = None
) -> int:
    """Write the obstacle extract of `inputs` to `out`; returns the number of obstacles.

    The extract records the filter settings, the input file names and, when
    known, the md5 of the planet file."""
    inputs = [Path(p) for p in inputs]
    snapshot = max(_snapshot_of(p) for p in inputs)
    source = {k: str(getattr(obstacles_cfg, k)) for k in FILTER_SETTINGS}
    source["planet_file"] = ", ".join(p.name for p in inputs)
    source["planet_md5"] = planet_md5 or UNKNOWN

    def everything() -> Iterator[Obstacle]:
        for path in inputs:
            yield from _scan(path, obstacles_cfg)

    return ObstacleExtract.create(Path(out), snapshot, FILTER_VERSION, everything(), source)


def remove_finished(path: Path) -> None:
    """Delete a temporary file that is no longer needed. A failure (a virus scanner
    or an indexer holding the file on Windows) is reported, not raised: it must not
    fail a run whose results are already written."""
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as e:
        print(f"could not delete {path}: {e}; remove it with `msagen clean`", file=sys.stderr)


def run_osm(cfg: Config, inputs: list[Path] | None = None, out: Path | None = None) -> Path:
    import requests

    out = Path(out) if out is not None else cfg.paths.work / "obstacles.sqlite"
    out.parent.mkdir(parents=True, exist_ok=True)
    if inputs:
        filter_obstacles(inputs, out, cfg.obstacles)
        return out
    with requests.Session() as session:
        url, name, md5 = resolve_planet(cfg.osm.planet_md5_url, session)
        planet = download(url, cfg.paths.work / name, md5, session)
    filter_obstacles([planet], out, cfg.obstacles, planet_md5=md5)
    remove_finished(planet)
    return out
