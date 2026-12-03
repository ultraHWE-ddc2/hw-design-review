"""Coverage matrix: what this tool checks, and who covers the rest.

``references/coverage_matrix.csv`` lists every check the review needs for
power, RF and clock, FPGA and processor, sensor and analog, field interfaces
and the netlist/BOM foundation. Each row names the increment that builds it,
whether it is automated, engineer-assisted or deferred, the verification
activity that covers it until then, and the responsible role (Astra A-10).

A required check that is not built is reported as unsupported or as covered by
another review, never as not applicable. ``validate_coverage`` enforces that
the matrix and the frozen rule list agree.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

AUTOMATION = frozenset({"automated", "engineer-assisted", "deferred"})
COLUMNS = ("check_id", "domain", "check", "increment", "automation", "rule_id", "covered_until_built_by", "owner_role")

#: The matrix shipped with the skill; used when no other matrix is given, so a
#: report can never show "no gaps" just because the matrix was left out (A-38).
DEFAULT_MATRIX = Path(__file__).resolve().parents[2] / "references" / "coverage_matrix.csv"


class CoverageError(ValueError):
    pass


@dataclass(frozen=True)
class CoverageRow:
    check_id: str
    domain: str
    check: str
    increment: str
    automation: str
    rule_id: str
    covered_until_built_by: str
    owner_role: str


def load_coverage(path: str | Path) -> list[CoverageRow]:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or tuple(reader.fieldnames) != COLUMNS:
            raise CoverageError(f"{path}: header must be {', '.join(COLUMNS)}")
        rows = [CoverageRow(**{k: (row[k] or "").strip() for k in COLUMNS}) for row in reader]
    if not rows:
        raise CoverageError(f"{path}: the coverage matrix has no rows")
    return rows


def validate_coverage(rows: list[CoverageRow], rule_ids: Iterable[str], current_increment: str = "1A") -> list[str]:
    """Return every inconsistency between the matrix and the rule list."""
    problems: list[str] = []
    ids = [r.check_id for r in rows]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(f"check id {dup} appears more than once")
    known_rules = set(rule_ids)
    mapped: set[str] = set()
    for row in rows:
        where = f"{row.check_id} ({row.check})"
        if row.automation not in AUTOMATION:
            problems.append(f"{where}: automation must be one of {sorted(AUTOMATION)}, not {row.automation!r}")
        if not row.owner_role:
            problems.append(f"{where}: owner_role is required")
        if row.rule_id:
            if row.rule_id not in known_rules:
                problems.append(f"{where}: rule {row.rule_id} is not in the frozen rule list")
            mapped.add(row.rule_id)
            if row.automation != "automated":
                problems.append(f"{where}: a row with a rule id must be 'automated'")
        else:
            if row.automation == "automated" and row.increment == current_increment:
                problems.append(f"{where}: automated in {current_increment} but no rule id")
            if not row.covered_until_built_by:
                problems.append(f"{where}: not built, so covered_until_built_by is required")
    for rule_id in sorted(known_rules - mapped):
        problems.append(f"rule {rule_id} has no coverage-matrix row")
    return problems


def not_built(rows: list[CoverageRow]) -> list[CoverageRow]:
    """Rows this version of the tool does not check."""
    return [r for r in rows if not r.rule_id]
