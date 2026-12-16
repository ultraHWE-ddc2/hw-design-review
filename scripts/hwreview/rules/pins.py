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

from dataclasses import dataclass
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


def _raise(ev: RuleEvaluation, fitting: "Fitting", ref: str, subject: str, message: str, severity: Severity,
           evidence: list[Evidence], context: dict) -> None:
    """Raise a finding on a pin, when some variant is established to fit the part.

    A finding says a build has a defect. Where no variant is established to
    fit the part, the same observation is made as an indeterminate result
    that says why it is not a finding (A-100, and the same pattern in the
    other two pin rules, found by our own probe).
    """
    if fitting.established(ref):
        ev.fail(subject, message, severity, evidence, context)
    else:
        ev.indeterminate(subject, f"{message}. Not raised as a finding: whether any variant fits the part is not "
                                  f"established ({fitting.describe(ref)})", evidence,
                         {**context, "case": "fitting not established"})


def _no_build(ev: RuleEvaluation, fitting: "Fitting", ref: str) -> bool:
    """Leave a part no variant fits unjudged, and say so. True when the part was left out."""
    if not fitting.never_fitted(ref):
        return False
    ev.skip(f"refdes:{ref}", f"no variant fits the part ({fitting.describe(ref)}): its pins are not judged")
    return True


def _endpoint(limit: PinLimit, end: str) -> str:
    """One end of one limit, as the aspect a pass verifies and a finding is about.

    It names the limit itself: kind, end, value and reference pin. A finding
    that 36 V exceeds a 30 V maximum is closed by a run that compared against
    that 30 V maximum and found it kept. A record changed to say 40 V, or to
    give no upper end, verifies another aspect or none: the requirement was
    changed, not met, and the finding stays open until someone records that
    decision (review round 15, A-97).
    """
    value = limit.max_v if end == "upper" else limit.min_v
    word = "absolute maximum" if limit.kind == "absolute_maximum" else "recommended range"
    return f"{word}, {end} limit {value:g} V against pin {limit.reference}"


#: What a pass on a pin of R-CONN-004 verifies when the pin is wired: only that a pin of another part is on
#: its net. Not what the pin is wired to.
CONNECTED = "connected to another part"
#: And what it verifies when the pin is open and the record allows that. A different aspect on purpose: a
#: finding that a pin must be connected is not closed by a record changed to say it need not be.
OPEN_ALLOWED = "open pin allowed by the record"


@dataclass(frozen=True)
class SupplyRequirement:
    """What a record states that makes zero volts across a supply input a violation, if it states it."""

    established: bool
    reason: str = ""  # why not, when it is not
    reference: str | None = None  # the pin the supply's operating voltage is measured against
    limit: PinLimit | None = None  # the recommended range that applies always and has a minimum above zero


