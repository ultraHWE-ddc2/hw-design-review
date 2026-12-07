"""Draft rules that rest on reviewed pin records: pin function, pin limits, pins on no net.

These are the checks that two real boards showed to be missing. Every design
error on them that was real and was corrected was a pin on the wrong net or a
pin above its limit, and no rule looked at either.

All three use ``pinrecords``: a record is an engineer's reviewed statement of
what each pin of a library part is. The rules judge only parts that have a
record, say how many do, and never read a part without one as checked.

* **R-PIN-001** checks what a record states as a requirement against the net
  the pin is on: a supply input on a supply, a ground pin on ground, a pin
  that must not be connected left alone. It does not judge whether the
  circuit does what was intended.
* **R-LIM-001** compares each pin's voltage limits with the range the
  engineer declared for the net it is on, and an open-drain output's limit
  with the rail it is pulled up to.
* **R-CONN-004** lists pins on no net, and with a record says whether the
  part allows it.

Draft: not yet reviewed externally. A rule that used a record nobody has
signed cannot pass.
"""

from __future__ import annotations

from ..config import natural_key, refdes_prefix
from ..evidence import Evidence, EvidenceKind
from ..outcomes import Outcome, Severity
from ..pinrecords import Coverage, PartRecord, PinRecord, RecordPin
from .base import ReviewInputs, Rule, RuleEvaluation, config_evidence, netlist_evidence, report_evidence

NO_RECORDS = ("no pin records were given (--pin-records): what each pin is, and what it tolerates, is not in a netlist "
              "and has to come from a reviewed record")


def match_parts(inputs: ReviewInputs) -> dict[str, PartRecord] | None:
    """Every design part matched against the pin records; None when no records were given."""
    if inputs.pin_records is None:
        return None
    inventory = inputs.connectivity.pins if inputs.connectivity is not None else None
    return inputs.pin_records.match(inputs.design, inputs.boms, inventory, inputs.config.passive_value_prefixes)


def record_evidence(record: PinRecord, pin: RecordPin, claim: str) -> Evidence:
    """A citation of one pin's record entry. The claim carries the record's digest, so a finding's
    fingerprint changes when the record does."""
    return Evidence(EvidenceKind.DATASHEET, f"pin_record:{record.source}", f"pin {pin.number}",
                    f"{claim}; {pin.cite()}; record {record.cite()}")


def _finish(ev: RuleEvaluation, coverage: Coverage, drafts: set[str]) -> RuleEvaluation:
    """State the coverage, and keep a rule that used a draft record from passing."""
    reason = coverage.describe()
    if drafts:
        return ev.set_level(Outcome.INDETERMINATE, f"{reason}. DRAFT record(s) used ({', '.join(sorted(drafts))}): the results "
                                                   "are exploratory until an engineer signs them")
    ev.reason = reason
    return ev


def _pin_label(ref: str, pin: RecordPin) -> str:
    return f"{ref}.{pin.number}" + (f" ({pin.name})" if pin.name else "")


