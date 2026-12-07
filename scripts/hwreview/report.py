"""Review report: JSON for tools, Markdown for people.

The Markdown report states, in this order: the label and why; what the run
used (manifest); every rule's outcome; open findings, most severe first;
accepted findings (always visible); findings the run could not re-verify;
incomplete checks with their reasons; and what this tool does not check, with
who covers it. Nothing here interprets results: it only lays them out.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .capability import CapabilityReport
from .coverage import CoverageRow, not_built
from .engine import LabelDecision
from .findings import Register, RegisterUpdate
from .manifest import RunManifest
from .outcomes import SEVERITY_ORDER, Outcome, RuleRun
from .rules import RULES_1A, RULES_1B


@dataclass(frozen=True)
class ReviewResult:
    manifest: RunManifest
    runs: tuple[RuleRun, ...]
    label: LabelDecision
    update: RegisterUpdate
    register: Register
    coverage: tuple[CoverageRow, ...] = ()
    load_notes: tuple[str, ...] = ()
    capabilities: CapabilityReport | None = None
    #: The engineering declarations the run used (``ReviewConfig.to_canonical_dict()``).
    declarations: Mapping[str, Any] | None = None


def to_json(result: ReviewResult) -> dict[str, Any]:
    return {
        "label": result.label.label.value,
        "label_reasons": list(result.label.reasons),
        "manifest": result.manifest.to_dict(),
        "design_capabilities": result.capabilities.to_dict() if result.capabilities else None,
        "declarations": dict(result.declarations) if result.declarations is not None else None,
        "layers": layer_outcomes(result),
        "rules": [r.to_dict() for r in result.runs],
        "register_update": result.update.to_dict(),
        "findings": [result.register.findings[k].to_dict() for k in sorted(result.register.findings)],
        "not_checked_by_this_tool": [r.__dict__ for r in not_built(list(result.coverage))],
        "load_notes": list(result.load_notes),
    }


def results_fingerprint(result: ReviewResult) -> dict[str, Any]:
    """The run's results without timestamps, for reproducibility checks."""
    return {"content_id": result.manifest.content_id, "rules": [r.to_dict() for r in result.runs]}


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _declarations(decl: Mapping[str, Any], add) -> None:
    """The engineering declarations a result rests on, in readable form.

    A configuration hash proves which file was used; it does not let a reviewer
    judge the assumptions behind a pass. Every declaration is listed here.
    """
    add("## Declarations this result rests on")
    add("")
    add("Stated by the engineer in the review configuration; the tool takes them as given.")
    add("")
    rails = decl.get("supply_nets") or []
    add(f"**Supply rails ({len(rails)})**")
    add("")
    if rails:
        add("| Rail | Powered by | Input rails | Variants | Reason |")
        add("| --- | --- | --- | --- | --- |")
        for r in rails:
            by = "external supply" if r["external"] else ", ".join(r["sources"])
            if r["external"]:
                inputs = "n/a"
            elif r["supplied_from"] is None:
                inputs = "read from the source's supply pins"
            else:
                inputs = ", ".join(r["supplied_from"]) or "none (declared)"
            variants = "all" if r["variants"] is None else ", ".join(r["variants"])
            add(f"| {_cell(r['net'])} | {_cell(by)} | {_cell(inputs)} | {_cell(variants)} | {_cell(r['reason'])} |")
    else:
        add("None declared.")
    add("")
    sources = decl.get("declared_sources") or []
    add(f"**Declared sources ({len(sources)})**")
    add("")
    if sources:
        add("| Source | Depends on | Reason |")
        add("| --- | --- | --- |")
        for s in sources:
            what = f"pin {s['refdes']}.{s['pin']}" if s["kind"] == "pin" else f"net {s['net']}"
            add(f"| {_cell(what)} | {_cell(', '.join(s['depends_on']) or 'nothing (unconditional)')} | {_cell(s['reason'])} |")
    else:
        add("None declared.")
    add("")
    groups = decl.get("option_groups")
    if groups is None:
        add("**Option groups:** not declared (R-VAR-003 is indeterminate).")
    elif not groups:
        add("**Option groups:** declared as none.")
    else:
        add("**Option groups:** " + "; ".join(
            f"{g['name']} ({g['rule'].replace('_', ' ')}: {', '.join(g['members'])})" for g in groups) + ".")
    add("")
    allow = decl.get("net_name_allowlist") or []
    add("**Net-name allow-list:** " + ("; ".join(
        f"{' / '.join(p['nets'])} ({p['reason']}; approved by {p['approved_by']})" for p in allow) if allow else "empty") + ".")
    add("")
    authority = decl.get("schematic_dnp_authority")
    if authority == "variants_only":
        add(f"**Fitting authority:** variants only (approved by {decl.get('schematic_dnp_authority_approved_by')}).")
    else:
        add(f"**Fitting authority:** schematic DNP attribute; variant it describes: "
            f"{decl.get('schematic_dnp_variant') or 'the only BOM supplied'}.")
    add("")
    volts = decl.get("rail_voltages")
    if volts:
        add(f"**Rail voltages ({len(volts['rails'])}), declared by {_cell(volts['declared_by'])}:** " + "; ".join(
            f"{_cell(r['net'])} {r['min_v']:g} to {r['max_v']:g} V" for r in volts["rails"]) + ".")
    else:
        add("**Rail voltages:** not declared (R-DER-001 and R-I2C-001 are indeterminate).")
    add("")
    policy = decl.get("derating_policy")
    if policy:
        add(f"**Derating policy:** capacitor voltage at most {policy['capacitor_voltage_ratio_max']:.0%} of rating "
            f"({_cell(policy['reference'])}; declared by {_cell(policy['declared_by'])}).")
    else:
        add("**Derating policy:** not declared (R-DER-001 is indeterminate).")
    add("")
    buses = decl.get("i2c_buses")
    if buses is None:
        add("**I2C buses:** not declared (R-I2C-001 is indeterminate).")
    elif not buses["buses"]:
        add(f"**I2C buses:** declared as none by {_cell(buses['declared_by'])}.")
    else:
        add(f"**I2C buses, declared by {_cell(buses['declared_by'])}:** " + "; ".join(
            f"{_cell(b['name'])} ({b['mode'].replace('_', ' ')} mode, "
            f"{'capacitance not declared' if b['capacitance_pf'] is None else str(b['capacitance_pf']) + ' pF'}; "
            f"SCL {', '.join(b['scl'])}; SDA {', '.join(b['sda'])})" for b in buses["buses"]) + ".")
    add("")
    fitting = decl.get("fitting_from_boms")
    if fitting:
        add(f"**Fitting read from the BOMs:** the BOMs list fitted parts only, and {_cell(fitting['full_bom'])} is the "
            f"design with no variation applied. A part absent from a BOM is read as not fitted when "
            f"{_cell(fitting['full_bom'])} lists it or the schematic marks it not fitted; otherwise its fitting is "
            f"unknown. Declared by {_cell(fitting['declared_by'])}: {_cell(fitting['reason'])}. The parts read as "
            "not fitted are listed in the notes under Inputs; check that list.")
    else:
        add("**Fitting read from the BOMs:** not declared. A BOM states fitting only through a DNP or Fitted column.")
    add("")
    add(f"**Part classes:** resistors {', '.join(decl.get('resistor_prefixes', []))}; connectors "
        f"{', '.join(decl.get('connector_prefixes', []))}; numeric values {', '.join(decl.get('passive_value_prefixes', [])) or 'none (value fields hold part names)'}; "
        f"no value expected {', '.join(decl.get('no_value_prefixes', [])) or 'none'}; not on the BOM "
        f"{', '.join(decl.get('non_bom_prefixes', []))}; unconnected pins ignored on "
        f"{', '.join(decl.get('ignore_unconnected_prefixes', []))}; never a signal source "
        f"{', '.join(decl.get('non_driving_prefixes', []))}; value quantities "
        f"{', '.join(f'{k} in {v}' for k, v in (decl.get('value_units') or {}).items())}; text declared as "
        f"descriptive in a value field {', '.join(decl.get('value_metadata_tokens', [])) or 'none'}.")
    add("")


