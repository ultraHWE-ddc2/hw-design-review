"""Evidence attached to check results.

Every rule declares the evidence kinds it may cite. The engine refuses a FAIL
result that carries no evidence, or that cites a kind its rule does not
declare (see ``engine.evaluate_rule``). Evidence names the exact source and
location and states the extracted claim, so a reviewer can check that the
evidence actually supports the finding.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class EvidenceKind(str, Enum):
    """Where a piece of evidence comes from."""

    NETLIST = "netlist"  # the typed design file produced from the ECAD export
    BOM = "bom"  # one assembly variant's bill of materials
    CONNECTIVITY_REPORT = "connectivity_report"  # independent ECAD connectivity report
    CONFIG = "config"  # review configuration (allow-lists, option groups)
    DATASHEET = "datasheet"  # reserved for 1B part cards
    REQUIREMENT = "requirement"  # reserved for traceability rules
    POLICY = "policy"  # reserved for derating rules (Skill 3)


@dataclass(frozen=True)
class Evidence:
    """One cited fact: what source, where in it, and what it says."""

    kind: EvidenceKind
    source: str  # input role, e.g. "design", "bom:BASE", "connectivity_report"
    location: str  # e.g. "net RESET_N", "row 14", "page 12, table 7"
    claim: str  # the extracted fact, in plain words
    source_revision: str | None = None
    conditions: str | None = None
    #: False when the location is a BOM row number or a file path: both change without the
    #: facts changing, so they are displayed but kept out of finding fingerprints.
    location_stable: bool = True

    def fingerprint_key(self) -> tuple[str, str, str, str]:
        return (self.kind.value, self.source, self.location if self.location_stable else "", self.claim)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "kind": self.kind.value,
            "source": self.source,
            "location": self.location,
            "claim": self.claim,
        }
        if self.source_revision is not None:
            data["source_revision"] = self.source_revision
        if self.conditions is not None:
            data["conditions"] = self.conditions
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Evidence":
        return cls(
            kind=EvidenceKind(data["kind"]),
            source=data["source"],
            location=data["location"],
            claim=data["claim"],
            source_revision=data.get("source_revision"),
            conditions=data.get("conditions"),
        )