class PinFunction(Rule):
    rule_id = "R-PIN-001"
    version = "0.1.0"
    title = "Each pin is on a net its datasheet role allows"
    description = (
        "For every part with a pin record: a supply input must be on a declared supply (supply_nets, or a net with "
        "a declared voltage above zero), and on a net declared at 0 V it is a failure; a ground pin must be on a net "
        "declared at 0 V; a pin the datasheet says must not be connected must be alone on its net. A pin on a net "
        "that is not declared either way is indeterminate, not a failure: an undeclared net contradicts nothing. Two "
        "different terminals of one discrete part on the same "
        "net are reported as a Low-severity review lead, because that can be deliberate. The rule checks stated "
        "requirements against nets. It does not judge whether the circuit does what was intended, it never infers a "
        "function from a net name, and it does not call a transistor or diode reversed. A pin on no net is left to "
        "R-CONN-004. Where the library's pin type disagrees with the record, the disagreement is noted."
    )
    severity = Severity.HIGH
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.CONFIG, EvidenceKind.DATASHEET})
    config_keys = ("supply_nets", "rail_voltages")

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config = inputs.design, inputs.config
        ev = RuleEvaluation()
        matches = match_parts(inputs)
        if matches is None:
            return ev.set_level(Outcome.INDETERMINATE, NO_RECORDS)
        supplies = {s.net for s in config.supply_nets}
        rails = config.rail_voltages.by_net if config.rail_voltages is not None else None
        net_of = design.net_of_pin
        coverage, drafts = Coverage(), set()
        for ref in sorted(design.components, key=natural_key):
            part = matches[ref]
            coverage.add(part)
            record = part.record
            if record is None:
                continue
            if not record.signed:
                drafts.add(record.source)
            comp = design.components[ref]
            library_types = {p.number: p.type for p in comp.pins}
            terminals_on: dict[str, list[RecordPin]] = {}
            for number in sorted(record.pins, key=natural_key):
                pin = record.pins[number]
                net = net_of.get((ref, number))
                if net is None:
                    continue  # on no net: R-CONN-004
                subject = f"refdes:{ref}:pin:{number}"
                label = _pin_label(ref, pin)
                if pin.terminal:
                    terminals_on.setdefault(net, []).append(pin)
                judged, failed = False, False
                if pin.role == "supply_input":
                    if not supplies and rails is None:
                        ev.indeterminate(subject, f"{label} is a supply input on net {net}; neither supply_nets nor "
                                                  "rail_voltages is declared, so which nets are supplies is not known")
                        continue
                    declared = rails.get(net) if rails is not None else None
                    if declared is not None and declared.max_v <= 0:
                        # A contradiction between the record and a declaration: a supply input on a
                        # net the engineer declared at 0 V.
                        judged = failed = True
                        ev.fail(subject, f"{label} is a supply input, and net {net} is declared at "
                                         f"{declared.min_v:g} to {declared.max_v:g} V", Severity.HIGH,
                                [netlist_evidence(design, f"net {net}", f"{ref}.{number} is on this net"),
                                 record_evidence(record, pin, "role supply_input"),
                                 config_evidence(config, "rail_voltages", f"{net} {declared.min_v:g} to {declared.max_v:g} V")],
                                {"net": net, "role": pin.role})
                    elif net in supplies or declared is not None:
                        judged = True
                    else:
                        # Not declared either way. That does not contradict the record: the net may be
                        # a supply behind a filter or a switch. It is not established, so it is not a
                        # pass, and the engineer is told which declaration settles it.
                        ev.indeterminate(subject, f"{label} is a supply input on net {net}, which is not in supply_nets and "
                                                  "has no declared voltage; declare the net if it is a supply")
                        continue
                elif pin.role == "ground":
                    if rails is None or net not in rails:
                        ev.indeterminate(subject, f"{label} is a ground pin on net {net}, which has no declared voltage")
                        continue
                    judged = True
                    if rails[net].min_v != 0 or rails[net].max_v != 0:
                        failed = True
                        ev.fail(subject, f"{label} is a ground pin, and net {net} is declared at {rails[net].min_v:g} to "
                                         f"{rails[net].max_v:g} V, not at 0 V", Severity.HIGH,
                                [netlist_evidence(design, f"net {net}", f"{ref}.{number} is on this net"),
                                 record_evidence(record, pin, "role ground"),
                                 config_evidence(config, "rail_voltages", f"{net} {rails[net].min_v:g} to {rails[net].max_v:g} V")],
                                {"net": net, "role": pin.role})
                if pin.connection == "must_not_connect":
                    judged = True
                    others = [n.label for n in design.nets[net].nodes if (n.refdes, n.pin) != (ref, number)]
                    if others:
                        failed = True
                        ev.fail(subject, f"{label} must not be connected, and it is on net {net} with "
                                         f"{', '.join(others[:6])}" + (" ..." if len(others) > 6 else ""), Severity.HIGH,
                                [netlist_evidence(design, f"net {net}", f"{len(others) + 1} pins on this net"),
                                 record_evidence(record, pin, "connection must_not_connect")],
                                {"net": net, "others": others})
                library_type = library_types.get(number)
                self_driven = pin.needs_external_source is False
                if library_type == "input" and self_driven:
                    judged = True
                    ev.note(subject, f"{label}: the library types this pin as an input; the record says {pin.role}, and "
                                     "that it needs no external source. R-CONN-002 reads the library type, so a 'no "
                                     "source' finding on its net may be a false alarm")
                if judged:
                    ev.evaluated.add(subject)
                    if not failed:
                        ev.verify(subject, ("role",))
            # A review lead, never a definite error: two terminals of one discrete part on one net
            # can be deliberate (a diode-connected transistor, a gate tied off).
            for net, pins in sorted(terminals_on.items()):
                kinds = sorted({p.terminal for p in pins if p.terminal})
                if len(kinds) > 1:
                    subject = f"refdes:{ref}:terminals:{net}"
                    ev.evaluated.add(subject)
                    ev.fail(subject, f"review lead: {ref} has its {' and '.join(kinds)} on the same net ({net}). This can be "
                                     "deliberate; an engineer has to read it", Severity.LOW,
                            [netlist_evidence(design, f"net {net}", ", ".join(f"{ref}.{p.number}" for p in pins)),
                             record_evidence(record, pins[0], "terminals " + ", ".join(f"{p.number} {p.terminal}" for p in pins))],
                            {"net": net, "terminals": kinds})
        return _finish(ev, coverage, drafts)


