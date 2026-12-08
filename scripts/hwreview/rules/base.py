"""Rule base class and shared helpers.

A rule declares:

* ``rule_id`` and ``version``. The version is recorded in every run manifest;
  bump it whenever the rule's logic changes.
* ``required_capabilities``. The engine refuses the rule (``unsupported``)
  when the export lacks any of them.
* ``evidence_kinds``. The engine rejects a FAIL result whose evidence is empty
  or cites any other kind.

``evaluate`` returns a ``RuleEvaluation``: the subjects examined to a definite
answer, plus the FAIL and INDETERMINATE results. Rules never call a model.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Iterable, Mapping

from ..bom import Bom, BomLine
from ..capability import Capability
from ..config import ReviewConfig
from ..design import Design
from ..evidence import Evidence, EvidenceKind
from ..independent import ConnectivityReport
from ..pinrecords import PinRecordSet
from ..outcomes import Outcome, Severity, SubjectNote, SubjectResult


@dataclass(frozen=True)
class ReviewInputs:
    design: Design
    boms: tuple[Bom, ...]
    connectivity: ConnectivityReport | None
    config: ReviewConfig
    #: Reviewed pin records, when the run was given any (``pinrecords``). None: no records.
    pin_records: PinRecordSet | None = None


@dataclass
class RuleEvaluation:
    evaluated: set[str] = field(default_factory=set)
    results: list[SubjectResult] = field(default_factory=list)
    #: Rule-level outcome when the rule could not examine anything
    #: (INDETERMINATE or NOT_APPLICABLE), with the reason.
    level_outcome: Outcome | None = None
    reason: str = ""
    notes: list[SubjectNote] = field(default_factory=list)
    verified: dict[str, set[str]] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    exemptions: list[SubjectNote] = field(default_factory=list)
    #: Counts that say what the judged subjects are; see ``RuleRun.coverage``.
    coverage: dict[str, int] = field(default_factory=dict)

    def skip(self, subject: str, reason: str) -> None:
        """Leave a subject unjudged: neither passed nor failed, so it cannot close a finding."""
        self.skipped[subject] = reason
        self.evaluated.discard(subject)

    def exempt(self, subject: str, reason: str) -> None:
        """Skip a subject because the configuration exempts it. Shown in every report."""
        self.skip(subject, reason)
        self.exemptions.append(SubjectNote(subject, reason))

    def fail(
        self,
        subject: str,
        message: str,
        severity: Severity,
        evidence: Iterable[Evidence],
        context: Mapping[str, Any] | None = None,
    ) -> None:
        self.results.append(
            SubjectResult(subject, Outcome.FAIL, message, severity, tuple(evidence), dict(context or {}))
        )

    def indeterminate(
        self,
        subject: str,
        message: str,
        evidence: Iterable[Evidence] = (),
        context: Mapping[str, Any] | None = None,
    ) -> None:
        self.results.append(
            SubjectResult(subject, Outcome.INDETERMINATE, message, None, tuple(evidence), dict(context or {}))
        )

    def lead(
        self,
        subject: str,
        message: str,
        evidence: Iterable[Evidence] = (),
        context: Mapping[str, Any] | None = None,
    ) -> None:
        """Record a review lead: something an engineer has to read, which contradicts no stated requirement.

        It is an INDETERMINATE result. It opens no finding, its subject has not
        passed, and a rule with a lead has not passed.
        """
        self.results.append(
            SubjectResult(subject, Outcome.INDETERMINATE, message, None, tuple(evidence), dict(context or {}), lead=True)
        )

    def verify(self, subject: str, aspects: Iterable[str]) -> None:
        """Record the aspects a passing subject's check positively compared and found in agreement."""
        self.verified.setdefault(subject, set()).update(aspects)

    def note(self, subject: str, message: str, uncompared: Iterable[str] = ()) -> None:
        """Attach a visible note to a subject that passed (what was not compared, and why)."""
        self.notes.append(SubjectNote(subject, message, tuple(uncompared)))

    def set_level(self, outcome: Outcome, reason: str) -> "RuleEvaluation":
        self.level_outcome = outcome
        self.reason = reason
        return self


class Rule(ABC):
    rule_id: ClassVar[str]
    version: ClassVar[str]
    title: ClassVar[str]
    description: ClassVar[str]
    severity: ClassVar[Severity]
    required_capabilities: ClassVar[frozenset[Capability]] = frozenset()
    evidence_kinds: ClassVar[frozenset[EvidenceKind]]
    #: Configuration keys the rule reads. Their values are part of every
    #: finding fingerprint, so a waiver is voided when one changes (A-30).
    config_keys: ClassVar[tuple[str, ...]] = ()

    def applicability(self, inputs: ReviewInputs) -> tuple[Outcome, str] | None:
        """An approved declaration that makes the rule not applicable, checked before capabilities."""
        return None

    @abstractmethod
    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        """Examine the inputs. Must be deterministic."""


# --------------------------------------------------------------------------- evidence helpers


def netlist_evidence(design: Design, location: str, claim: str) -> Evidence:
    return Evidence(EvidenceKind.NETLIST, "design", location, claim, source_revision=design.info.revision)


def bom_evidence(bom: Bom, line: BomLine, claim: str) -> Evidence:
    # A row number moves whenever a line is added above it, so it is shown but not fingerprinted.
    return Evidence(EvidenceKind.BOM, f"bom:{bom.variant}", f"row {line.row}", claim, location_stable=False)


def bom_file_evidence(bom: Bom, claim: str) -> Evidence:
    # A file path changes when the review files are moved; shown but not fingerprinted.
    return Evidence(EvidenceKind.BOM, f"bom:{bom.variant}", bom.source, claim, location_stable=False)


def report_evidence(report: ConnectivityReport, location: str, claim: str) -> Evidence:
    return Evidence(EvidenceKind.CONNECTIVITY_REPORT, "connectivity_report", location, claim)


def config_evidence(config: ReviewConfig, location: str, claim: str) -> Evidence:
    return Evidence(EvidenceKind.CONFIG, "config", location, claim, source_revision=config.sha256()[:12])