def layer_outcomes(result: ReviewResult) -> list[dict[str, Any]]:
    """One outcome and coverage summary per layer, so a draft layer cannot colour the frozen one.

    The label of a layer is decided the way the run's label is, from that
    layer's rules and findings alone.
    """
    layers = (("Layer 1: consistency (frozen 1A rules)", {r.rule_id for r in RULES_1A}),
              ("Layer 2: ratings and pin checks (draft 1B rules, exploratory)", {r.rule_id for r in RULES_1B}))
    traced = result.manifest.baseline.traced
    out: list[dict[str, Any]] = []
    for name, ids in layers:
        runs = [r for r in result.runs if r.rule_id in ids]
        blocking = [f for f in result.register.findings.values() if f.is_blocking and f.rule_id in ids]
        accepted = [f for f in result.register.findings.values() if f.is_waived and f.rule_id in ids]
        incomplete = [r for r in runs if r.outcome in (Outcome.INDETERMINATE, Outcome.UNSUPPORTED) or r.indeterminates]
        if blocking:
            label = "FAILED"
        elif incomplete or not traced:
            label = "INCOMPLETE"
        else:
            label = "PASSED WITH ACCEPTED FINDINGS" if accepted else "PASSED"
        out.append({
            "layer": name, "label": label, "rules": len(runs),
            "outcomes": {o.value: sum(1 for r in runs if r.outcome is o) for o in Outcome if any(r.outcome is o for r in runs)},
            "open_findings": len(blocking),
            "subjects_judged": sum(len(r.evaluated) for r in runs),
            "subjects_indeterminate": sum(len(r.indeterminates) for r in runs),
            "subjects_left_unjudged": sum(len(r.skipped) for r in runs),
            "not_run": sorted(r.rule_id for r in runs if r.outcome in (Outcome.UNSUPPORTED, Outcome.NOT_APPLICABLE)
                              or (r.outcome is Outcome.INDETERMINATE and not r.evaluated and not r.results)),
        })
    return out