class PinVoltageLimits(Rule):
    rule_id = "R-LIM-001"
    version = "0.1.0"
    title = "Pin voltage limits against the declared rail voltages"
    description = (
        "For every pin with a continuous voltage limit in its pin record: the range the engineer declared for the "
        "pin's net (rail_voltages) is compared with the limit. Outside an absolute maximum is a High failure; outside "
        "the upper end of a recommended range is a Medium failure; the lower end of a recommended range is an "
        "operating threshold, not a stress limit, and is not judged. An open-drain output on a net with no declared "
        "voltage is judged "
        "at the rail its pull-up resistor goes to, because that is where it sits when released. A limit is judged "
        "only when the pin it is referred to is on a net declared at 0 V and the limit applies always; otherwise the "
        "pin is indeterminate. A pin on a net of undeclared voltage is not judged and the net is reported. "
        "Transients, sequencing and the unpowered state are not judged."
    )
    severity = Severity.HIGH
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.CONFIG, EvidenceKind.DATASHEET})
    config_keys = ("rail_voltages", "resistor_prefixes")

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config = inputs.design, inputs.config
        ev = RuleEvaluation()
        matches = match_parts(inputs)
        if matches is None:
            return ev.set_level(Outcome.INDETERMINATE, NO_RECORDS)
        if config.rail_voltages is None:
            return ev.set_level(Outcome.INDETERMINATE, "rail_voltages not declared: the voltage each net can reach is the "
                                                       "engineer's to state")
        rails = config.rail_voltages.by_net
        net_of = design.net_of_pin
        # Two-pin resistors by the nets on their ends, for the pulled-up open-drain case.
        pulls: dict[str, list[tuple[str, str]]] = {}  # net -> [(resistor, rail)]
        for ref, comp in design.components.items():
            if refdes_prefix(ref) not in config.resistor_prefixes or len(comp.pins) != 2 or comp.dnp is True:
                continue
            ends = [net_of.get((ref, p.number)) for p in comp.pins]
            if None in ends or ends[0] == ends[1]:
                continue
            for here, there in ((ends[0], ends[1]), (ends[1], ends[0])):
                if there in rails and rails[there].max_v > 0 and here not in rails:
                    pulls.setdefault(here, []).append((ref, there))
        coverage, drafts = Coverage(), set()
        undeclared: dict[str, list[str]] = {}
        for ref in sorted(design.components, key=natural_key):
            part = matches[ref]
            coverage.add(part)
            record = part.record
            if record is None:
                continue
            if not record.signed:
                drafts.add(record.source)
            for number in sorted(record.pins, key=natural_key):
                pin = record.pins[number]
                limits = [l for l in pin.limits if l.duration == "continuous"]
                net = net_of.get((ref, number))
                if not limits or net is None:
                    continue
                subject = f"refdes:{ref}:pin:{number}"
                label = _pin_label(ref, pin)
                if net in rails:
                    low, high = rails[net].min_v, rails[net].max_v
                    how = f"net {net} is declared at {low:g} to {high:g} V"
                    seen_evidence = [config_evidence(config, "rail_voltages", f"{net} {low:g} to {high:g} V")]
                elif pin.role == "open_drain_output" and pulls.get(net):
                    resistor, rail = max(pulls[net], key=lambda item: rails[item[1]].max_v)
                    low, high = 0.0, rails[rail].max_v
                    how = (f"net {net} is pulled up to {rail} (up to {high:g} V) through {resistor}, and the pin sits there "
                           "when its output is released")
                    seen_evidence = [netlist_evidence(design, f"component {resistor}", f"between {net} and {rail}"),
                                     config_evidence(config, "rail_voltages", f"{rail} {rails[rail].min_v:g} to {high:g} V")]
                else:
                    undeclared.setdefault(net, []).append(f"{ref}.{number}")
                    continue
                unresolved: list[str] = []
                failed = False
                beyond_absolute: set[str] = set()  # "over" / "under", so a recommended limit does not repeat it
                for limit in sorted(limits, key=lambda l: l.kind != "absolute_maximum"):
                    reference_net = net_of.get((ref, limit.reference))
                    reference = rails.get(reference_net) if reference_net else None
                    if limit.applies_when.strip().casefold() != "always":
                        unresolved.append(f"the {limit.describe()} applies only when {limit.applies_when}")
                        continue
                    if reference is None or reference.min_v != 0 or reference.max_v != 0:
                        unresolved.append(f"the {limit.describe()} is referred to pin {limit.reference}, which is not on a "
                                          "net declared at 0 V")
                        continue
                    absolute = limit.kind == "absolute_maximum"
                    over = limit.max_v is not None and high > limit.max_v
                    # The lower end of a recommended range is where the part starts to work, not a
                    # stress limit: a rail that can be off does not violate it.
                    under = absolute and limit.min_v is not None and low < limit.min_v
                    if absolute:
                        beyond_absolute |= ({"over"} if over else set()) | ({"under"} if under else set())
                    elif over and "over" in beyond_absolute:
                        continue  # already reported against the absolute maximum
                    if over or under:
                        failed = True
                        ev.fail(subject, f"{label}: {how}; the datasheet's {limit.describe()} is "
                                         + ("exceeded" if over else "undercut")
                                         + ("" if absolute else " (a recommended limit, inside the absolute maximum)"),
                                Severity.HIGH if absolute else Severity.MEDIUM,
                                [netlist_evidence(design, f"net {net}", f"{ref}.{number} is on this net"), *seen_evidence,
                                 record_evidence(record, pin, f"{limit.describe()}, referred to pin {limit.reference}")],
                                {"net": net, "seen_v": [low, high], "limit_v": [limit.min_v, limit.max_v], "kind": limit.kind})
                if unresolved and not failed:
                    ev.indeterminate(subject, f"{label} on net {net}: not judged; " + "; ".join(unresolved))
                    continue
                ev.evaluated.add(subject)
                if not failed:
                    ev.verify(subject, ("voltage",))
        for net in sorted(undeclared):
            pins = undeclared[net]
            shown = ", ".join(pins[:8]) + (f" (+{len(pins) - 8} more)" if len(pins) > 8 else "")
            ev.indeterminate(f"net:{net}", f"net {net} has no declared voltage; pins with a limit not judged: {shown}")
        return _finish(ev, coverage, drafts)


