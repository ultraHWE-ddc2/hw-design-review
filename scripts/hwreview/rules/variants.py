"""The circuit as built, per assembly variant: R-VAR-001 to R-VAR-003.

The netlist still shows a DNP part as connected. These rules remove each
variant's DNP parts and re-check what is left, so an error that is harmless in
one variant but leaves a net undriven in another is caught.

A part whose fitting state is unknown (unreadable cell, truncated row,
conflicting DNP and Fitted columns, or two BOM lines that disagree) makes every
check that depends on it indeterminate (Astra A-29). A netlist part that a BOM
does not list, with nothing to explain its absence, has unknown fitting too: it
is never taken as fitted (A-54). R-BOM-001 reports the missing row.

Under a ``fitting_from_boms`` declaration (BOMs list fitted parts only) the
fitting state is read from which BOM lists a part: see
``bom.apply_fitting_declaration``. A part absent from a variant's BOM is then
not fitted when the full BOM lists it or the schematic marks it not fitted,
and of unknown fitting otherwise, never assumed fitted.
"""

from __future__ import annotations

from ..bom import Bom
from ..capability import Capability
from ..config import natural_key
from ..evidence import EvidenceKind
from ..outcomes import Outcome, Severity
from ..evidence import Evidence
from .base import ReviewInputs, Rule, RuleEvaluation, bom_evidence, bom_file_evidence, config_evidence, netlist_evidence
from .connectivity import DRIVE_CONFIG_KEYS, build_drive_map, classify, describe_pins


#: Configuration that decides how fitting is read from BOMs with no DNP column.
FITTING_CONFIG_KEYS = ("fitting_from_boms", "non_bom_prefixes")


def _dnp_sets(bom: Bom) -> tuple[set[str], set[str]]:
    """(not fitted, unknown) designators for one variant."""
    state = bom.dnp_state()
    return {r for r, s in state.items() if s is True}, {r for r, s in state.items() if s is None}


def _dnp_line_facts(bom: Bom, refs: list[str]) -> list[str]:
    by_ref = bom.lines_by_refdes()
    known = set(by_ref) | set(bom.absent_not_fitted) | set(bom.absent_unknown)
    return [bom.fitting_fact(r) for r in refs if r in known]  # no row numbers: they move


def _fitting_evidence(bom: Bom, refs: list[str], claim) -> list[Evidence]:
    """BOM evidence for each part's fitting: its row, or the file when the BOM does not list it."""
    by_ref = bom.lines_by_refdes()
    out: list[Evidence] = []
    for ref in refs:
        if ref in by_ref:
            out.append(bom_evidence(bom, by_ref[ref][0], claim(ref)))
        elif ref in bom.absent_not_fitted:
            out.append(bom_file_evidence(bom, f"{ref} not listed: {bom.absent_not_fitted[ref]}"))
    return out


def _no_fitting(bom: Bom) -> str:
    return (f"BOM {bom.variant} carries no DNP information (no DNP or Fitted column, and no fitting_from_boms "
            "declaration)")


class SinglePinAfterDnp(Rule):
    rule_id = "R-VAR-001"
    version = "1.4.0"
    title = "Nets left with one pin once DNP parts are removed"
    description = "Per variant: a net with two or more pins that drops to one fitted pin has lost its other end."
    severity = Severity.HIGH
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.BOM})
    config_keys = FITTING_CONFIG_KEYS

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design = inputs.design
        ev = RuleEvaluation()
        if not inputs.boms:
            return ev.set_level(Outcome.INDETERMINATE, "no BOM supplied")
        for bom in inputs.boms:
            v = bom.variant
            if not bom.dnp_known:
                ev.indeterminate(f"variant:{v}", _no_fitting(bom), [bom_file_evidence(bom, "no DNP column")])
                continue
            dnp, unknown = _dnp_sets(bom)
            by_ref = bom.lines_by_refdes()
            for name in sorted(design.nets):
                net = design.nets[name]
                subject = f"variant:{v}:net:{name}"
                if len(net.nodes) < 2:
                    ev.evaluated.add(subject)
                    continue
                unsure = sorted({n.refdes for n in net.nodes if n.refdes in unknown}, key=natural_key)
                if unsure:
                    ev.indeterminate(subject, f"variant {v}: fitting state unknown for {', '.join(unsure)} on net {name}")
                    continue
                ev.evaluated.add(subject)
                fitted = [n for n in net.nodes if n.refdes not in dnp]
                removed = sorted({n.refdes for n in net.nodes if n.refdes in dnp}, key=natural_key)
                if len(fitted) == 1:
                    pin = design.pin(fitted[0])
                    if pin.no_connect or pin.type == "no_connect":
                        continue
                    ev.fail(
                        subject,
                        f"variant {v}: net {name} is left with only {fitted[0].label} once {', '.join(removed)} "
                        f"{'is' if len(removed) == 1 else 'are'} not fitted",
                        self.severity,
                        [netlist_evidence(design, f"net {name}", ", ".join(n.label for n in net.nodes))]
                        + _fitting_evidence(bom, removed, lambda r: f"{r} not fitted"),
                        {"remaining": fitted[0].label, "removed": removed, "dnp_rows": _dnp_line_facts(bom, removed)},
                    )
        return ev


