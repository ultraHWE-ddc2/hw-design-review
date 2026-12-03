"""Run the frozen rule list and decide the report label.

``evaluate_rule`` enforces three things no rule can bypass:

0. the engineer's ``fitting_from_boms`` declaration, when there is one, is
   applied to the BOMs before any rule sees them (``resolve_fitting``);
1. a rule whose required capabilities the export lacks is refused
   (``unsupported``) without running;
2. every FAIL result carries evidence, and only of the kinds the rule
   declares; a rule that breaks this is a bug, so it raises;
3. the rule outcome is aggregated the same way for every rule.

``decide_label`` never says the review passed. At best it says the automated
checks passed, and only when no check in scope is failed, indeterminate or
unsupported and the inputs trace to the released baseline.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable

from .bom import apply_fitting_declaration, mark_unlisted_parts
from .config import refdes_prefix
from .findings import Register
from .outcomes import Outcome, RuleRun
from .rules import Rule
from .rules.base import ReviewInputs


class RuleContractError(RuntimeError):
    """A rule returned results that break the evidence contract."""


def resolve_fitting(inputs: ReviewInputs) -> ReviewInputs:
    """Establish each BOM's fitting state for every expected part, before the rules run.

    Applies the ``fitting_from_boms`` declaration, if any, then marks every
    netlist part a BOM does not list as of unknown fitting.

    Parts whose prefix is in ``non_bom_prefixes`` are not expected on a BOM and
    are left out: their fitting is not read from the BOMs. Applying it twice
    changes nothing, so a caller may resolve once and pass the result on.
    """
    if not inputs.boms:
        return inputs
    declaration = inputs.config.fitting_from_boms
    expected = {ref: comp.dnp for ref, comp in inputs.design.components.items()
                if refdes_prefix(ref) not in inputs.config.non_bom_prefixes}
    boms = inputs.boms
    if declaration is not None:
        boms = apply_fitting_declaration(boms, declaration.full_bom, expected)
    # With or without the declaration: a part a BOM does not list, with nothing to explain it, has
    # unknown fitting in that variant. It is never taken as fitted (A-54).
    boms = mark_unlisted_parts(boms, expected)
    return ReviewInputs(inputs.design, boms, inputs.connectivity, inputs.config)


def evaluate_rule(rule: Rule, inputs: ReviewInputs) -> RuleRun:
    inputs = resolve_fitting(inputs)
    digest = inputs.config.digest_of(rule.config_keys) if rule.config_keys else ""
    declared = rule.applicability(inputs)
    if declared is not None:
        outcome, reason = declared
        return RuleRun(rule.rule_id, rule.version, rule.title, outcome, reason, frozenset(), (), digest)
    missing = inputs.design.capabilities.missing(rule.required_capabilities)
    if missing:
        notes = "; ".join(f"{c.value}: {inputs.design.capabilities.notes.get(c, '')}".rstrip(": ") for c in missing)
        return RuleRun(
            rule.rule_id, rule.version, rule.title, Outcome.UNSUPPORTED,
            f"the design export lacks {', '.join(c.value for c in missing)} ({notes})",
            frozenset(), (), digest,
        )
    ev = rule.evaluate(inputs)
    for result in ev.results:
        if result.outcome is Outcome.FAIL:
            if not result.evidence:
                raise RuleContractError(f"{rule.rule_id}: FAIL on {result.subject} carries no evidence")
            bad = {e.kind for e in result.evidence} - rule.evidence_kinds
            if bad:
                raise RuleContractError(
                    f"{rule.rule_id}: FAIL on {result.subject} cites undeclared evidence {sorted(k.value for k in bad)}"
                )
    results = tuple(sorted(ev.results, key=lambda r: (r.subject, r.outcome.value)))
    if any(r.outcome is Outcome.FAIL for r in results):
        outcome = Outcome.FAIL
    elif any(r.outcome is Outcome.INDETERMINATE for r in results):
        outcome = Outcome.INDETERMINATE
    elif ev.level_outcome is not None:
        outcome = ev.level_outcome
    elif ev.evaluated:
        outcome = Outcome.PASS
    else:
        outcome = Outcome.NOT_APPLICABLE
    reason = ev.reason
    if outcome is Outcome.NOT_APPLICABLE and not reason:
        reason = "nothing in the design falls in this rule's scope"
    if outcome is Outcome.FAIL and ev.level_outcome is Outcome.INDETERMINATE:
        reason = f"also incomplete: {ev.reason}"
    notes = tuple(sorted((n for n in ev.notes if n.subject in ev.evaluated), key=lambda n: n.subject))
    verified = {s: frozenset(a) for s, a in sorted(ev.verified.items()) if s in ev.evaluated}
    return RuleRun(rule.rule_id, rule.version, rule.title, outcome, reason, frozenset(ev.evaluated), results, digest,
                   notes, verified, dict(sorted(ev.skipped.items())),
                   tuple(sorted(ev.exemptions, key=lambda n: n.subject)))


def run_rules(inputs: ReviewInputs, rules: Iterable[Rule]) -> list[RuleRun]:
    return [evaluate_rule(rule, inputs) for rule in rules]


class Label(str, Enum):
    PASSED = "AUTOMATED CHECKS PASSED"
    PASSED_WITH_ACCEPTED = "AUTOMATED CHECKS PASSED WITH ACCEPTED FINDINGS"
    FAILED = "AUTOMATED CHECKS FAILED"
    INCOMPLETE = "AUTOMATED CHECKS INCOMPLETE"


@dataclass(frozen=True)
class LabelDecision:
    label: Label
    reasons: tuple[str, ...]


def decide_label(runs: list[RuleRun], register: Register, baseline_traced: bool) -> LabelDecision:
    reasons: list[str] = []
    blocking = [f for f in register.findings.values() if f.is_blocking]
    accepted = [f for f in register.findings.values() if f.is_waived]
    incomplete = [r for r in runs if r.outcome in (Outcome.INDETERMINATE, Outcome.UNSUPPORTED) or r.indeterminates]
    if blocking:
        reasons.append(f"{len(blocking)} open finding(s) without an accepted decision")
    if incomplete:
        reasons.append("incomplete checks: " + ", ".join(f"{r.rule_id} ({r.outcome.value})" for r in incomplete))
    if not baseline_traced:
        reasons.append("inputs are not traced to a released baseline")
    if blocking:
        return LabelDecision(Label.FAILED, tuple(reasons))
    if incomplete or not baseline_traced:
        return LabelDecision(Label.INCOMPLETE, tuple(reasons))
    if accepted:
        return LabelDecision(Label.PASSED_WITH_ACCEPTED, (f"{len(accepted)} accepted finding(s), listed in the report",))
    return LabelDecision(Label.PASSED, ())
