"""Draft rules that rest on reviewed pin records: pin contradictions, pin limits, pins on no net.

These are the checks that two real boards showed to be missing. Every design
error on them that was real and was corrected was a pin on the wrong net or a
pin above its limit, and no rule looked at either.

All three use ``pinrecords``: a record is an engineer's reviewed statement of
what each pin of a library part is. R-PIN-001 and R-LIM-001 judge only parts
that have a record. R-CONN-004 lists every pin on no net, and judges it
against a record where there is one. Each says how many parts have a record,
and never reads a part without one as checked.

* **R-PIN-001** looks for a contradiction between what a record states and
  the net a pin is on: a supply input on the part's own ground, a pin that
  must not be connected sharing a net. It does not establish that a pin is on
  a net its function permits, and it does not judge whether the circuit does
  what was intended.
* **R-LIM-001** compares each pin's voltage limits with the range the
  engineer declared for the net it is on.
* **R-CONN-004** lists pins on no net, and with a record says whether the
  part allows it.

Three kinds of result, kept apart (review round 14):

* a **failure** is a stated requirement contradicted by the netlist or by a
  declaration. It opens a finding, whatever stands behind the record; the
  finding says whether the record is approved or a draft.
* a **review lead** is an observation an engineer has to read, which
  contradicts no stated requirement: two terminals of one part on one net, a
  pull-up to a rail above a pin's limit, a two-pin part with one pin open. It
  opens no finding and is listed in its own part of the report.
* a **pass** is given only on approved evidence: a signed record, matched to
  a part whose identity is established. A subject that would pass on a draft
  record, or on a provisional match, is left unjudged. It is not a pass, so
  it cannot close a finding (A-86).

Draft: not accepted by external review.
"""

from __future__ import annotations

from typing import Iterable

from ..config import natural_key, refdes_prefix
from ..evidence import Evidence, EvidenceKind
from ..outcomes import Outcome, Severity
from ..pinrecords import Coverage, PartRecord, PinLimit, PinRecord, RecordPin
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


def _settle(ev: RuleEvaluation, subject: str, part: PartRecord, aspects: Iterable[str] = ()) -> None:
    """Close out a subject that did not fail.

    On approved evidence it has passed, for the aspects named. On a draft
    record or a provisional match it is left unjudged: the same netlist with
    the record signed might pass, but nobody has signed it. A subject left
    unjudged is not a pass and cannot close a finding (A-86).
    """
    if part.approved:
        ev.evaluated.add(subject)
        ev.verify(subject, aspects)
    else:
        ev.skip(subject, f"not judged as passed: {part.exploratory()}; a result that rests on it cannot close a finding")


def _finish(ev: RuleEvaluation, coverage: Coverage, parts: str = "parts") -> RuleEvaluation:
    """State the coverage, and keep a rule that used unapproved evidence from passing."""
    reason = coverage.describe()
    ev.coverage = coverage.counts(parts)
    if coverage.exploratory:
        return ev.set_level(Outcome.INDETERMINATE,
                            f"{reason}. Exploratory: {'; '.join(sorted(coverage.exploratory))}. A result that rests on one "
                            "of these can raise a finding; it is not a pass and cannot close a finding")
    ev.reason = reason
    return ev


def _status(part: PartRecord, pin: RecordPin) -> str:
    """A finding's evidence status: what stands behind the record, and behind this pin's entry."""
    return part.status + ("; this pin inferred, no datasheet read" if pin.basis == "inferred" else "")


def _limit_phrase(pin: RecordPin, limit: PinLimit) -> str:
    """Whose limit it is: the datasheet's only when the entry quotes the datasheet."""
    if pin.basis == "quoted":
        return f"the datasheet's {limit.describe()}"
    how = "derived from the datasheet" if pin.basis == "derived" else "inferred with no datasheet read"
    return f"the record's {limit.describe()}, {how},"


def _pin_label(ref: str, pin: RecordPin) -> str:
    return f"{ref}.{pin.number}" + (f" ({pin.name})" if pin.name else "")


