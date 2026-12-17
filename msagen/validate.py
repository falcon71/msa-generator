"""Compare msa.json with a reference grid. Fits and searches nothing.

Only aggregate statistics over the whole dataset leave this module. Reference
values and per-sector differences stay in memory and are never written, cached,
logged or printed.
"""

import json
from dataclasses import dataclass

from msagen.config import Config
from msagen.notices import WARNING
from msagen.reference import ValidationError, read_reference, to_sectors

# With few sectors an aggregate is a sector's own difference, and with it the
# reference value: validation refuses to run on fewer compared sectors.
MIN_SECTORS = 500
MATCH_FT = 100  # a match is a difference within this many feet
FLOOR_FT = 1000  # sectors where both values are at the floor are not compared


@dataclass(frozen=True)
class Comparison:
    n: int
    within: float  # share of compared sectors, 0..1
    lower: float  # ours lower than the reference by more than MATCH_FT
    higher: float  # ours higher than the reference by more than MATCH_FT
    mae: float  # mean absolute difference in feet
    left_out: int


def compare(doc: dict, reference: dict[tuple[int, int], int], left_out: int) -> Comparison:
    """`doc` is a parsed msa.json; `rows[i][j]` is sector (south + i, west + j) in
    hundreds of feet. Only sectors present in both are compared."""
    south, west = doc["south"], doc["west"]
    diffs = []
    for i, row in enumerate(doc["rows"]):
        for j, value in enumerate(row):
            ref = reference.get((south + i, west + j))
            if ref is None:
                continue
            ours = value * 100
            if ours == FLOOR_FT and ref == FLOOR_FT:
                continue
            diffs.append(ours - ref)
    n = len(diffs)
    if n < MIN_SECTORS:
        raise ValidationError(f"only {n} sectors can be compared; at least {MIN_SECTORS} are required")
    return Comparison(
        n=n,
        within=sum(abs(d) <= MATCH_FT for d in diffs) / n,
        lower=sum(d < -MATCH_FT for d in diffs) / n,
        higher=sum(d > MATCH_FT for d in diffs) / n,
        mae=sum(abs(d) for d in diffs) / n,
        left_out=left_out,
    )


def report(c: Comparison) -> str:
    return "\n".join(
        [
            WARNING,
            f"compared sectors: {c.n}",
            f"within +-{MATCH_FT} ft: {c.within:.1%}",
            f"lower by more than {MATCH_FT} ft: {c.lower:.1%}",
            f"higher by more than {MATCH_FT} ft: {c.higher:.1%}",
            f"mean absolute difference: {c.mae:.0f} ft",
            f"reference cells left out: {c.left_out}",
        ]
    )


def run_validate(cfg: Config) -> str:
    out = cfg.paths.output
    if not out.is_file():
        raise ValidationError(f"{out} does not exist; run msagen build")
    if cfg.paths.reference is None:
        raise ValidationError("paths.reference is not set in config.toml")
    if not cfg.reference.table:
        raise ValidationError("reference.table is not set in config.toml")
    try:
        doc = json.loads(out.read_text(encoding="utf-8"))
        doc["south"], doc["west"], doc["rows"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ValidationError(f"{out} is not a readable msa.json: {e}") from e
    reference, left_out = to_sectors(read_reference(cfg.paths.reference, cfg.reference.table))
    return report(compare(doc, reference, left_out))