class PinsOnNoNet(Rule):
    rule_id = "R-CONN-004"
    version = "0.2.0"
    title = "Pins on no net"
    description = (
        "Every pin of every part that is on no net, from the complete pin list in the EDIF export. With a pin "
        "record: a pin that must be connected is a High failure; a pin that may be unused, has no internal "
        "connection or must not be connected is in order; a state-dependent pin is indeterminate. Without a record "
        "two cases are failures on the netlist alone, at Medium severity: a part with no pin on any net, which is "
        "not connected to anything, and a two-pin part that is not a connector with one pin on no net, which can do "
        "nothing with one terminal open. Any other part with a pin on no net and no record is indeterminate, one "
        "line per part naming its pins. The pin's electrical type is not used: the exports give no type for a pin "
        "on no net. A no-connect marker on the drawing is not read as a statement of what the pin is. Parts in "
        "ignore_unconnected_prefixes are left out."
    )
    severity = Severity.HIGH
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.CONNECTIVITY_REPORT, EvidenceKind.DATASHEET})
    config_keys = ("ignore_unconnected_prefixes", "connector_prefixes")

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config, report = inputs.design, inputs.config, inputs.connectivity
        ev = RuleEvaluation()
        if report is None or report.pins is None:
            return ev.set_level(Outcome.INDETERMINATE, "needs the EDIF export as the independent connectivity report: only "
                                                       "it lists every pin of every part, including pins on no net")
        matches = match_parts(inputs) or {}
        net_of = design.net_of_pin
        coverage, drafts = Coverage(), set()
        for ref in sorted(design.components, key=natural_key):
            if refdes_prefix(ref) in config.ignore_unconnected_prefixes or ref not in report.pins:
                continue
            comp = design.components[ref]
            loose = sorted((p for p in report.pins[ref] if (ref, p) not in net_of and (ref, p) not in report.net_of_pin),
                           key=natural_key)
            part = matches.get(ref, PartRecord(None, "no pin records were given"))
            if loose:
                coverage.add(part)
            if not loose:
                ev.evaluated.add(f"refdes:{ref}")
                continue
            record = part.record
            if record is None and len(loose) == len(report.pins[ref]):
                # Needs no record and no pin type: a part none of whose pins is on a net is not in
                # the circuit. (On the second real board: an LED placed and never wired.)
                ev.evaluated.add(f"refdes:{ref}")
                ev.fail(f"refdes:{ref}", f"{ref} ({comp.value}) is not connected to anything: "
                                         + (f"all {len(loose)} of its pins are" if len(loose) > 1 else "its one pin is")
                                         + " on no net", Severity.MEDIUM,
                        [report_evidence(report, f"component {ref}", f"pins on no net: {', '.join(loose)}; pins on a net: none")],
                        {"pins": loose, "case": "unwired part"})
                continue
            if (record is None and len(report.pins[ref]) == 2 and len(loose) == 1
                    and refdes_prefix(ref) not in config.connector_prefixes):
                # A two-terminal part with one terminal open does nothing, whatever it is. A two-pin
                # connector is left out: one unused contact is ordinary. (On the second real board:
                # a capacitor with one pin on no net, seen only as a "not judged" line.)
                ev.evaluated.add(f"refdes:{ref}")
                ev.fail(f"refdes:{ref}", f"{ref} ({comp.value}) is a two-pin part with pin {loose[0]} on no net: with one "
                                         "terminal open it does nothing", Severity.MEDIUM,
                        [report_evidence(report, f"component {ref}", f"pin {loose[0]} is on no net; the part has two pins")],
                        {"pins": loose, "case": "two-pin part with one pin open"})
                continue
            if record is None:
                ev.indeterminate(f"refdes:{ref}", f"{ref} ({comp.value}): {len(loose)} pin(s) on no net and no pin record to "
                                                  f"say whether that is allowed ({part.reason}): {', '.join(loose)}",
                                 [report_evidence(report, f"component {ref}", f"pins on no net: {', '.join(loose)}")],
                                 {"pins": loose})
                continue
            if not record.signed:
                drafts.add(record.source)
            for number in loose:
                pin = record.pins[number]
                subject = f"refdes:{ref}:pin:{number}"
                label = _pin_label(ref, pin)
                if pin.connection == "state_dependent":
                    ev.indeterminate(subject, f"{label} is on no net; the record says that depends on: {pin.condition}")
                    continue
                ev.evaluated.add(subject)
                if pin.connection == "must_connect":
                    ev.fail(subject, f"{label} is on no net, and the datasheet requires it to be connected "
                                     f"({pin.role.replace('_', ' ')})", Severity.HIGH,
                            [report_evidence(report, f"component {ref}", f"pin {number} is on no net"),
                             record_evidence(record, pin, f"connection must_connect, role {pin.role}")],
                            {"pin": number, "role": pin.role})
        reason = coverage.describe().replace("part(s) have", "part(s) with a pin on no net have")
        if drafts:
            return ev.set_level(Outcome.INDETERMINATE, f"{reason}. DRAFT record(s) used ({', '.join(sorted(drafts))}): the "
                                                       "results are exploratory until an engineer signs them")
        ev.reason = reason if matches else "no pin records were given: every part with a pin on no net is indeterminate"
        return ev