class Fitting:
    """Which variants fit a part, from the BOMs (or, with no BOM, the schematic's own attribute).

    A statement about a build ("this part does nothing") holds only for the
    variants that fit the part, so every rule that makes one says which those
    are, and makes none for a part no variant fits (A-93).
    """

    def __init__(self, inputs: ReviewInputs):
        self._states = [(bom.variant, bom.dnp_state()) for bom in inputs.boms]
        self._design = inputs.design

    def of(self, ref: str) -> tuple[list[str], list[str], list[str]]:
        """Variants in which the part is fitted, not fitted, and of unknown fitting."""
        fitted: list[str] = []
        absent: list[str] = []
        unknown: list[str] = []
        for variant, states in self._states:
            state = states.get(ref)
            (unknown if state is None else absent if state else fitted).append(variant)
        return fitted, absent, unknown

    def never_fitted(self, ref: str) -> bool:
        """Every variant leaves the part out, by an established statement."""
        if not self._states:
            return self._design.components[ref].dnp is True
        fitted, _absent, unknown = self.of(ref)
        return not fitted and not unknown

    def describe(self, ref: str) -> str:
        if not self._states:
            marked = self._design.components[ref].dnp
            return ("marked not fitted on the schematic" if marked is True else
                    "no BOM was given, so which builds fit it is not established")
        fitted, absent, unknown = self.of(ref)
        parts = ([f"fitted in {', '.join(fitted)}"] if fitted else []) + ([f"not fitted in {', '.join(absent)}"] if absent else []) \
            + ([f"fitting unknown in {', '.join(unknown)}"] if unknown else [])
        return "; ".join(parts)

    def facts(self, ref: str) -> list[list[str]]:
        """The same, as plain data for a result's context (so a changed fitting changes the fingerprint)."""
        return [list(group) for group in self.of(ref)]