class DriverLostAfterDnp(Rule):
    rule_id = "R-VAR-002"
    version = "1.10.0"
    title = "Inputs that lose their only source once DNP parts are removed"
    description = (
        "Per variant: a net whose inputs have an established source in the full netlist but not once DNP "
        "parts are removed, for example a reset line whose only pull-up is marked DNP. Parts with unknown "
        "fitting are bounded: the net passes only if it is still driven with every unknown part treated as "
        "not fitted, anywhere on its source path (A-41). A declared supply loses its standing when every "
        "internal source on it is removed. Uses the same drive analysis as R-CONN-002."
    )
    severity = Severity.HIGH
    required_capabilities = frozenset({Capability.PIN_ELECTRICAL_TYPES})
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.BOM})
    config_keys = DRIVE_CONFIG_KEYS + FITTING_CONFIG_KEYS

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config = inputs.design, inputs.config
        ev = RuleEvaluation()
        if not inputs.boms:
            return ev.set_level(Outcome.INDETERMINATE, "no BOM supplied")
        full = build_drive_map(design, config)
        judged = left_to_conn = 0
        for bom in inputs.boms:
            v = bom.variant
            if not bom.dnp_known:
                ev.indeterminate(f"variant:{v}", _no_fitting(bom), [bom_file_evidence(bom, "no DNP column")])
                continue
            dnp, unknown = _dnp_sets(bom)
            # Best case: parts with unknown fitting are fitted.
            optimistic = build_drive_map(design, config, dnp, variant=v)
            # Worst case: parts with unknown fitting removed as sources (their inputs still count).
            pessimistic = build_drive_map(design, config, dnp | unknown, variant=v)
            by_ref = bom.lines_by_refdes()
            for name in sorted(design.nets):
                net = design.nets[name]
                subject = f"variant:{v}:net:{name}"
                in_full = classify(design, full, name)
                if in_full == "no_inputs":
                    ev.evaluated.add(subject)  # no inputs to drive
                    continue
                if in_full != "driven":
                    # Not a pass: the inputs have no established source in any variant. R-CONN-002
                    # reports that; skipping here keeps an open variant finding from closing.
                    ev.skip(subject, f"net {name} has no established source even with every part fitted "
                                     "(judged by R-CONN-002)")
                    left_to_conn += 1
                    continue
                judged += 1
                nodes = optimistic.fitted_nodes[name]  # inputs on unknown parts still count
                best = classify(design, optimistic, name, nodes)
                worst = classify(design, pessimistic, name, nodes)
                if best == "no_inputs" or worst == "driven":
                    ev.evaluated.add(subject)
                    continue
                on_path = optimistic.source_path.get(name, frozenset())
                depends = sorted((on_path & unknown) | {n.refdes for n in net.nodes if n.refdes in unknown},
                                 key=natural_key)
                if best == "driven":
                    ev.indeterminate(
                        subject,
                        f"variant {v}: net {name} is driven only if parts with unknown fitting are fitted: "
                        f"{', '.join(depends) or ', '.join(sorted(unknown, key=natural_key))}",
                        context={"depends_on": depends, "source": optimistic.sourced.get(name, "")},
                    )
                    continue
                if best == "unresolved":
                    ev.indeterminate(
                        subject,
                        f"variant {v}: net {name} has no established source once DNP parts are removed; "
                        + "; ".join(optimistic.unresolved.get(name, ["untyped pins"])),
                        context={"unresolved": optimistic.unresolved.get(name, [])},
                    )
                    continue
                ev.evaluated.add(subject)
                removed = sorted({r for r in full.source_path.get(name, frozenset()) | {n.refdes for n in net.nodes}
                                  if r in dnp}, key=natural_key)
                removed_text = ", ".join(removed) or "parts on its source path"
                ev.fail(
                    subject,
                    f"variant {v}: inputs on net {name} have no source once {removed_text} "
                    f"{'is' if len(removed) == 1 else 'are'} not fitted (was: {full.sourced.get(name, '')})",
                    self.severity,
                    [netlist_evidence(design, f"net {name}", ", ".join(describe_pins(design, nodes)))]
                    + _fitting_evidence(bom, removed, lambda r: f"{r} not fitted"),
                    {"removed": removed, "source_before": full.sourced.get(name, ""),
                     "source_path_before": sorted(full.source_path.get(name, frozenset()), key=natural_key),
                     "remaining": describe_pins(design, nodes), "dnp_rows": _dnp_line_facts(bom, removed)},
                )
        if judged == 0 and left_to_conn:
            # Every net with inputs was left to R-CONN-002, so nothing was verified here. Counting the
            # nets that have no inputs as a pass would label the rule "pass" having judged nothing.
            ev.set_level(Outcome.INDETERMINATE,
                         f"no net with inputs could be judged: {left_to_conn} net-and-variant case(s) have no established "
                         "source even with every part fitted (see R-CONN-002); declare the supply rails and sources")
        elif left_to_conn:
            # A pass here covers the judged cases only; say how many were not judged.
            ev.reason = (f"partial coverage: {judged} net-and-variant case(s) with inputs judged; {left_to_conn} left "
                         "unjudged because the net has no established source even with every part fitted (see R-CONN-002)")
        return ev


