"""Check outcomes and per-rule results.

Every applicable check ends in exactly one of five outcomes. A report may not
say the automated checks passed while any check in scope is indeterminate or
unsupported (see ``engine.decide_label``).

A rule reports two things:

* ``results``: the subjects that FAILED or are INDETERMINATE, each with its
  evidence;
* ``evaluated``: every subject the rule examined to a definite answer. A
  subject that is evaluated and not among the results has passed.

Keeping ``evaluated`` explicit is what lets the findings register tell "the
check passed on this subject" apart from "the subject was never checked"
(Astra A-16): absence of a failure is not, by itself, a pass.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from .evidence import Evidence


class Outcome(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    INDETERMINATE = "indeterminate"  # an input is missing or unconfirmed
    UNSUPPORTED = "unsupported"  # the tool cannot evaluate this case
    NOT_APPLICABLE = "not_applicable"  # nothing in the design falls in scope


class Severity(str, Enum):
    """Consequence scale shared with hw-ds-authoring."""

    HIGH = "high"  # wrong or missed finding on real hardware, damage, safety
    MEDIUM = "medium"  # rework or schedule impact
    LOW = "low"  # nuisance, clarity


SEVERITY_ORDER = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}

#: Separator inside composite subjects such as ``netpair:A <> B``.
PAIR_SEPARATOR = " <> "


@dataclass(frozen=True)
class SubjectResult:
    """A FAIL or INDETERMINATE result for one subject."""

    subject: str
    outcome: Outcome
    message: str
    severity: Severity | None = None
    evidence: tuple[Evidence, ...] = ()
    #: Canonical facts the result rests on. They feed the finding fingerprint,
    #: so a waiver is invalidated when any of them changes. JSON-serialisable.
    context: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.outcome not in (Outcome.FAIL, Outcome.INDETERMINATE):
            raise ValueError(
                f"{self.subject}: a subject result must be FAIL or INDETERMINATE, "
                f"not {self.outcome.value}"
            )
        if self.outcome is Outcome.FAIL and self.severity is None:
            raise ValueError(f"{self.subject}: a FAIL result needs a severity")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "subject": self.subject,
            "outcome": self.outcome.value,
            "message": self.message,
            "evidence": [e.to_dict() for e in self.evidence],
        }
        if self.severity is not None:
            data["severity"] = self.severity.value
        if self.context:
            data["context"] = dict(self.context)
        return data


@dataclass(frozen=True)
class SubjectNote:
    """Information attached to a subject that passed, so the pass is not overstated.

    ``uncompared`` names the aspects the check could not compare (for example
    a voltage stated on one side only). A finding about one of those aspects is
    not closed by such a pass (round 4 deviation 4).
    """

    subject: str
    message: str
    uncompared: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"subject": self.subject, "message": self.message, "uncompared": list(self.uncompared)}


@dataclass(frozen=True)
class RuleRun:
    """The result of running one rule once."""

    rule_id: str
    rule_version: str
    title: str
    outcome: Outcome
    reason: str
    evaluated: frozenset[str]
    results: tuple[SubjectResult, ...]
    #: Hash of the configuration values this rule read; part of every finding fingerprint.
    config_digest: str = ""
    notes: tuple[SubjectNote, ...] = ()
    #: Per passing subject, the aspects the check positively compared and found in agreement
    #: ("nominal", "voltage", "footprint"). A finding closes only when all its outstanding
    #: aspects are in this set (review round 5, A-46).
    verified: Mapping[str, frozenset[str]] = field(default_factory=dict)
    #: Subjects the rule deliberately did not judge, with the reason. A skipped subject is
    #: neither passed nor failed, so it can never close a finding (Fable review, F-1 and F-2).
    skipped: Mapping[str, str] = field(default_factory=dict)
    #: Skips that come from a configuration exemption (an allow-list entry). Shown in every report.
    exemptions: tuple[SubjectNote, ...] = ()

    def uncompared(self, subject: str) -> set[str]:
        """Aspects a passing subject's check could not compare (for display)."""
        return {aspect for note in self.notes if note.subject == subject for aspect in note.uncompared}

    def verified_aspects(self, subject: str) -> frozenset[str]:
        return self.verified.get(subject, frozenset()) if self.subject_passed(subject) else frozenset()

    @property
    def failures(self) -> tuple[SubjectResult, ...]:
        return tuple(r for r in self.results if r.outcome is Outcome.FAIL)

    @property
    def indeterminates(self) -> tuple[SubjectResult, ...]:
        return tuple(r for r in self.results if r.outcome is Outcome.INDETERMINATE)

    def subject_passed(self, subject: str) -> bool:
        """True only if this run examined ``subject`` and it did not fail."""
        if self.outcome in (Outcome.UNSUPPORTED, Outcome.NOT_APPLICABLE):
            return False
        if subject in self.skipped or any(r.subject == subject for r in self.results):
            return False
        return subject_evaluated(subject, self.evaluated)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "rule_version": self.rule_version,
            "title": self.title,
            "outcome": self.outcome.value,
            "reason": self.reason,
            "evaluated_count": len(self.evaluated),
            "results": [r.to_dict() for r in sorted(self.results, key=lambda r: r.subject)],
            "notes": [n.to_dict() for n in sorted(self.notes, key=lambda n: n.subject)],
            "skipped": dict(sorted(self.skipped.items())),
            "exemptions": [n.to_dict() for n in sorted(self.exemptions, key=lambda n: n.subject)],
        }


def subject_evaluated(subject: str, evaluated: frozenset[str]) -> bool:
    """Whether ``subject`` was examined, including composite pair subjects.

    ``netpair:A <> B`` counts as evaluated when both ``net:A`` and ``net:B``
    were evaluated in the same run, which means both nets still exist.
    """
    if subject in evaluated:
        return True
    prefix, _, rest = subject.partition(":")
    if prefix == "netpair" and PAIR_SEPARATOR in rest:
        a, b = rest.split(PAIR_SEPARATOR, 1)
        return f"net:{a}" in evaluated and f"net:{b}" in evaluated
    return False