def supply_requirement(pin: RecordPin) -> SupplyRequirement:
    """Whether the record says this supply input needs a voltage at all times, and against which pin.

    A supply input on its reference's net is a contradiction only if the
    record says the pin must be connected, gives it a recommended minimum
    above zero that applies always, and refers that minimum to one pin. A pin
    the datasheet lets you ground when its block is unused, or one whose
    range depends on a mode, states no such requirement; and a part can have
    more than one ground pin, so "the part's ground" is not a reference
    (review round 15, A-101).
    """
    if pin.connection == "state_dependent":
        return SupplyRequirement(False, f"the record makes this pin's connection depend on: {pin.condition}")
    if pin.connection != "must_connect":
        return SupplyRequirement(False, "the record lets this pin be left unused")
    always = [l for l in pin.limits if l.kind == "recommended" and l.duration == "continuous"
              and l.applies_when.strip().casefold() == "always" and l.min_v is not None and l.min_v > 0]
    if not always:
        return SupplyRequirement(False, "the record states no minimum operating voltage for it that applies always")
    if len({l.reference for l in always}) != 1:
        return SupplyRequirement(False, "the record refers its operating voltage to more than one pin")
    limit = min(always, key=lambda l: l.min_v)
    return SupplyRequirement(True, "", limit.reference, limit)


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

    def established(self, ref: str) -> bool:
        """Some variant fits the part, by an established statement. Unknown fitting is not that (A-100)."""
        if not self._states:
            return self._design.components[ref].dnp is False
        return bool(self.of(ref)[0])

    def never_fitted(self, ref: str) -> bool:
        """Every variant leaves the part out, by an established statement."""
        if not self._states:
            return self._design.components[ref].dnp is True
        fitted, _absent, unknown = self.of(ref)
        return not fitted and not unknown

    def company(self, ref: str, others: Iterable[str]) -> tuple[list[str], list[str]]:
        """Builds that fit ``ref`` and none of ``others``, and builds that fit ``ref`` where that is not known.

        A pin is connected to another part in a build only when the build has
        that part. Two lists of variant names are returned: the builds in
        which every part of ``others`` is established as not fitted, and the
        builds in which none is established as fitted and at least one is of
        unknown fitting. A build that is not established to fit ``ref`` is in
        neither (own probe of the A-96 and A-100 fixes).
        """
        others = sorted(set(others))
        states = self._states or [("the design as drawn", {r: self._design.components[r].dnp for r in [ref, *others]})]
        absent: list[str] = []
        unknown: list[str] = []
        for variant, state in states:
            if state.get(ref) is not False:
                continue
            theirs = [state.get(other) for other in others]
            if any(fitting is False for fitting in theirs):
                continue
            (unknown if any(fitting is None for fitting in theirs) else absent).append(variant)
        return absent, unknown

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
    version = "0.3.0"
    title = "Pin-record contradictions: supply, ground and do-not-connect pins"
    description = (
        "For every part with a pin record, three contradiction checks. (1) A supply input that the record says "
        "must be connected and needs a voltage at all times (a recommended minimum above zero that applies always, "
        "referred to one pin), on the same net as that reference pin or on a net declared at the same fixed voltage "
        "as its net, is a High failure: there is no voltage across the supply. A supply input the record lets be "
        "unused, makes state-dependent, or gives no always-applicable minimum is not judged this way; on the net of "
        "one of the part's ground pins it is indeterminate. (2) A pin the datasheet says must not be connected, sharing "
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
        fitting = Fitting(inputs)
        coverage = Coverage()
        for ref in sorted(design.components, key=natural_key):
            part = matches[ref]
            coverage.add(part)
            record = part.record
            if record is None or _no_build(ev, fitting, ref):
                continue
            library_types = {p.number: p.type for p in design.components[ref].pins}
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
                    need = supply_requirement(pin)
                    reference = record.pins.get(need.reference) if need.reference else None
                    reference_net = net_of.get((ref, reference.number)) if reference is not None else None
                    same_net = reference is not None and reference_net == net
                    level = (reference_net is not None and not same_net and declared is not None and reference_net in rails
                             and declared.min_v == declared.max_v == rails[reference_net].min_v == rails[reference_net].max_v)
                    beside = [g for g in record.pins.values() if g.role == "ground" and net_of.get((ref, g.number)) == net]
                    if need.established and (same_net or level):
                        failed = True
                        where = (f"both are on net {net}" if same_net else
                                 f"net {net} and net {reference_net} are both declared at {declared.min_v:g} V")
                        _raise(ev, fitting, ref, subject, f"{label} is a supply input that needs at least {need.limit.min_v:g} V against "
                                         f"{_pin_label(ref, reference)} at all times ({_limit_phrase(pin, need.limit).rstrip(',')}), "
                                         f"and {where}: there is no voltage across the supply", Severity.HIGH,
                                [netlist_evidence(design, f"net {net}", f"{ref}.{number} is on this net"),
                                 netlist_evidence(design, f"net {reference_net}", f"{ref}.{reference.number} is on this net"),
                                 record_evidence(record, pin, f"role supply_input; {need.limit.describe()}, applies always, "
                                                              f"referred to pin {reference.number}"),
                                 *([config_evidence(config, "rail_voltages", f"{net} and {reference_net} both {declared.min_v:g} V")]
                                   if level else [])],
                                {"net": net, "aspect": f"supply against pin {reference.number}", "reference_pin": reference.number,
                                 **status})
                    elif not need.established and beside:
                        # Seen, and not judged: nothing the record states makes this a violation.
                        undecided.append(f"is a supply input on the same net ({net}) as the part's ground pin "
                                         f"{_pin_label(ref, beside[0])}; whether that is a violation is not established: "
                                         f"{need.reason}")
                    elif net not in supplies and declared is None:
                        # Not declared either way. That contradicts nothing: the net may be a supply
                        # behind a filter or a switch. It is not established, so it is not a pass, and
                        # the engineer is told which declaration settles it.
                        undecided.append(f"is a supply input on net {net}, which is not in supply_nets and has no declared "
                                         "voltage; declare the net if it is a supply")
                    elif not need.established:
                        pass  # on a declared net, and the record states nothing this check could contradict
                    elif reference_net is None:
                        undecided.append(f"is a supply input referred to {_pin_label(ref, reference)}, which is on no net")
                    elif net not in supplies and reference_net not in rails:
                        undecided.append(f"is a supply input on net {net}; the net of its reference pin "
                                         f"{_pin_label(ref, reference)} has no declared voltage, so the two cannot be compared")
                    else:
                        aspects.append(f"supply against pin {reference.number}")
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
                        _raise(ev, fitting, ref, subject, f"{label} must not be connected, and it is on net {net} with "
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
    version = "0.3.0"
    title = "Pin voltage limits against the declared rail voltages"
    description = (
        "For every pin with a continuous voltage limit in its pin record, on a net whose voltage range the engineer "
        "declared (rail_voltages): the range is compared with each limit. Outside an absolute maximum is a High "
        "failure; above the upper end of a recommended range is a Medium failure. A pass names each end of each "
        "limit it compared, with its value and reference pin, and is a pass for those only: a finding about one "
        "limit is closed only by a run that compared against that same limit, so a record changed to another value "
        "or to no upper end does not close it. Not compared, and said so on every "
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
        unjudged: dict[tuple[str, tuple[str, ...]], list[str]] = {}  # (part, reasons) -> pins
        for ref in sorted(design.components, key=natural_key):
            part = matches[ref]
            coverage.add(part)
            record = part.record
            if record is None or _no_build(ev, fitting, ref):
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
                    # Each end that exists is compared, and named. An end the record does not give
                    # is not compared and verifies nothing (A-97).
                    upper = _endpoint(limit, "upper") if limit.max_v is not None else None
                    lower = _endpoint(limit, "lower") if absolute and limit.min_v is not None else None
                    compared += [aspect for aspect in (upper, lower) if aspect]
                    if not absolute and limit.min_v is not None:
                        # The lower end of a recommended range is where the part starts to work, not a
                        # stress limit: a rail that can be off does not violate it. Whether the rail is
                        # high enough when on needs the off state told apart from the operating state,
                        # which a declared range does not do. So it is named as not compared.
                        not_compared.append(f"the recommended minimum of {limit.min_v:g} V (operating range)")
                    over = upper is not None and high > limit.max_v
                    under = lower is not None and low < limit.min_v
                    if absolute and over:
                        over_absolute = True
                    if over and (absolute or not over_absolute):  # a recommended maximum is not reported on top of an absolute one
                        violations.append((limit, upper, "exceeded"))
                    if under:
                        violations.append((limit, lower, "undercut"))
                if violations:
                    worst = violations[0][0]  # absolute maxima are sorted first
                    absolute = worst.kind == "absolute_maximum"
                    ev.evaluated.add(subject)
                    _raise(ev, fitting, ref, subject, f"{label}: {how}; "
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
                    # One line per part and reason, not one per pin: a mode-dependent limit on every
                    # supply pin of a large part is one thing to know, not twenty (review round 15).
                    unjudged.setdefault((ref, tuple(unresolved)), []).append(f"{number} ({pin.name})" if pin.name else number)
                elif compared:
                    aspects = list(dict.fromkeys(compared))
                    _settle(ev, subject, part, aspects)
                    if not_compared:
                        ev.note(subject, f"{label} on net {net}: within its " + "; ".join(aspects) + ". Not compared: "
                                         + "; ".join(not_compared), tuple(n.split(" (")[0].split(" of ")[0] for n in not_compared))
        for (ref, reasons), pins in sorted(unjudged.items(), key=lambda item: (natural_key(item[0][0]), item[0][1])):
            shown = ", ".join(pins[:12]) + (f" (+{len(pins) - 12} more)" if len(pins) > 12 else "")
            ev.indeterminate(f"refdes:{ref}:limits", f"{ref}: {len(pins)} pin(s) on declared nets not judged ({shown}): "
                                                     + "; ".join(reasons), context={"pins": len(pins)})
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
    version = "0.4.0"
    title = "Pins on no net"
    description = (
        "Every pin of every part that is on no net, from the complete pin list in the EDIF export. With a pin "
        "record, a pin alone on a net that holds no other pin counts as open too: being listed on a net is not "
        "being connected. An open pin that must be connected is a High failure when some variant is established to "
        "fit the part; indeterminate when fitting is unknown; not judged when no variant fits it. A pin that may be "
        "unused, has no internal connection or must not be connected is in order, on an approved record; a "
        "state-dependent pin is indeterminate. A wired pin verifies only that a pin of another part is on its "
        "net, in every build that fits this part, and not what it is wired to. A must-connect pin whose net holds "
        "only parts that some such build leaves out is a failure for that build, and indeterminate where their "
        "fitting is unknown; a pin tied only to other pins of its own part is indeterminate when it must "
        "be connected. Without a record nothing is a failure. Two cases are review leads, "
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
            # Being listed on a net is not being connected: a net that holds only this pin connects
            # it to nothing. Where a record states a requirement, such a pin is as open as a pin on
            # no net (review round 15, A-96). Without a record a single-pin net is R-CONN-001's.
            alone = sorted((p for p in inventory if (ref, p) in net_of and len(design.nets[net_of[(ref, p)]].nodes) < 2),
                           key=natural_key) if record is not None else []
            open_pins = sorted(set(loose) | set(alone), key=natural_key)
            # A net that holds two or more pins, all of this part: the pin is tied to its own part
            # and to nothing else. That can be what the datasheet asks (an output fed back to an
            # input) or two floating pins tied together. It is neither verified nor failed (own
            # probe of the A-96 fix).
            own_only = sorted((p for p in inventory if (ref, p) in net_of and p not in alone
                               and all(n.refdes == ref for n in design.nets[net_of[(ref, p)]].nodes)),
                              key=natural_key) if record is not None else []
            # A pin is connected to another part in a build only when the build has that part. For
            # each pin that shares its net with other parts: the builds that fit this part and none
            # of them, and the builds where that is not known (own probe of the A-96 and A-100 fixes).
            unbuilt: dict[str, tuple[list[str], list[str], list[str]]] = {}
            if record is not None:
                for p in inventory:
                    if (ref, p) not in net_of or p in alone or p in own_only:
                        continue
                    others = sorted({n.refdes for n in design.nets[net_of[(ref, p)]].nodes if n.refdes != ref}, key=natural_key)
                    absent_in, unknown_in = fitting.company(ref, others)
                    if absent_in or unknown_in:
                        unbuilt[p] = (others, absent_in, unknown_in)
            if not open_pins and not own_only and not unbuilt:
                ev.evaluated.add(subject)
                if record is not None:
                    # That a pin shares its net with another pin is read from the exports, not from
                    # the record, so it holds whatever stands behind the record. It lets a finding on
                    # a pin that has since been wired close. It says nothing about what the pin is
                    # wired to.
                    for p in inventory:
                        ev.evaluated.add(f"{subject}:pin:{p}")
                        ev.verify(f"{subject}:pin:{p}", (CONNECTED,))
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
                pin = record.pins[number]
                label = _pin_label(ref, pin)
                if number in own_only:
                    if pin.connection == "must_connect":
                        ev.indeterminate(pin_subject, f"{label} must be connected, and its net ({net_of[(ref, number)]}) holds "
                                                      f"only other pins of {ref}. Whether that connects it to anything is "
                                                      "not established")
                    else:
                        ev.evaluated.add(pin_subject)
                    continue
                if number in unbuilt:
                    others, absent_in, unknown_in = unbuilt[number]
                    net = net_of[(ref, number)]
                    names = ", ".join(others)
                    on_net = netlist_evidence(design, f"net {net}", f"{ref}.{number} and pins of {names} are on this net")
                    if pin.connection != "must_connect":
                        ev.evaluated.add(pin_subject)  # nothing is required of it, and nothing is verified
                    elif absent_in:
                        ev.evaluated.add(pin_subject)
                        ev.fail(pin_subject, f"{label} is on net {net} with {names} and nothing else, and in "
                                             f"{', '.join(absent_in)} {ref} is fitted and {names} "
                                             f"{'is' if len(others) == 1 else 'are'} not: there the pin is connected to "
                                             f"nothing, and {pin.authority()} requires it to be connected "
                                             f"({pin.role.replace('_', ' ')})", Severity.HIGH,
                                [on_net, record_evidence(record, pin, f"connection must_connect, role {pin.role}")],
                                {"pin": number, "role": pin.role, "aspect": CONNECTED, "case": "the rest of the net is not fitted",
                                 "others": others, "variants": absent_in, "fitting": fitting.facts(ref),
                                 "evidence_status": _status(part, pin)})
                    else:
                        ev.indeterminate(pin_subject, f"{label} must be connected, and its net ({net}) holds only {names}, "
                                                      f"whose fitting is not established in {', '.join(unknown_in)}. Whether "
                                                      "the pin is connected to anything there is not established",
                                         [on_net], {"pin": number, "case": "the rest of the net is of unknown fitting",
                                                    "others": others, "variants": unknown_in})
                    continue
                if number not in open_pins:
                    # Shares its net with a pin of another part, fitted in every build that fits this
                    # one: a fact of the exports and the BOMs.
                    ev.evaluated.add(pin_subject)
                    ev.verify(pin_subject, (CONNECTED,))
                    continue
                how = ("is on no net" if number in loose else
                       f"is alone on net {net_of[(ref, number)]}, which holds no other pin")
                seen = report_evidence(report, f"component {ref}", f"pin {number} {how.replace('is ', '', 1)}")
                if pin.connection == "state_dependent":
                    ev.indeterminate(pin_subject, f"{label} {how}; the record says that depends on: {pin.condition}")
                elif pin.connection != "must_connect":
                    _settle(ev, pin_subject, part, (OPEN_ALLOWED,))
                elif never:
                    ev.skip(pin_subject, f"{label} {how} and must be connected, and no variant fits the part "
                                         f"({where}): not judged")
                elif not fitting.established(ref):
                    # The pin is open and the record requires it connected. Whether any build has the
                    # part is not established, and a finding is a statement about a build (A-100).
                    ev.indeterminate(pin_subject, f"{label} {how}, and {pin.authority()} requires it to be connected "
                                                  f"({pin.role.replace('_', ' ')}). Not raised as a finding: whether any "
                                                  f"variant fits the part is not established ({where})",
                                     [seen, record_evidence(record, pin, f"connection must_connect, role {pin.role}")],
                                     {"pin": number, "case": "fitting not established", "fitting": fitting.facts(ref)})
                else:
                    ev.evaluated.add(pin_subject)
                    ev.fail(pin_subject, f"{label} {how}, and {pin.authority()} requires it to be connected "
                                         f"({pin.role.replace('_', ' ')}); the part is {where}", Severity.HIGH,
                            [seen, record_evidence(record, pin, f"connection must_connect, role {pin.role}")],
                            {"pin": number, "role": pin.role, "aspect": CONNECTED,
                             "fitting": fitting.facts(ref), "evidence_status": _status(part, pin)})
        _finish(ev, coverage, "parts with a pin on no net")
        ev.reason = ev.reason.replace("part(s) have", "part(s) with a pin on no net have")
        if not matches:
            ev.reason = "no pin records were given: every part with a pin on no net is a review lead or indeterminate"
        return ev
