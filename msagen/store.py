"""Permanent SQLite store with one row per 1 degree sector."""

import sqlite3
from collections.abc import Iterable
from dataclasses import astuple, dataclass
from pathlib import Path

import numpy as np

from msagen.sectors import SUB
from msagen.types import OBSTACLE_TYPES

SCHEMA_VERSION = "3"
DEM_PRODUCTS = ("glo30", "glo90", "glo90-fallback", "none")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sectors (
    lat INTEGER NOT NULL, lon INTEGER NOT NULL,
    terrain BLOB NOT NULL,
    dem_product TEXT NOT NULL, tile TEXT, etag TEXT, last_modified TEXT,
    osm_timestamp TEXT NOT NULL, filter_version TEXT NOT NULL,
    generator_version TEXT NOT NULL, processed_at TEXT NOT NULL,
    PRIMARY KEY (lat, lon)
);
CREATE TABLE IF NOT EXISTS sector_types (
    lat INTEGER NOT NULL, lon INTEGER NOT NULL, type TEXT NOT NULL,
    tagged_top BLOB NOT NULL, untagged_ground BLOB NOT NULL,
    tagged_count INTEGER NOT NULL, untagged_count INTEGER NOT NULL,
    PRIMARY KEY (lat, lon, type)
);
CREATE TABLE IF NOT EXISTS sector_peaks (
    lat INTEGER NOT NULL, lon INTEGER NOT NULL,
    grid BLOB NOT NULL,
    accepted INTEGER NOT NULL, rejected INTEGER NOT NULL,
    PRIMARY KEY (lat, lon)
);
CREATE TABLE IF NOT EXISTS sector_highest (
    lat INTEGER NOT NULL, lon INTEGER NOT NULL,
    osm_id TEXT NOT NULL, type TEXT NOT NULL,
    height_m REAL NOT NULL, ground_m REAL NOT NULL,
    obj_lat REAL NOT NULL, obj_lon REAL NOT NULL,
    PRIMARY KEY (lat, lon)
);
CREATE TABLE IF NOT EXISTS doubtful (
    osm_id TEXT NOT NULL, source TEXT NOT NULL, type TEXT NOT NULL,
    lat REAL NOT NULL, lon REAL NOT NULL,
    claimed_m REAL, used_m REAL, reason TEXT NOT NULL,
    PRIMARY KEY (osm_id, source)
);
CREATE INDEX IF NOT EXISTS doubtful_place ON doubtful (source, lat, lon);
"""


@dataclass(frozen=True)
class Highest:
    """The obstacle with a known height whose top is the highest of its sector."""

    osm_id: str
    type: str
    height_m: float
    ground_m: float
    lat: float
    lon: float


@dataclass(frozen=True)
class Doubtful:
    """An OSM object whose claimed height or elevation was not believed."""

    osm_id: str  # n<id> or w<id>
    source: str  # "obstacle" or "peak"
    type: str
    lat: float
    lon: float
    claimed_m: float | None  # None: unreadable
    used_m: float | None  # None: unknown
    reason: str


@dataclass
class SectorRecord:
    lat: int
    lon: int
    terrain: np.ndarray
    tagged_top: dict[str, np.ndarray]
    untagged_ground: dict[str, np.ndarray]
    counts: dict[str, tuple[int, int]]
    dem_product: str
    tile: str | None
    etag: str | None
    last_modified: str | None
    osm_timestamp: str
    filter_version: str
    generator_version: str
    processed_at: str
    # Written by put; get and records leave the defaults. Read them with
    # SectorStore.highest and SectorStore.doubtful.
    highest: Highest | None = None
    doubtful: tuple[Doubtful, ...] = ()


def _encode(arr: np.ndarray) -> bytes:
    return np.ascontiguousarray(arr, dtype="<i2").tobytes()


def _decode(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype="<i2").astype(np.int16).reshape(SUB, SUB)


class SectorStore:
    def __init__(self, path: Path, readonly: bool = False):
        """Open the store, creating it if needed. `readonly` opens an existing store
        without schema changes or writes (no write lock, so another process may be
        collecting meanwhile); every write then fails.

        A read-write open migrates an older store by adding the tables it lacks (peaks
        in version 2, highest and doubtful objects in version 3); existing tables
        and rows stay as they are. A read-only older store reads as if those tables
        were empty."""
        if readonly:
            uri = f"file:{Path(path).resolve().as_posix()}?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True)
            return
        self._conn = sqlite3.connect(str(path))
        self._conn.executescript(_SCHEMA)
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,)
            )
            self._conn.execute(
                "UPDATE meta SET value = ?"
                " WHERE key = 'schema_version' AND value IN ('1', '2')",
                (SCHEMA_VERSION,),
            )

    def put(self, rec: SectorRecord) -> None:
        if rec.dem_product not in DEM_PRODUCTS:
            raise ValueError(f"unknown dem_product {rec.dem_product!r}")
        # Everything is written inside one transaction; an exception rolls back
        # all of it, so a sector is either complete or absent.
        with self._conn:
            key = (rec.lat, rec.lon)
            self._conn.execute("DELETE FROM sector_types WHERE lat=? AND lon=?", key)
            self._conn.execute(
                "INSERT OR REPLACE INTO sectors VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    *key,
                    _encode(rec.terrain),
                    rec.dem_product,
                    rec.tile,
                    rec.etag,
                    rec.last_modified,
                    rec.osm_timestamp,
                    rec.filter_version,
                    rec.generator_version,
                    rec.processed_at,
                ),
            )
            for t in OBSTACLE_TYPES:
                tagged, untagged = rec.counts[t]
                self._conn.execute(
                    "INSERT INTO sector_types VALUES (?,?,?,?,?,?,?)",
                    (
                        *key,
                        t,
                        _encode(rec.tagged_top[t]),
                        _encode(rec.untagged_ground[t]),
                        tagged,
                        untagged,
                    ),
                )
            self._conn.execute("DELETE FROM sector_highest WHERE lat=? AND lon=?", key)
            if rec.highest is not None:
                self._conn.execute(
                    "INSERT INTO sector_highest VALUES (?,?,?,?,?,?,?,?)",
                    (*key, *astuple(rec.highest)),
                )
            self._conn.execute(
                "DELETE FROM doubtful WHERE source = 'obstacle'"
                " AND lat >= ? AND lat < ? AND lon >= ? AND lon < ?",
                (rec.lat, rec.lat + 1, rec.lon, rec.lon + 1),
            )
            self._insert_doubts(rec.doubtful)

    def _insert_doubts(self, doubts: Iterable[Doubtful]) -> None:
        # REPLACE: overlapping input files hold the same object twice. One without
        # an id (from an old extract) could be neither told apart nor looked up.
        self._conn.executemany(
            "INSERT OR REPLACE INTO doubtful VALUES (?,?,?,?,?,?,?,?)",
            [astuple(d) for d in doubts if d.osm_id],
        )

    def has(self, lat: int, lon: int) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM sectors WHERE lat=? AND lon=?", (lat, lon)
        ).fetchone()
        return row is not None

    def done(self) -> set[tuple[int, int]]:
        return set(self._conn.execute("SELECT lat, lon FROM sectors"))

    def filter_versions(self) -> set[str]:
        """The versions of the obstacle filter the stored sectors were collected with."""
        return {v for (v,) in self._conn.execute("SELECT DISTINCT filter_version FROM sectors")}

    def get(self, lat: int, lon: int) -> SectorRecord | None:
        return self.records([(lat, lon)]).get((lat, lon))

    def records(self, keys) -> dict[tuple[int, int], SectorRecord]:
        out = {}
        for lat, lon in keys:
            row = self._conn.execute(
                "SELECT terrain, dem_product, tile, etag, last_modified, osm_timestamp,"
                " filter_version, generator_version, processed_at"
                " FROM sectors WHERE lat=? AND lon=?",
                (lat, lon),
            ).fetchone()
            if row is None:
                continue
            tagged, untagged, counts = {}, {}, {}
            for t, tb, ub, tc, uc in self._conn.execute(
                "SELECT type, tagged_top, untagged_ground, tagged_count, untagged_count"
                " FROM sector_types WHERE lat=? AND lon=?",
                (lat, lon),
            ):
                tagged[t], untagged[t], counts[t] = _decode(tb), _decode(ub), (tc, uc)
            out[(lat, lon)] = SectorRecord(
                lat, lon, _decode(row[0]), tagged, untagged, counts, *row[1:]
            )
        return out

    def provenance(self) -> list[tuple[int, int, str, str | None, str | None, str, str]]:
        """(lat, lon, dem_product, tile, etag, osm_timestamp, generator_version) per sector."""
        return list(
            self._conn.execute(
                "SELECT lat, lon, dem_product, tile, etag, osm_timestamp, generator_version"
                " FROM sectors ORDER BY lat, lon"
            )
        )

    def _has_table(self, name: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        return row is not None

    def highest(self, lat: int, lon: int) -> Highest | None:
        """The obstacle that sets the sector's highest known obstacle top."""
        if not self._has_table("sector_highest"):
            return None
        row = self._conn.execute(
            "SELECT osm_id, type, height_m, ground_m, obj_lat, obj_lon"
            " FROM sector_highest WHERE lat=? AND lon=?",
            (lat, lon),
        ).fetchone()
        return None if row is None else Highest(*row)

    def doubtful(self) -> list[Doubtful]:
        """Every doubtful object, by id and source."""
        if not self._has_table("doubtful"):
            return []
        rows = self._conn.execute(
            "SELECT osm_id, source, type, lat, lon, claimed_m, used_m, reason"
            " FROM doubtful ORDER BY osm_id, source"
        )
        return [Doubtful(*row) for row in rows]

    def replace_peaks(
        self,
        grids: dict[tuple[int, int], tuple[np.ndarray, int, int]],
        snapshot: str,
        filter_version: str,
        doubts: Iterable[Doubtful],
    ) -> None:
        """Replace every peak grid with `grids` ((lat, lon) -> (grid, accepted,
        rejected)) and every doubtful peak with `doubts`, and record the run. One
        transaction: an exception leaves the previous peaks and their meta as they
        were."""
        with self._conn:
            self._conn.execute("DELETE FROM sector_peaks")
            for (lat, lon), (grid, accepted, rejected) in grids.items():
                self._conn.execute(
                    "INSERT INTO sector_peaks VALUES (?,?,?,?,?)",
                    (lat, lon, _encode(grid), accepted, rejected),
                )
            self._conn.execute("DELETE FROM doubtful WHERE source = 'peak'")
            self._insert_doubts(doubts)
            self._conn.executemany(
                "INSERT OR REPLACE INTO meta VALUES (?,?)",
                [("peaks_snapshot", snapshot), ("peaks_filter_version", filter_version)],
            )

    def peaks(self, keys) -> dict[tuple[int, int], np.ndarray]:
        """The peak grids of those `keys` that have one."""
        if not self._has_table("sector_peaks"):
            return {}
        out = {}
        for lat, lon in keys:
            row = self._conn.execute(
                "SELECT grid FROM sector_peaks WHERE lat=? AND lon=?", (lat, lon)
            ).fetchone()
            if row is not None:
                out[(lat, lon)] = _decode(row[0])
        return out

    def peak_totals(self) -> tuple[int, int, int]:
        """(accepted peaks, rejected peaks, sectors with an accepted peak)."""
        if not self._has_table("sector_peaks"):
            return 0, 0, 0
        accepted, rejected, sectors = self._conn.execute(
            "SELECT COALESCE(SUM(accepted), 0), COALESCE(SUM(rejected), 0),"
            " COALESCE(SUM(accepted > 0), 0) FROM sector_peaks"
        ).fetchone()
        return accepted, rejected, sectors

    def get_meta(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    def close(self) -> None:
        self._conn.close()
