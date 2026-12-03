"""R-VAL-001: validate the parser's connectivity against an independent report.

Compares which pins share a net, not what the nets are called: two exports
of one design may name nets differently (hierarchical prefixes, generated
names) but must group pins identically. The check reports:

* pins present in one source and absent from the other (FAIL);
* pins the report lists on two nets (INDETERMINATE);
* typed-design nets whose pins the report spreads over several nets (the
  parser merged nets), and report nets whose pins the typed design spreads
  over several nets (the parser split a net).

A net's grouping is judged only when every one of its pins is present, once,
in both sources. A net with a missing or conflicting pin is indeterminate, so
dropping a disagreeing pin can never make the net look verified (Astra A-32).
Without a report the rule is indeterminate.
"""

from __future__ import annotations

from ..evidence import EvidenceKind
from ..outcomes import Outcome, Severity
from .base import ReviewInputs, Rule, RuleEvaluation, netlist_evidence, report_evidence


def _pins(labels) -> str:
    items = sorted(f"{r}.{p}" for r, p in labels)
    return ", ".join(items[:8]) + (f" (+{len(items) - 8} more)" if len(items) > 8 else "")


class ParserConnectivityValidation(Rule):
    rule_id = "R-VAL-001"
    version = "1.2.0"
    title = "Parser connectivity matches an independent ECAD connectivity report"
    description = (
        "Hierarchy-qualified pin-to-net membership in the typed design must match an independently "
        "generated ECAD connectivity report. A net is judged only when all its pins appear once in both "
        "sources. Without a report the rule is indeterminate."
    )
    severity = Severity.HIGH
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.CONNECTIVITY_REPORT})
    config_keys = ("report_ignore_net_regex",)

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, report = inputs.design, inputs.connectivity
        ev = RuleEvaluation()
        if report is None:
            return ev.set_level(Outcome.INDETERMINATE, "no independent connectivity report supplied")

        dmap = design.net_of_pin
        rmap = report.net_of_pin
        conflicted = report.conflicted
        unsure = (set(dmap) ^ set(rmap)) | set(conflicted)  # pins whose membership cannot be compared

        for key in sorted(set(dmap) | set(rmap) | set(conflicted)):
            subject = f"pin:{key[0]}.{key[1]}"
            if key in conflicted:
                ev.indeterminate(subject, f"pin {key[0]}.{key[1]} is listed on more than one net in the report")
                continue
            ev.evaluated.add(subject)
            if key in dmap and key not in rmap:
                ev.fail(
                    subject,
                    f"pin {key[0]}.{key[1]} is on net {dmap[key]!r} in the typed design but on no net in the report",
                    self.severity,
                    [netlist_evidence(design, f"net {dmap[key]}", f"includes {key[0]}.{key[1]}"),
                     report_evidence(report, "pin list", f"{key[0]}.{key[1]} not listed")],
                    {"design_net": dmap[key]},
                )
            elif key in rmap and key not in dmap:
                ev.fail(
                    subject,
                    f"pin {key[0]}.{key[1]} is on net {rmap[key]!r} in the report but on no net in the typed design",
                    self.severity,
                    [report_evidence(report, f"net {rmap[key]}", f"includes {key[0]}.{key[1]}"),
                     netlist_evidence(design, f"component {key[0]}", f"pin {key[1]} on no net")],
                    {"report_net": rmap[key]},
                )

        design_groups: dict[str, set[tuple[str, str]]] = {name: set() for name in design.nets}
        for key, name in dmap.items():
            design_groups[name].add(key)
        report_groups = {name: set(pins) for name, pins in report.nets.items()}

        for dnet in sorted(design_groups):
            subject = f"net:{dnet}"
            pins = design_groups[dnet]
            gaps = pins & unsure
            if gaps:
                ev.indeterminate(
                    subject,
                    f"net {dnet!r}: grouping not compared; pins missing from or conflicting in the report: {_pins(gaps)}",
                )
                continue
            ev.evaluated.add(subject)
            rnets = sorted({rmap[k] for k in pins})
            if len(rnets) > 1:
                ev.fail(
                    subject,
                    f"typed-design net {dnet!r} joins pins the report keeps on separate nets: {', '.join(rnets)}",
                    self.severity,
                    [netlist_evidence(design, f"net {dnet}", _pins(pins))]
                    + [report_evidence(report, f"net {r}", _pins(report_groups[r] & pins)) for r in rnets],
                    {"report_nets": rnets, "pins": sorted(f"{r}.{p}" for r, p in pins)},
                )

        for rnet in sorted(report_groups):
            subject = f"reportnet:{rnet}"
            pins = report_groups[rnet]
            gaps = pins & unsure
            if gaps:
                ev.indeterminate(
                    subject,
                    f"report net {rnet!r}: grouping not compared; pins missing from the typed design or conflicting: "
                    f"{_pins(gaps)}",
                )
                continue
            ev.evaluated.add(subject)
            dnets = sorted({dmap[k] for k in pins})
            if len(dnets) > 1:
                ev.fail(
                    subject,
                    f"report net {rnet!r} is split across typed-design nets: {', '.join(dnets)}",
                    self.severity,
                    [report_evidence(report, f"net {rnet}", _pins(pins))]
                    + [netlist_evidence(design, f"net {d}", _pins(design_groups[d] & pins)) for d in dnets],
                    {"design_nets": dnets, "pins": sorted(f"{r}.{p}" for r, p in pins)},
                )
        for row, problem in report.issues:
            if "also listed on net" not in problem:
                ev.indeterminate(f"report:row:{row}", f"connectivity report row {row}: {problem}")
        return ev