#: What each rule's findings are about, in the order a reader should meet them: what may be
#: wrong with the circuit first, then what may be built wrongly, then the state of the data. A
#: long list of one low-consequence kind must not bury the rest (round 13, item g). Every
#: finding is still listed, under its group; nothing is demoted or hidden.
FINDING_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Electrical and connectivity", ("R-VAL-001", "R-CONN-001", "R-CONN-002", "R-CONN-003", "R-CONN-004", "R-PORT-001",
                                     "R-NAME-001", "R-PIN-001", "R-LIM-001", "R-DER-001", "R-I2C-001")),
    ("Assembly and variants", ("R-VAR-001", "R-VAR-002", "R-VAR-003", "R-BOM-001", "R-BOM-002", "R-BOM-003",
                               "R-BOM-004", "R-BOM-005")),
    ("Data quality", ("R-BOM-006",)),
)


def grouped_findings(findings: list) -> list[tuple[str, list]]:
    """Findings by group, in report order; rules no group names come last under "Other"."""
    named = {rule for _title, rules in FINDING_GROUPS for rule in rules}
    groups = [(title, [f for f in findings if f.rule_id in rules]) for title, rules in FINDING_GROUPS]
    groups.append(("Other", [f for f in findings if f.rule_id not in named]))
    return [(title, items) for title, items in groups if items]