class PinFunction(Rule):
    rule_id = "R-PIN-001"
    version = "0.2.0"
    title = "Pin-record contradictions: supply, ground and do-not-connect pins"
    description = (
        "For every part with a pin record, three contradiction checks. (1) A supply input on the same net as the "
        "part's own ground pin, or on a net declared at the same fixed voltage as that ground pin's net, is a High "
        "failure: there is no voltage across the supply. (2) A pin the datasheet says must not be connected, sharing "
        "its net with another pin, is a High failure. (3) A ground pin on a net declared at 0 V is in order; on a "
        "net declared at another voltage it is a review lead, not a failure, because a part can work in a shifted "
        "reference domain. A pin on a net that is not declared is indeterminate: an undeclared net contradicts "
        "nothing. Two different terminals of one discrete part on the same net are a review lead, because that can "
        "be deliberate. The rule does not establish that a pin is on a net its function permits: a supply input on "
        "a declared supply may still be on the wrong supply. It does not judge whether the circuit does what was "
        "intended, it never infers a function from a net name, and it does not call a transistor or diode reversed. "
        "A pin on no net is left to R-CONN-004. Where the library's pin type disagrees with the record, the "
        "disagreement is noted. A pass is given only on an approved record; on a draft the subject is left unjudged."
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
        rails = config.rail_voltages.by_net if config.rail_voltages is not None else {}
        net_of = design.net_of_pin
        coverage = Coverage()
        for ref in sorted(design.components, key=natural_key):
            part = matches[ref]
            coverage.add(part)
            record = part.record
            if record is None:
                continue
            library_types = {p.number: p.type for p in design.components[ref].pins}
            # The part's own reference: its ground pins that are on a net.
            grounds = [(p, net_of[(ref, p.number)]) for p in record.pins.values()
                       if p.role == "ground" and (ref, p.number) in net_of]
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
                # Each check is made on its own; none stops another from being made (round 14).
                aspects: list[str] = []
                undecided: list[str] = []
                failed = led = False
                declared = rails.get(net)
                status = {"evidence_status": _status(part, pin)}
                if pin.role == "supply_input":
                    shared = [g for g, g_net in grounds if g_net == net]
                    level = [(g, g_net) for g, g_net in grounds
                             if declared is not None and g_net in rails and g_net != net
                             and declared.min_v == declared.max_v == rails[g_net].min_v == rails[g_net].max_v]
                    if shared:
                        failed = True
                        ev.fail(subject, f"{label} is a supply input, and it is on the same net ({net}) as the part's own "
                                         f"ground pin {_pin_label(ref, shared[0])}: there is no voltage across the supply",
                                Severity.HIGH,
                                [netlist_evidence(design, f"net {net}", f"{ref}.{number} and {ref}.{shared[0].number} are on this net"),
                                 record_evidence(record, pin, "role supply_input"),
                                 record_evidence(record, shared[0], "role ground")],
                                {"net": net, "aspect": "supply against own ground", "ground_pin": shared[0].number, **status})
                    elif level:
                        ground, ground_net = level[0]
                        failed = True
                        ev.fail(subject, f"{label} is a supply input on net {net}, declared at {declared.min_v:g} V, and the "
                                         f"part's ground pin {_pin_label(ref, ground)} is on net {ground_net}, declared at "
                                         "the same voltage: as declared, there is no voltage across the supply", Severity.HIGH,
                                [netlist_evidence(design, f"net {net}", f"{ref}.{number} is on this net"),
                                 netlist_evidence(design, f"net {ground_net}", f"{ref}.{ground.number} is on this net"),
                                 record_evidence(record, pin, "role supply_input"),
                                 config_evidence(config, "rail_voltages", f"{net} and {ground_net} both {declared.min_v:g} V")],
                                {"net": net, "aspect": "supply against own ground", "ground_pin": ground.number, **status})
                    elif net not in supplies and declared is None:
                        # Not declared either way. That contradicts nothing: the net may be a supply
                        # behind a filter or a switch. It is not established, so it is not a pass, and
                        # the engineer is told which declaration settles it.
                        undecided.append(f"is a supply input on net {net}, which is not in supply_nets and has no declared "
                                         "voltage; declare the net if it is a supply")
                    elif not grounds:
                        undecided.append(f"is a supply input on net {net}; the record names no ground pin that is on a net, "
                                         "so the supply cannot be compared with the part's own reference")
                    elif net not in supplies and any(g_net not in rails for _g, g_net in grounds):
                        undecided.append(f"is a supply input on net {net}; the net of the part's ground pin has no declared "
                                         "voltage, so the two cannot be compared")
                    else:
                        aspects.append("supply against own ground")
                elif pin.role == "ground":
                    if declared is None:
                        undecided.append(f"is a ground pin on net {net}, which has no declared voltage")
                    elif declared.min_v == 0 and declared.max_v == 0:
                        aspects.append("ground at 0 V")
                    else:
                        # A ground pin is the part's local reference, not a statement about board
                        # ground: a part can sit in a shifted domain. So this is read, not failed.
                        led = True
                        ev.lead(subject, f"review lead: {label} is a ground pin on net {net}, declared at {declared.min_v:g} to "
                                         f"{declared.max_v:g} V, not at 0 V. A part can work in a shifted reference domain; an "
                                         "engineer has to confirm this one is intended",
                                [netlist_evidence(design, f"net {net}", f"{ref}.{number} is on this net"),
                                 record_evidence(record, pin, "role ground"),
                                 config_evidence(config, "rail_voltages", f"{net} {declared.min_v:g} to {declared.max_v:g} V")],
                                {"net": net, "case": "ground pin off 0 V"})
                if pin.connection == "must_not_connect":
                    others = [n.label for n in design.nets[net].nodes if (n.refdes, n.pin) != (ref, number)]
                    if others:
                        failed = True
                        ev.fail(subject, f"{label} must not be connected, and it is on net {net} with "
                                         f"{', '.join(others[:6])}" + (" ..." if len(others) > 6 else ""), Severity.HIGH,
                                [netlist_evidence(design, f"net {net}", f"{len(others) + 1} pins on this net"),
                                 record_evidence(record, pin, "connection must_not_connect")],
                                {"net": net, "others": others, "aspect": "left unconnected", **status})
                    else:
                        aspects.append("left unconnected")
                if undecided:
                    ev.indeterminate(subject, f"{label} " + "; ".join(undecided))
                if failed:
                    ev.evaluated.add(subject)
                elif aspects and not undecided and not led:
                    _settle(ev, subject, part, aspects)
                    if library_types.get(number) == "input" and pin.needs_external_source is False:
                        ev.note(subject, f"{label}: the library types this pin as an input; the record says {pin.role}, and "
                                         "that it needs no external source. R-CONN-002 reads the library type, so a 'no "
                                         "source' finding on its net may be a false alarm")
                elif library_types.get(number) == "input" and pin.needs_external_source is False and not undecided and not led:
                    # Nothing to judge on this pin, but the disagreement is still worth saying.
                    _settle(ev, subject, part, ())
                    ev.note(subject, f"{label}: the library types this pin as an input; the record says {pin.role}, and "
                                     "that it needs no external source. R-CONN-002 reads the library type, so a 'no "
                                     "source' finding on its net may be a false alarm")
            # A review lead, never an error: two terminals of one discrete part on one net can be
            # deliberate (a diode-connected transistor, a gate tied off).
            for net, pins in sorted(terminals_on.items()):
                kinds = sorted({p.terminal for p in pins if p.terminal})
                if len(kinds) > 1:
                    ev.lead(f"refdes:{ref}:terminals:{net}",
                            f"review lead: {ref} has its {' and '.join(kinds)} on the same net ({net}). This can be "
                            "deliberate; an engineer has to read it",
                            [netlist_evidence(design, f"net {net}", ", ".join(f"{ref}.{p.number}" for p in pins)),
                             record_evidence(record, pins[0], "terminals " + ", ".join(f"{p.number} {p.terminal}" for p in pins))],
                            {"net": net, "terminals": kinds, "case": "terminals tied"})
        return _finish(ev, coverage)


class PinVoltageLimits(Rule):
    rule_id = "R-LIM-001"
    version = "0.2.0"
    title = "Pin voltage limits against the declared rail voltages"
    description = (
        "For every pin with a continuous voltage limit in its pin record, on a net whose voltage range the engineer "
        "declared (rail_voltages): the range is compared with each limit. Outside an absolute maximum is a High "
        "failure; above the upper end of a recommended range is a Medium failure. A pass names the limits compared "
        "(absolute maximum, recommended maximum) and is a pass for those only. Not compared, and said so on every "
        "pin that has one: the lower end of a recommended range (whether the rail is high enough when the part is "
        "on; a rail that can be off does not violate it, so operating-range coverage is incomplete), transient "
        "limits, and limits that apply only in a stated state. A limit is judged only when the pin it is referred "
        "to is on a net declared at 0 V; otherwise the pin is indeterminate. A pin on a net of undeclared voltage "
        "is not judged and the net is reported. The voltage of a net is taken only from its declaration, never "
        "worked out from the parts on it: an open-drain output whose net has a resistor to a rail above the pin's "
        "absolute maximum is a review lead, not a failure, because what else is on the net and which parts are "
        "fitted decide the voltage it reaches. Sequencing and the unpowered state are not judged. A pass is given "
        "only on an approved record; on a draft the subject is left unjudged."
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
        fitting = Fitting(inputs)
        # Two-pin resistors from an undeclared net to a declared rail, for the pull-up review lead.
        pulls: dict[str, list[tuple[str, str]]] = {}  # net -> [(resistor, rail)]
        for ref, comp in design.components.items():
            if refdes_prefix(ref) not in config.resistor_prefixes or len(comp.pins) != 2 or fitting.never_fitted(ref):
                continue
            ends = [net_of.get((ref, p.number)) for p in comp.pins]
            if None in ends or ends[0] == ends[1]:
                continue
            for here, there in ((ends[0], ends[1]), (ends[1], ends[0])):
                if there in rails and rails[there].max_v > 0 and here not in rails:
                    pulls.setdefault(here, []).append((ref, there))
        coverage = Coverage()
        undeclared: dict[str, list[str]] = {}
        for ref in sorted(design.components, key=natural_key):
            part = matches[ref]
            coverage.add(part)
            record = part.record
            if record is None:
                continue
            for number in sorted(record.pins, key=natural_key):
                pin = record.pins[number]
                limits = [l for l in pin.limits if l.duration == "continuous"]
                net = net_of.get((ref, number))
                if not limits or net is None:
                    continue
                subject = f"refdes:{ref}:pin:{number}"
                label = _pin_label(ref, pin)
                if net not in rails:
                    undeclared.setdefault(net, []).append(f"{ref}.{number}")
                    if pin.role == "open_drain_output":
                        self._pull_up_lead(ev, inputs, fitting, record, pin, ref, net, pulls.get(net, []), limits)
                    continue
                low, high = rails[net].min_v, rails[net].max_v
                how = f"net {net} is declared at {low:g} to {high:g} V"
                unresolved: list[str] = []
                compared: list[str] = []
                not_compared: list[str] = [f"a transient limit ({l.describe()})" for l in pin.limits if l.duration != "continuous"]
                violations: list[tuple[PinLimit, str, str]] = []  # limit, aspect, what happened
                over_absolute = False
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
                    aspect = "absolute maximum" if absolute else "recommended maximum"
                    over = limit.max_v is not None and high > limit.max_v
                    under = absolute and limit.min_v is not None and low < limit.min_v
                    if absolute or limit.max_v is not None:
                        compared.append(aspect)
                    if not absolute and limit.min_v is not None:
                        # The lower end of a recommended range is where the part starts to work, not a
                        # stress limit: a rail that can be off does not violate it. Whether the rail is
                        # high enough when on needs the off state told apart from the operating state,
                        # which a declared range does not do. So it is named as not compared.
                        not_compared.append(f"the recommended minimum of {limit.min_v:g} V (operating range)")
                    if absolute and over:
                        over_absolute = True
                    if over and not absolute and over_absolute:
                        continue  # already reported against the absolute maximum
                    if over or under:
                        violations.append((limit, aspect, "exceeded" if over else "undercut"))
                if violations:
                    worst = violations[0][0]  # absolute maxima are sorted first
                    absolute = worst.kind == "absolute_maximum"
                    ev.evaluated.add(subject)
                    ev.fail(subject, f"{label}: {how}; "
                                     + "; ".join(f"{_limit_phrase(pin, limit)} is {what}"
                                                 + ("" if limit.kind == "absolute_maximum" else
                                                    " (a recommended limit, inside the absolute maximum)")
                                                 for limit, _aspect, what in violations),
                            Severity.HIGH if absolute else Severity.MEDIUM,
                            [netlist_evidence(design, f"net {net}", f"{ref}.{number} is on this net"),
                             config_evidence(config, "rail_voltages", f"{net} {low:g} to {high:g} V"),
                             *[record_evidence(record, pin, f"{limit.describe()}, referred to pin {limit.reference}")
                               for limit, _aspect, _what in violations]],
                            {"net": net, "seen_v": [low, high], "limit_v": [worst.min_v, worst.max_v], "kind": worst.kind,
                             "aspect": violations[0][1], "evidence_status": _status(part, pin)})
                elif unresolved:
                    ev.indeterminate(subject, f"{label} on net {net}: not judged; " + "; ".join(unresolved))
                elif compared:
                    aspects = list(dict.fromkeys(compared))
                    _settle(ev, subject, part, aspects)
                    if not_compared:
                        ev.note(subject, f"{label} on net {net}: within its {' and '.join(aspects)}. Not compared: "
                                         + "; ".join(not_compared), tuple(n.split(" (")[0].split(" of ")[0] for n in not_compared))
        for net in sorted(undeclared):
            pins = undeclared[net]
            shown = ", ".join(pins[:8]) + (f" (+{len(pins) - 8} more)" if len(pins) > 8 else "")
            ev.indeterminate(f"net:{net}", f"net {net} has no declared voltage; pins with a limit not judged: {shown}")
        return _finish(ev, coverage)

    @staticmethod
    def _pull_up_lead(ev: RuleEvaluation, inputs: ReviewInputs, fitting: Fitting, record: PinRecord, pin: RecordPin, ref: str,
                      net: str, pulls: list[tuple[str, str]], limits: list[PinLimit]) -> None:
        """An open-drain output whose net has a resistor to a rail above its absolute maximum.

        A lead, never a failure and never a pass. A resistor to a rail does
        not give the net's voltage: a second resistor to ground makes a
        divider, another driver may hold the net, and the resistor may not be
        fitted in the build in question (A-89). The engineer settles it by
        declaring the net's voltage range, which the rule then judges.
        """
        design, config = inputs.design, inputs.config
        rails = config.rail_voltages.by_net
        ceilings = [l.max_v for l in limits if l.kind == "absolute_maximum" and l.max_v is not None]
        if not ceilings or not pulls:
            return
        ceiling = min(ceilings)
        resistor, rail = max(pulls, key=lambda item: rails[item[1]].max_v)
        if rails[rail].max_v <= ceiling:
            return
        others = [n.label for n in design.nets[net].nodes if n.refdes not in (ref, resistor)]
        ev.lead(f"refdes:{ref}:pin:{pin.number}",
                f"review lead: {_pin_label(ref, pin)} is an open-drain output with an absolute maximum of {ceiling:g} V, and "
                f"net {net} has a resistor ({resistor}; {fitting.describe(resistor)}) to {rail}, declared up to "
                f"{rails[rail].max_v:g} V. Whether the pin reaches that voltage is not established: it depends on what else "
                f"is on the net ({len(others)} other pin(s)"
                + (f": {', '.join(others[:4])}" + (" ..." if len(others) > 4 else "") if others else "")
                + f") and on which parts are fitted. Declare the range of {net} in rail_voltages to have it judged",
                [netlist_evidence(design, f"component {resistor}", f"between {net} and {rail}"),
                 config_evidence(config, "rail_voltages", f"{rail} {rails[rail].min_v:g} to {rails[rail].max_v:g} V"),
                 record_evidence(record, pin, f"absolute maximum {ceiling:g} V")],
                {"net": net, "rail": rail, "resistor": resistor, "fitting": fitting.facts(resistor), "case": "pull-up above limit"})


class PinsOnNoNet(Rule):
    rule_id = "R-CONN-004"
    version = "0.3.0"
    title = "Pins on no net"
    description = (
        "Every pin of every part that is on no net, from the complete pin list in the EDIF export. With a pin "
        "record: a pin that must be connected is a High failure, unless no variant fits the part; a pin that may be "
        "unused, has no internal connection or must not be connected is in order, on an approved record; a "
        "state-dependent pin is indeterminate. Without a record nothing is a failure. Two cases are review leads, "
        "each with the variants that fit the part: a part with no pin on any net, and a two-pin part that is not a "
        "connector with one pin on no net. They are true of the drawing; whether they are a defect in a build "
        "depends on fitting and intent. A part no variant fits is not judged. Any other part with a pin on no net "
        "and no record is indeterminate, one line per part naming its pins. A part the EDIF export lists no pins "
        "for, or whose pins the two exports disagree about, is indeterminate: a missing pin list is not read as no "
        "pins on no net. The pin's electrical type is not used: the exports give no type for a pin on no net. A "
        "no-connect marker on the drawing is not read as a statement of what the pin is. Parts in "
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
        fitting = Fitting(inputs)
        netlist_pins: dict[str, set[str]] = {}
        for owner, number in net_of:
            netlist_pins.setdefault(owner, set()).add(number)
        coverage = Coverage()
        for ref in sorted(design.components, key=natural_key):
            if refdes_prefix(ref) in config.ignore_unconnected_prefixes:
                continue
            comp = design.components[ref]
            subject = f"refdes:{ref}"
            if not report.pins.get(ref):
                # No pin list, or an empty one, is not "no pins on no net". Said, never passed over (A-90).
                ev.indeterminate(subject, f"{ref} ({comp.value}): the EDIF export lists no pins for this part, so whether it "
                                          "has a pin on no net is not established",
                                 [report_evidence(report, f"component {ref}", "not in the export's pin list")],
                                 {"case": "no pin inventory"})
                continue
            inventory = report.pins[ref]
            unlisted = sorted(netlist_pins.get(ref, set()) - set(inventory), key=natural_key)
            disputed = sorted((p for p in inventory if ((ref, p) in net_of) != ((ref, p) in report.net_of_pin)), key=natural_key)
            if unlisted or disputed:
                ev.indeterminate(subject, f"{ref} ({comp.value}): the two exports do not agree about this part's pins"
                                          + (f"; on a net in the netlist and not in the EDIF pin list: {', '.join(unlisted)}" if unlisted else "")
                                          + (f"; on a net in one export and not in the other: {', '.join(disputed)}" if disputed else "")
                                          + ". Its pins on no net are not established (see R-VAL-001)",
                                 [report_evidence(report, f"component {ref}", f"pin list: {', '.join(sorted(inventory, key=natural_key))}")],
                                 {"case": "pin inventory disputed", "unlisted": unlisted, "disputed": disputed})
                continue
            loose = sorted((p for p in inventory if (ref, p) not in net_of), key=natural_key)
            part = matches.get(ref, PartRecord(None, "no pin records were given"))
            record = part.record
            if not loose:
                ev.evaluated.add(subject)
                if record is not None:
                    # That a pin is on a net is read from the exports, not from the record, so it
                    # holds whatever stands behind the record. It lets a finding on a pin that has
                    # since been wired close.
                    for p in inventory:
                        ev.evaluated.add(f"{subject}:pin:{p}")
                        ev.verify(f"{subject}:pin:{p}", ("connection requirement",))
                continue
            coverage.add(part)
            never = fitting.never_fitted(ref)
            where = fitting.describe(ref)
            if record is None:
                listed = report_evidence(report, f"component {ref}", f"pins on no net: {', '.join(loose)}; pins on a net: "
                                                                     f"{len(inventory) - len(loose)}")
                unwired = len(loose) == len(inventory)
                one_open = len(inventory) == 2 and len(loose) == 1 and refdes_prefix(ref) not in config.connector_prefixes
                if (unwired or one_open) and never:
                    # True of the drawing, and no build has the part: nothing to read (A-93).
                    ev.skip(subject, f"pin(s) {', '.join(loose)} on no net, and no variant fits the part ({where}): not judged")
                elif unwired:
                    # Needs no record and no pin type: a part none of whose pins is on a net is not in
                    # the circuit. (On the second real board: an LED placed and never wired.) Whether
                    # that is a defect depends on what the part is there for.
                    ev.lead(subject, f"review lead: {ref} ({comp.value}) is not connected to anything: "
                                     + (f"all {len(loose)} of its pins are" if len(loose) > 1 else "its one pin is")
                                     + f" on no net ({where}). A placeholder or a mechanical part can be meant this way; an "
                                       "engineer has to read it",
                            [listed], {"pins": loose, "case": "unwired part", "fitting": fitting.facts(ref)})
                elif one_open:
                    # A two-terminal part with one terminal open does nothing where it is fitted. A
                    # two-pin connector is left out: one unused contact is ordinary. (On the second
                    # real board: a capacitor with one pin on no net.)
                    ev.lead(subject, f"review lead: {ref} ({comp.value}) is a two-pin part with pin {loose[0]} on no net "
                                     f"({where}). Where it is fitted it does nothing with one terminal open; an engineer has "
                                     "to say whether that is intended",
                            [listed], {"pins": loose, "case": "two-pin part with one pin open", "fitting": fitting.facts(ref)})
                else:
                    ev.indeterminate(subject, f"{ref} ({comp.value}): {len(loose)} pin(s) on no net and no pin record to "
                                              f"say whether that is allowed ({part.reason}): {', '.join(loose)}",
                                     [listed], {"pins": loose})
                continue
            for number in sorted(inventory, key=natural_key):
                pin_subject = f"{subject}:pin:{number}"
                if number not in loose:
                    ev.evaluated.add(pin_subject)  # on a net: a fact of the exports, see above
                    ev.verify(pin_subject, ("connection requirement",))
                    continue
                pin = record.pins[number]
                label = _pin_label(ref, pin)
                if pin.connection == "state_dependent":
                    ev.indeterminate(pin_subject, f"{label} is on no net; the record says that depends on: {pin.condition}")
                elif pin.connection != "must_connect":
                    _settle(ev, pin_subject, part, ("connection requirement",))
                elif never:
                    ev.skip(pin_subject, f"{label} is on no net and must be connected, and no variant fits the part "
                                         f"({where}): not judged")
                else:
                    ev.evaluated.add(pin_subject)
                    ev.fail(pin_subject, f"{label} is on no net, and {pin.authority()} requires it to be connected "
                                         f"({pin.role.replace('_', ' ')}); the part is {where}", Severity.HIGH,
                            [report_evidence(report, f"component {ref}", f"pin {number} is on no net"),
                             record_evidence(record, pin, f"connection must_connect, role {pin.role}")],
                            {"pin": number, "role": pin.role, "aspect": "connection requirement",
                             "fitting": fitting.facts(ref), "evidence_status": _status(part, pin)})
        _finish(ev, coverage, "parts with a pin on no net")
        ev.reason = ev.reason.replace("part(s) have", "part(s) with a pin on no net have")
        if not matches:
            ev.reason = "no pin records were given: every part with a pin on no net is a review lead or indeterminate"
        return ev
