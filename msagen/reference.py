"""Read-only access to a reference grid MORA table, used only for validation.

The reference dataset is third-party data. It is opened read-only, nothing from it
is cached or written, and no per-sector value or difference leaves this process:
callers publish only aggregate statistics over the whole dataset.

Layout of the table: one row per `starting_latitude` and block of
`starting_longitude`, with columns `mora01` to `mora30` holding the MORA in
hundreds of feet (`UNK` = unknown) for the sectors whose west edge is
`starting_longitude + NN - 1`. `starting_latitude` is a sector's south edge: its
values are -90 to 89, which as south edges are exactly the sectors -90..-89 up to
89..90. Some blocks appear more than once; `to_sectors` merges the copies.
"""

import re
import sqlite3
from contextlib import closing
from pathlib import Path

MORA_COLUMNS = tuple(f"mora{n:02d}" for n in range(1, 31))

_TABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

Row = tuple[int, int, list[int | None]]


class ValidationError(RuntimeError):
    pass


def _feet(value) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if text.upper() == "UNK":
        return None
    return int(text) * 100


def read_reference(path: Path, table: str) -> list[Row]:
    """All rows of `table` as (starting_latitude, starting_longitude,
    [feet or None per moraNN]). The database is opened read-only."""
    if not isinstance(table, str) or not _TABLE_NAME.fullmatch(table):
        raise ValidationError("the reference table name is not a plain identifier")
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    cols = ", ".join(MORA_COLUMNS)
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            found = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
                (table,),
            ).fetchone()
            if found is None:
                raise ValidationError(f"{path}: no table {table!r}")
            raw = conn.execute(
                f'SELECT starting_latitude, starting_longitude, {cols} FROM "{table}"'
            ).fetchall()
    except sqlite3.Error as e:
        raise ValidationError(f"cannot read table {table!r} from {path}: {e}") from e
    rows = []
    for lat, lon, *values in raw:
        try:
            rows.append((int(lat), int(lon), [_feet(v) for v in values]))
        except (TypeError, ValueError):
            # The offending value is not shown: it is reference data.
            raise ValidationError(f"{path}: unexpected value in table {table!r}") from None
    return rows


def _wrap_lon(lon: int) -> int:
    return (lon + 180) % 360 - 180


def to_sectors(rows: list[Row]) -> tuple[dict[tuple[int, int], int], int]:
    """Known values keyed by the sector's south-west corner (lat, lon), and the
    number of reference cells left out.

    `starting_latitude` is the sector's south edge; `moraNN` is the sector with west
    edge `starting_longitude + NN - 1`, wrapped into -180..179.

    A block (starting_latitude, starting_longitude) may appear several times. Per
    sector the known values of all copies must agree; if they differ the sector is
    dropped. A sector unknown in every copy stays unknown. Both count as left out,
    once per sector; only the count leaves this function, never the values.
    """
    known: dict[tuple[int, int], set[int]] = {}
    for start_lat, start_lon, values in rows:
        for n, ft in enumerate(values):
            cell = known.setdefault((start_lat, _wrap_lon(start_lon + n)), set())
            if ft is not None:
                cell.add(ft)
    out = {k: next(iter(v)) for k, v in known.items() if len(v) == 1}
    return out, len(known) - len(out)