def to_markdown(result: ReviewResult) -> str:
    m = result.manifest
    reg = result.register
    lines: list[str] = []
    add = lines.append

    add(f"# Automated design review: {reg.design_name}")
    add("")
    add(f"**{result.label.label.value}**")
    add("")
    for reason in result.label.reasons:
        add(f"- {reason}")
    if result.label.reasons:
        add("")
    add(
        "This label covers the automated checks listed below, the frozen layer 1 rules and the draft layer 2 rules "
        "together. It is not a statement that the design review passed: the checks under \"Not checked by this "
        "tool\" are covered by the named reviews. Read each layer's own outcome in the table that follows; a draft "
        "layer's results are exploratory and carry none of the assurance of the frozen layer."
    )
    add("")
    add("## Outcome by layer")
    add("")
    add("| Layer | Outcome | Rules | Rule outcomes | Open findings | Subjects judged | Indeterminate | Left unjudged | Rules that did not run |")
    add("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for layer in layer_outcomes(result):
        outcomes = ", ".join(f"{n} {o}" for o, n in layer["outcomes"].items())
        add(f"| {layer['layer']} | **{layer['label']}** | {layer['rules']} | {outcomes} | {layer['open_findings']} | "
            f"{layer['subjects_judged']} | {layer['subjects_indeterminate']} | {layer['subjects_left_unjudged']} | "
            f"{', '.join(layer['not_run']) or 'none'} |")
    add("")
    add("\"Left unjudged\" counts subjects a rule deliberately did not judge (for example a net left to another "
        "rule). A rule that passed covers only the subjects it judged.")
    add("")

    add("## Run manifest")
    add("")
    add(f"- Content id: `{m.content_id}` (identical inputs, rules and configuration give the same id)")
    add(f"- Run at: {m.run_at}; tool {m.tool_version} (code `{m.code_sha256[:16]}`); Python {m.python_version}; "
        f"ruleset {m.ruleset_id}")
    add(f"- Model: {m.model or 'none (deterministic run)'}")
    add(f"- Baseline: {'traced' if m.baseline.traced else 'NOT traced'}; " + "; ".join(m.baseline.notes))
    add(f"- Configuration SHA-256: `{m.config_sha256[:16]}`")
    add("")
    add("| Input | File | SHA-256 |")
    add("| --- | --- | --- |")
    for item in sorted(m.inputs, key=lambda i: i.role):
        add(f"| {item.role} | {_cell(item.path)} | `{item.sha256[:16]}` |")
    add("")
    for note in result.load_notes:
        add(f"- Note: {note}")
    if result.load_notes:
        add("")

    if result.capabilities is not None:
        add("## Design capabilities")
        add("")
        add("What the design export carried. Rules that need an absent capability report unsupported.")
        add("")
        add("| Capability | Present | How established, or why absent |")
        add("| --- | --- | --- |")
        for name, entry in result.capabilities.to_dict().items():
            add(f"| {name} | {'yes' if entry['present'] else 'no'} | {_cell(entry['note'])} |")
        add("")

    if result.declarations is not None:
        _declarations(result.declarations, add)

    add("## Rule outcomes")
    add("")
    add("| Rule | Version | Check | Outcome | Failed | Indeterminate | Reason |")
    add("| --- | --- | --- | --- | --- | --- | --- |")
    for r in result.runs:
        add(
            f"| {r.rule_id} | {r.rule_version} | {_cell(r.title)} | {r.outcome.value} | {len(r.failures)} | "
            f"{len(r.indeterminates)} | {_cell(r.reason)} |"
        )
    add("")

    findings = sorted(reg.findings.values(), key=lambda f: (SEVERITY_ORDER[f.severity], f.finding_id))
    blocking = [f for f in findings if f.is_blocking]
    accepted = [f for f in findings if f.is_waived]
    stale = [f for f in findings if f.is_open and f.not_reverified]

    add(f"## Open findings ({len(blocking)})")
    add("")
    if blocking:
        groups = grouped_findings(blocking)
        add("Grouped by what the findings are about; within a group, most severe first. Every finding is listed.")
        add("")
        add("| Group | Findings | By rule |")
        add("| --- | --- | --- |")
        for title, items in groups:
            by_rule: dict[str, int] = {}
            for f in items:
                by_rule[f.rule_id] = by_rule.get(f.rule_id, 0) + 1
            add(f"| {title} | {len(items)} | {', '.join(f'{rule} {count}' for rule, count in sorted(by_rule.items()))} |")
        add("")
        for title, items in groups:
            add(f"### {title} ({len(items)})")
            add("")
            add("| ID | Severity | Rule | Finding | Evidence | Lifecycle |")
            add("| --- | --- | --- | --- | --- | --- |")
            for f in items:
                ev = "; ".join(f"{e['source']} {e['location']}: {e['claim']}" for e in f.evidence)
                add(f"| {f.finding_id} | {f.severity.value} | {f.rule_id} | {_cell(f.message)} | {_cell(ev)} | {f.lifecycle.value} |")
            add("")
    else:
        add("None.")
        add("")

    add(f"## Accepted findings ({len(accepted)})")
    add("")
    if accepted:
        add("| ID | Severity | Rule | Finding | Decision | By | Rationale |")
        add("| --- | --- | --- | --- | --- | --- | --- |")
        for f in accepted:
            d = f.decision
            assert d is not None
            add(
                f"| {f.finding_id} | {f.severity.value} | {f.rule_id} | {_cell(f.message)} | {d.disposition.value} | "
                f"{_cell(d.by)} | {_cell(d.rationale)} |"
            )
    else:
        add("None.")
    add("")

    exempted = [(r.rule_id, n) for r in result.runs for n in r.exemptions]
    add(f"## Exempted by configuration ({len(exempted)})")
    add("")
    if exempted:
        add("These were not judged because the configuration exempts them. An exemption is not a pass and "
            "does not close a finding.")
        add("")
        for rule_id, note in exempted:
            add(f"- {rule_id} {note.subject}: {note.message}")
    else:
        add("None.")
    add("")

    if stale:
        add(f"## Open findings this run could not re-verify ({len(stale)})")
        add("")
        for f in stale:
            add(f"- {f.finding_id} ({f.rule_id}, {f.subject}): {f.not_reverified}")
        add("")

    closed = result.update.closed
    if closed:
        add(f"## Closed this run ({len(closed)})")
        add("")
        add("Each closed because the same rule passed on the same subject: " + ", ".join(sorted(closed)) + ".")
        add("")

    noted = [(r.rule_id, n) for r in result.runs for n in r.notes]
    if noted:
        add(f"## Passed with notes ({len(noted)})")
        add("")
        add("These subjects passed, but part of what they state was not compared. A finding about one of "
            "those parts stays open.")
        add("")
        for rule_id, note in noted:
            add(f"- {rule_id} {note.subject}: {note.message}")
        add("")

    incomplete = [r for r in result.runs if r.outcome in (Outcome.INDETERMINATE, Outcome.UNSUPPORTED) or r.indeterminates]
    add(f"## Incomplete checks ({len(incomplete)})")
    add("")
    if incomplete:
        for r in incomplete:
            add(f"- **{r.rule_id}** {r.title}: {r.outcome.value}. {r.reason}".rstrip())
            for item in r.indeterminates[:20]:
                add(f"    - {item.subject}: {item.message}")
            if len(r.indeterminates) > 20:
                add(f"    - and {len(r.indeterminates) - 20} more (see the JSON report)")
    else:
        add("None.")
    add("")

    gaps = not_built(list(result.coverage))
    add(f"## Not checked by this tool ({len(gaps)})")
    add("")
    if gaps:
        add("| Check | Domain | Planned | Status | Covered until built by | Owner |")
        add("| --- | --- | --- | --- | --- | --- |")
        for row in gaps:
            add(
                f"| {_cell(row.check)} | {row.domain} | {row.increment} | {row.automation} | "
                f"{_cell(row.covered_until_built_by)} | {_cell(row.owner_role)} |"
            )
    else:
        add("Coverage unavailable: no coverage matrix was loaded, so the gaps are NOT known to be zero.")
    add("")
    return "\n".join(lines)
