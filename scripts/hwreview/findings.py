"""Findings register: disposition and lifecycle, kept separate.

* **Disposition** is a person's decision: fix, accept with rationale (a waiver),
  or false positive. Accept and false positive need an approver and a rationale.
* **Lifecycle** is what the evidence shows: open, verified closed, or reopened.

Closing rules (Astra A-16):

* A finding closes only when **the same rule runs again, examines the same
  subject, and it passes**. A finding that merely stops appearing because its
  rule did not run, its inputs went missing, or its subject no longer exists
  stays open, with a note saying why it was not re-verified.
* Otherwise an approver can close it by **recorded determination** that the
  original condition no longer applies (for example a net that was renamed).

Waivers and false-positive decisions are bound to the finding's fingerprint,
a hash of the rule, rule version, subject and the facts the result rested on.
If the same finding comes back with a different fingerprint, the decision is
void and the finding reopens. Accepted findings stay visible in every report.

The register is a JSON file kept next to the design's review records.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Iterable

from .jsonio import loads as strict_loads
from . import SCHEMA_REGISTER
from .outcomes import RuleRun, Severity, SubjectResult


class Lifecycle(str, Enum):
    OPEN = "open"
    VERIFIED_CLOSED = "verified_closed"
    REOPENED = "reopened"


class Disposition(str, Enum):
    UNDECIDED = "undecided"
    FIX = "fix"
    ACCEPT = "accept"  # waiver: the condition is real and accepted with rationale
    FALSE_POSITIVE = "false_positive"


class RegisterError(ValueError):
    pass


@dataclass
class Decision:
    disposition: Disposition
    by: str  # the approver's name as given; not an authenticated identity
    rationale: str
    at: str
    fingerprint: str  # the finding fingerprint the decision was made against
    reference: str = ""  # where the approval is recorded: email, ticket, review minutes

    def to_dict(self) -> dict[str, Any]:
        return {
            "disposition": self.disposition.value,
            "by": self.by,
            "rationale": self.rationale,
            "at": self.at,
            "fingerprint": self.fingerprint,
            "reference": self.reference,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Decision":
        return cls(Disposition(d["disposition"]), d["by"], d["rationale"], d["at"], d["fingerprint"],
                   d.get("reference", ""))


@dataclass
class Finding:
    finding_id: str
    rule_id: str
    subject: str
    severity: Severity
    message: str
    fingerprint: str
    evidence: list[dict[str, Any]]
    first_seen: str
    last_seen: str
    lifecycle: Lifecycle = Lifecycle.OPEN
    decision: Decision | None = None
    not_reverified: str = ""  # why the last run could not confirm or clear it
    #: Aspects this finding is about that have failed and not yet been positively verified
    #: ("voltage", "nominal"). They accumulate across runs and are never overwritten by a later
    #: mismatch; the finding closes only when a passing run verifies every one (A-46).
    obligations: list[str] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)
    #: What stands behind the evidence a draft rule used, when the rule says ("approved pin
    #: record", "DRAFT pin record"). Shown beside the severity: how serious a finding is and how
    #: far its evidence has been approved are separate things (round 14).
    evidence_status: str = ""

    @property
    def is_open(self) -> bool:
        return self.lifecycle in (Lifecycle.OPEN, Lifecycle.REOPENED)

    @property
    def is_waived(self) -> bool:
        return self.is_open and self.decision is not None and self.decision.disposition in (
            Disposition.ACCEPT,
            Disposition.FALSE_POSITIVE,
        )

    @property
    def is_blocking(self) -> bool:
        return self.is_open and not self.is_waived

    def to_dict(self) -> dict[str, Any]:
        return {
            "finding_id": self.finding_id,
            "rule_id": self.rule_id,
            "subject": self.subject,
            "severity": self.severity.value,
            "message": self.message,
            "fingerprint": self.fingerprint,
            "evidence": self.evidence,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "lifecycle": self.lifecycle.value,
            "decision": self.decision.to_dict() if self.decision else None,
            "not_reverified": self.not_reverified,
            "obligations": list(self.obligations),
            "history": self.history,
            "evidence_status": self.evidence_status,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Finding":
        return cls(
            finding_id=d["finding_id"],
            rule_id=d["rule_id"],
            subject=d["subject"],
            severity=Severity(d["severity"]),
            message=d["message"],
            fingerprint=d["fingerprint"],
            evidence=d.get("evidence", []),
            first_seen=d["first_seen"],
            last_seen=d["last_seen"],
            lifecycle=Lifecycle(d["lifecycle"]),
            decision=Decision.from_dict(d["decision"]) if d.get("decision") else None,
            not_reverified=d.get("not_reverified", ""),
            obligations=list(d.get("obligations", [d["aspect"]] if d.get("aspect") else [])),
            history=d.get("history", []),
            evidence_status=d.get("evidence_status", ""),
        )


def fingerprint(rule_id: str, rule_version: str, result: SubjectResult, config_digest: str = "") -> str:
    """Hash of everything a decision on this finding rests on (Astra A-30).

    Rule and version, subject, the rule's context facts, every piece of
    evidence (kind, source, stable location, claim) and the configuration
    values the rule read. Left out on purpose, because they change without
    the facts changing: evidence source revisions, BOM row numbers and file
    paths. A new revision, an unrelated BOM line or a moved folder keeps the
    decision.
    """
    evidence = sorted(e.fingerprint_key() for e in result.evidence)
    basis = json.dumps(
        {"rule": rule_id, "version": rule_version, "subject": result.subject, "context": result.context,
         "evidence": evidence, "config": config_digest},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


@dataclass
class RegisterUpdate:
    opened: list[str] = field(default_factory=list)
    reopened: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    waivers_invalidated: list[str] = field(default_factory=list)
    not_reverified: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, list[str]]:
        return {k: sorted(v) for k, v in self.__dict__.items()}


@dataclass
class Register:
    design_name: str
    findings: dict[str, Finding] = field(default_factory=dict)  # finding_id -> finding
    next_number: int = 1

    # ----------------------------------------------------------------- persistence

    @classmethod
    def load(cls, path: str | Path, design_name: str) -> "Register":
        p = Path(path)
        if not p.exists():
            return cls(design_name)
        try:
            data = strict_loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RegisterError(f"{path}: cannot read the findings register: {exc}") from exc
        if not isinstance(data, dict) or data.get("schema") != SCHEMA_REGISTER:
            raise RegisterError(f"{path}: not a findings register ({data.get('schema')!r})")
        if data.get("design_name") != design_name:
            raise RegisterError(
                f"{path}: register belongs to design {data.get('design_name')!r}, not {design_name!r}"
            )
        reg = cls(design_name, next_number=int(data.get("next_number", 1)))
        for item in data.get("findings", []):
            f = Finding.from_dict(item)
            reg.findings[f.finding_id] = f
        return reg

    def save(self, path: str | Path) -> None:
        data = {
            "schema": SCHEMA_REGISTER,
            "design_name": self.design_name,
            "next_number": self.next_number,
            "findings": [self.findings[k].to_dict() for k in sorted(self.findings)],
        }
        # Write to a temporary file and swap it in, so an interrupted save never leaves half a register.
        target = Path(path)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, target)

    # ----------------------------------------------------------------- queries

    def by_key(self) -> dict[tuple[str, str], Finding]:
        return {(f.rule_id, f.subject): f for f in self.findings.values()}

    def get(self, finding_id: str) -> Finding:
        try:
            return self.findings[finding_id]
        except KeyError:
            raise RegisterError(f"no finding {finding_id}") from None

    # ----------------------------------------------------------------- updates

    def apply_runs(self, runs: Iterable[RuleRun], run_ref: str, at: str) -> RegisterUpdate:
        """Fold one review run into the register."""
        update = RegisterUpdate()
        index = self.by_key()
        for run in runs:
            failing = {r.subject: r for r in run.failures}
            for subject, result in sorted(failing.items()):
                fp = fingerprint(run.rule_id, run.rule_version, result, run.config_digest)
                existing = index.get((run.rule_id, subject))
                if existing is None:
                    finding = self._new(run, result, fp, run_ref)
                    index[(run.rule_id, subject)] = finding
                    update.opened.append(finding.finding_id)
                    continue
                self._refresh(existing, run, result, fp, run_ref, at, update)
            for (rule_id, subject), finding in sorted(index.items()):
                if rule_id != run.rule_id or subject in failing or not finding.is_open:
                    continue
                outstanding = sorted(set(finding.obligations) - run.verified_aspects(subject))
                if run.subject_passed(subject) and outstanding:
                    finding.not_reverified = (
                        f"{run.rule_id} passed this subject but did not compare {', '.join(outstanding)}, which "
                        "this finding is about; the fix is not confirmed"
                    )
                    update.not_reverified.append(finding.finding_id)
                elif run.subject_passed(subject):
                    finding.lifecycle = Lifecycle.VERIFIED_CLOSED
                    finding.not_reverified = ""
                    finding.history.append(
                        {"at": at, "run": run_ref, "event": "verified_closed", "detail": "same rule passed on this subject"}
                    )
                    update.closed.append(finding.finding_id)
                else:
                    finding.not_reverified = self._why_not_reverified(run, subject)
                    update.not_reverified.append(finding.finding_id)
        return update

    def decide(self, finding_id: str, disposition: Disposition, by: str, rationale: str, at: str,
               reference: str = "") -> Finding:
        """Record a person's disposition. Waivers need an approver and a rationale."""
        finding = self.get(finding_id)
        if not by.strip():
            raise RegisterError("a decision needs the name of the person making it")
        if disposition in (Disposition.ACCEPT, Disposition.FALSE_POSITIVE) and not rationale.strip():
            raise RegisterError(f"{disposition.value} needs a rationale")
        if not finding.is_open:
            raise RegisterError(f"{finding_id} is {finding.lifecycle.value}; decisions apply to open findings")
        if finding.decision is not None:
            finding.history.append({"at": at, "event": "decision_replaced", "previous": finding.decision.to_dict()})
        finding.decision = Decision(disposition, by.strip(), rationale.strip(), at, finding.fingerprint, reference.strip())
        finding.history.append({"at": at, "event": "decision", "decision": finding.decision.to_dict()})
        return finding

    def close_by_determination(self, finding_id: str, by: str, rationale: str, at: str, reference: str = "") -> Finding:
        """An approver records that the original condition no longer applies."""
        finding = self.get(finding_id)
        if not by.strip() or not rationale.strip():
            raise RegisterError("a determination needs an approver and a rationale")
        if not finding.is_open:
            raise RegisterError(f"{finding_id} is already {finding.lifecycle.value}")
        finding.lifecycle = Lifecycle.VERIFIED_CLOSED
        finding.not_reverified = ""
        finding.history.append(
            {"at": at, "event": "closed_by_determination", "by": by.strip(), "rationale": rationale.strip(),
             "reference": reference.strip()}
        )
        return finding

    # ----------------------------------------------------------------- internals

    def _new(self, run: RuleRun, result: SubjectResult, fp: str, run_ref: str) -> Finding:
        finding_id = f"F-{self.next_number:03d}"
        self.next_number += 1
        assert result.severity is not None
        finding = Finding(
            finding_id=finding_id,
            rule_id=run.rule_id,
            subject=result.subject,
            severity=result.severity,
            message=result.message,
            fingerprint=fp,
            evidence=[e.to_dict() for e in result.evidence],
            obligations=[result.context["aspect"]] if result.context.get("aspect") else [],
            first_seen=run_ref,
            last_seen=run_ref,
            history=[{"run": run_ref, "event": "opened"}],
            evidence_status=str(result.context.get("evidence_status", "")),
        )
        self.findings[finding_id] = finding
        return finding

    def _refresh(
        self, finding: Finding, run: RuleRun, result: SubjectResult, fp: str, run_ref: str, at: str, update: RegisterUpdate
    ) -> None:
        if finding.lifecycle is Lifecycle.VERIFIED_CLOSED:
            finding.lifecycle = Lifecycle.REOPENED
            finding.decision = None
            finding.obligations = []  # a closed finding's obligations were all verified; start afresh
            finding.history.append({"at": at, "run": run_ref, "event": "reopened", "detail": "condition is back"})
            update.reopened.append(finding.finding_id)
        elif finding.is_waived and finding.decision is not None and finding.decision.fingerprint != fp:
            finding.history.append(
                {"at": at, "run": run_ref, "event": "decision_invalidated", "previous": finding.decision.to_dict(),
                 "detail": "the facts behind the finding changed"}
            )
            finding.decision = None
            finding.lifecycle = Lifecycle.REOPENED
            update.waivers_invalidated.append(finding.finding_id)
        finding.fingerprint = fp
        assert result.severity is not None
        finding.severity = result.severity
        finding.message = result.message
        aspect = result.context.get("aspect")
        if aspect and aspect not in finding.obligations:  # accumulate; never overwrite an unresolved obligation
            finding.obligations.append(aspect)
        finding.evidence = [e.to_dict() for e in result.evidence]
        finding.evidence_status = str(result.context.get("evidence_status", ""))
        finding.last_seen = run_ref
        finding.not_reverified = ""

    @staticmethod
    def _why_not_reverified(run: RuleRun, subject: str) -> str:
        if run.outcome.value in ("unsupported", "not_applicable"):
            return f"{run.rule_id} was {run.outcome.value} in the last run: {run.reason}"
        if any(r.subject == subject for r in run.indeterminates):
            return f"{run.rule_id} was indeterminate for this subject in the last run"
        if subject in run.skipped:
            return (f"{run.rule_id} did not judge this subject in the last run: {run.skipped[subject]}; "
                    "close it by a recorded decision or determination")
        if not run.evaluated and run.reason:
            return f"{run.rule_id} examined nothing in the last run: {run.reason}"
        return (
            "the last run did not examine this subject (it no longer exists, or its inputs were not "
            "supplied), so the fix is not confirmed; close it by recorded determination if the "
            "condition no longer applies"
        )