class OptionGroupFitting(Rule):
    rule_id = "R-VAR-003"
    version = "1.4.0"
    title = "Option groups fitted as declared"
    description = (
        "Option groups from the configuration (for example two 0-ohm links that select one of two rails) "
        "must be fitted per their rule in every variant. Groups not declared means indeterminate; an empty "
        "list means the design has none."
    )
    severity = Severity.HIGH
    evidence_kinds = frozenset({EvidenceKind.BOM, EvidenceKind.CONFIG})
    config_keys = ("option_groups",) + FITTING_CONFIG_KEYS

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        config = inputs.config
        ev = RuleEvaluation()
        if config.option_groups is None:
            return ev.set_level(
                Outcome.INDETERMINATE, "option_groups not declared in the configuration; declare [] if the design has none"
            )
        if not config.option_groups:
            return ev.set_level(Outcome.NOT_APPLICABLE, "the configuration declares no option groups")
        if not inputs.boms:
            return ev.set_level(Outcome.INDETERMINATE, "no BOM supplied")
        for bom in inputs.boms:
            v = bom.variant
            state = bom.dnp_state()
            by_ref = bom.lines_by_refdes()
            for group in config.option_groups:
                subject = f"variant:{v}:group:{group.name}"
                missing = [m for m in group.members if m not in state]
                unknown = [m for m in group.members if m in state and state[m] is None]
                if missing or unknown:
                    why = (f"not on the BOM: {', '.join(missing)}" if missing else "") + (
                        f"{'; ' if missing else ''}fitting state unknown: {', '.join(unknown)}" if unknown else ""
                    )
                    ev.indeterminate(subject, f"variant {v}, option group {group.name}: {why}")
                    continue
                ev.evaluated.add(subject)
                fitted = [m for m in group.members if state[m] is False]
                ok = len(fitted) == 1 if group.rule == "exactly_one" else len(fitted) <= 1
                if ok:
                    continue
                ev.fail(
                    subject,
                    f"variant {v}, option group {group.name} ({group.rule.replace('_', ' ')}): "
                    f"{len(fitted)} fitted ({', '.join(fitted) or 'none'})",
                    self.severity,
                    [config_evidence(config, f"option_groups.{group.name}", f"{group.rule}: {', '.join(group.members)}")]
                    + _fitting_evidence(bom, list(group.members),
                                        lambda m: f"{m} {'fitted' if m in fitted else 'not fitted'}"),
                    {"fitted": fitted, "rule": group.rule, "members": list(group.members),
                     "dnp_rows": _dnp_line_facts(bom, list(group.members))},
                )
        return ev
