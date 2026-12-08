"""Sizing and rating checks from declared operating conditions: R-DER-001, R-I2C-001.

These are the first rules of the second layer of the review. The 1A rules ask
whether the netlist, the BOMs and the variants agree with each other. These
ask whether a part is the right size for where it sits, and for that the
netlist is not enough: it says which rail a capacitor is on, not how many
volts that rail carries. So each rule rests on declarations the engineer
makes, by name, in the review configuration:

* ``rail_voltages``: the lowest and highest voltage each net can reach;
* ``derating_policy``: the limit a rating is compared with;
* ``i2c_buses``: which nets form each bus, its speed mode and, if known, its
  capacitance.

Part ratings (rated voltage, resistance) are read from the library parameters
the netlist export carries for each part. They are what the library says, not
what the datasheet says; a wrong library entry gives a wrong result, and the
evidence of every finding quotes the parameter it used.

Nothing is assumed. A capacitor with a terminal on a net of undeclared
voltage is not judged, and the net is reported so it can be declared. A part
whose rating cannot be read, or is stated twice with different values, is
indeterminate.
"""

from __future__ import annotations

import math
import re
from typing import Mapping

from ..bom import read_quantity
from ..capability import Capability
from ..config import natural_key, refdes_prefix
from ..evidence import EvidenceKind
from ..outcomes import Outcome, Severity
from .base import ReviewInputs, Rule, RuleEvaluation, bom_file_evidence, config_evidence, netlist_evidence

#: Library parameter names that hold a capacitor's rated voltage, as seen in Altium libraries.
VOLTAGE_PARAMETERS = ("Voltage Rating (DC)", "Voltage Rating", "Voltage - Rated", "Rated Voltage", "Voltage")
#: Library parameter names that hold a resistor's resistance.
RESISTANCE_PARAMETERS = ("Resistance", "Value")

_VOLTS = re.compile(r"^(\d*\.?\d+)\s*(k?)\s*V(?:\s*DC|dc)?$")
# The ohm sign does not survive every export: libraries show R, O, Ohm or the sign itself.
_OHMS = re.compile(r"^(\d*\.?\d+)\s*([mkKMG]?)\s*(?:R|O|Ohms?|ohms?|Ω|Ω)$")
_OHM_SCALE = {"": 1.0, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}


def parse_volts(text: str) -> float | None:
    """'100V', '100 V', '6.3V', '2 kV' -> volts. None for anything else."""
    match = _VOLTS.match(text.strip())
    return _finite(float(match.group(1)) * (1000.0 if match.group(2) else 1.0)) if match else None


def parse_ohms(text: str) -> float | None:
    """'10kR', '10kO', '33R', '2.2Ohm', '0mR', '240KO' -> ohms. None for anything else."""
    match = _OHMS.match(text.strip())
    return _finite(float(match.group(1)) * _OHM_SCALE[match.group(2)]) if match else None


def parse_resistance(text: str) -> float | None:
    """The resistance of a resistor from its library text, with or without a unit.

    Used only on parts of a declared resistor class, so a number with no unit
    ("4.7k", "33", "4k7") is a resistance (round 13, item f). The number is
    read by ``bom.read_quantity``, the same reading the BOM value comparison
    rests on, with the same ambiguity rules: "10 K" and "4.7 M", a capital
    letter written apart that may be a tolerance grade, establish nothing
    here either (A-91), and neither does a unit of another dimension or text
    left after the value. "10kO" and "240KO", an ohm sign written as the
    letter O, are read by ``parse_ohms``; there the letter stands against a
    unit, so it is a multiplier.
    """
    ohms = parse_ohms(text)
    if ohms is not None:
        return ohms
    value = read_quantity(text, "ohm", letter_point=True)
    return _finite(float(value)) if value is not None else None


def _finite(value: float) -> float | None:
    """A number text can overflow to infinity, and a comparison with infinity is false either way (A-70)."""
    return value if math.isfinite(value) else None


def read_parameter(parameters: Mapping[str, str], names: tuple[str, ...], parse,
                   conflicts: tuple[str, ...] = ()) -> tuple[float | None, str]:
    """Read one physical quantity that a library may hold under several parameter names.

    Returns (value, description). The value is None when no parameter holds it,
    when one cannot be read, when two of them disagree, or when the exports
    disagreed about any of the names (``conflicts``): another name for the same
    quantity surviving does not settle which export was right (A-57). The
    description says which, quoting the parameters.
    """
    disputed = [name for name in names if name in conflicts]
    if disputed:
        return None, "the exports state " + " / ".join(repr(n) for n in disputed) + " differently"
    found = [(name, parameters[name]) for name in names if parameters.get(name)]
    if not found:
        return None, "no " + " / ".join(repr(n) for n in names) + " parameter"
    parsed = [(name, text, parse(text)) for name, text in found]
    unreadable = [f"{name} = {text[:40]!r}" for name, text, value in parsed if value is None or not math.isfinite(value)]
    if unreadable:
        return None, "cannot read " + "; ".join(unreadable)
    values = {value for _n, _t, value in parsed}
    quoted = "; ".join(f"{name} = {text!r}" for name, text, _v in parsed)
    if len(values) > 1:
        return None, "parameters disagree: " + quoted
    return values.pop(), quoted


class CapacitorVoltageDerating(Rule):
    rule_id = "R-DER-001"
    version = "1.0.0"
    title = "Capacitor voltage stress within the derating policy"
    description = (
        "For every two-terminal capacitor, the largest voltage that can appear across it (from the declared range "
        "of the nets on its two terminals) is compared with its rated voltage from the library. Above the rating "
        "is a High failure; above the declared derating limit is a Medium failure. A capacitor with a terminal on "
        "a net of undeclared voltage is not judged and the net is reported. One limit applies to every capacitor: "
        "per-technology limits are not supported yet. Needs rail_voltages and derating_policy."
    )
    severity = Severity.MEDIUM
    required_capabilities = frozenset({Capability.COMPONENT_PARAMETERS})
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.CONFIG})
    config_keys = ("rail_voltages", "derating_policy", "capacitor_prefixes")

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config = inputs.design, inputs.config
        ev = RuleEvaluation()
        if config.rail_voltages is None:
            return ev.set_level(Outcome.INDETERMINATE, "rail_voltages not declared: the voltage each net can reach is the engineer's to state")
        if config.derating_policy is None:
            return ev.set_level(Outcome.INDETERMINATE, "derating_policy not declared: the limit a rating is compared with is the engineer's to state")
        rails = config.rail_voltages.by_net
        limit = config.derating_policy.capacitor_voltage_ratio_max
        net_of = design.net_of_pin
        undeclared: dict[str, list[str]] = {}
        for ref in sorted(design.components, key=natural_key):
            comp = design.components[ref]
            if refdes_prefix(ref) not in config.capacitor_prefixes:
                continue
            subject = f"refdes:{ref}"
            terminals = [net_of.get((ref, p.number)) for p in comp.pins]
            if len(comp.pins) != 2 or None in terminals:
                ev.indeterminate(subject, f"{ref}: not a two-terminal part with both terminals on a net; not judged")
                continue
            missing = [n for n in terminals if n not in rails]
            if missing:
                for net in dict.fromkeys(missing):
                    undeclared.setdefault(net, []).append(ref)
                continue
            rated, quoted = read_parameter(comp.parameters, VOLTAGE_PARAMETERS, parse_volts, comp.parameter_conflicts)
            if rated is None or rated <= 0:
                ev.indeterminate(subject, f"{ref}: rated voltage not established ({quoted})")
                continue
            a, b = rails[terminals[0]], rails[terminals[1]]
            stress = max(abs(a.max_v - b.min_v), abs(b.max_v - a.min_v)) if a is not b else 0.0
            ratio = stress / rated
            ev.evaluated.add(subject)
            if ratio <= limit:
                continue
            over = ratio > 1.0
            ev.fail(
                subject,
                f"{ref} ({comp.value}): up to {stress:g} V across a {rated:g} V capacitor, {ratio:.0%} of rating "
                + ("(above the rating)" if over else f"(policy limit {limit:.0%})"),
                Severity.HIGH if over else Severity.MEDIUM,
                [netlist_evidence(design, f"component {ref}", f"terminals on {terminals[0]} and {terminals[1]}; {quoted}"),
                 config_evidence(config, "rail_voltages",
                                 f"{a.net} {a.min_v:g} to {a.max_v:g} V; {b.net} {b.min_v:g} to {b.max_v:g} V"),
                 config_evidence(config, "derating_policy", f"capacitor voltage limit {limit:.0%} "
                                                            f"({config.derating_policy.reference})")],
                {"stress_v": stress, "rated_v": rated, "ratio": round(ratio, 4), "nets": terminals},
            )
        for net in sorted(undeclared):
            refs = undeclared[net]
            shown = ", ".join(refs[:8]) + (f" (+{len(refs) - 8} more)" if len(refs) > 8 else "")
            ev.indeterminate(f"net:{net}", f"net {net} has no declared voltage; capacitors not judged: {shown}")
        return ev


#: Rise-time limit, low-level output voltage and the sink current it is specified at, per I2C
#: speed mode (NXP UM10204, I2C-bus specification, table of characteristics of SDA and SCL).
I2C_MODES: dict[str, tuple[float, float, float]] = {
    "standard": (1000e-9, 0.4, 0.003),   # 100 kHz
    "fast": (300e-9, 0.4, 0.003),        # 400 kHz
    "fast_plus": (120e-9, 0.4, 0.020),   # 1 MHz
}
#: Rise time from 30% to 70% of an RC charge: t = R x C x ln(0.7 / 0.3) = 0.8473 x R x C.
RISE_FACTOR = 0.8473
#: Largest series resistance through which a pull-up is taken to reach the far side of a line
#: at all (so that a missing pull-up or a cut-off device can be reported). A larger or
#: unreadable one makes the line indeterminate (A-59).
#:
#: Reaching is not the same as meeting the limits. Any series resistance above zero raises the
#: low level a device sees and slows the edge by an amount that depends on where the
#: capacitance sits, which the declarations do not say. A cut-off per resistor cannot settle
#: that: 100 ohm with a 4.7 k pull-up and 75 pF beyond it gives 305 ns against a 300 ns limit
#: (A-67). So a segment with a fitted series resistor above zero ohm gets no electrical verdict.
SERIES_LINK_MAX_OHM = 100.0


class I2cPullUps(Rule):
    rule_id = "R-I2C-001"
    version = "1.3.0"
    title = "I2C pull-up resistance suits the bus"
    description = (
        "For each declared bus line and each variant, the nets of the line are grouped into segments joined by "
        "fitted series resistors of at most 100 ohm (a larger or unreadable one makes the line indeterminate), and "
        "each segment that holds a pin of a fitted device is judged on the resistors fitted from "
        "it to a rail of declared voltage. The bus is judged powered, with each pull-up rail at its declared "
        "maximum. Fitting must be established: with no BOM, or a BOM that carries no fitting information, the "
        "result is indeterminate. A segment that contains a fitted series resistor above zero ohm is checked for "
        "a pull-up only: its levels and rise time depend on where the capacitance sits and are indeterminate. A segment with no pull-up is a High failure, which also catches a "
        "device cut off from the bus by a series resistor that is not fitted. A pull-up too strong for the sink "
        "current of the declared speed mode, or too weak for the rise time at the declared bus capacitance, is a "
        "Medium failure. Without a declared capacitance the weak side is indeterminate and the message gives the "
        "capacitance the fitted pull-up supports. Limits are those of the I2C-bus specification. Needs i2c_buses "
        "and rail_voltages."
    )
    severity = Severity.MEDIUM
    required_capabilities = frozenset({Capability.COMPONENT_PARAMETERS})
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.CONFIG, EvidenceKind.BOM})
    config_keys = ("i2c_buses", "rail_voltages", "resistor_prefixes", "fitting_from_boms", "non_bom_prefixes")

    def applicability(self, inputs: ReviewInputs) -> tuple[Outcome, str] | None:
        if inputs.config.i2c_buses is not None and not inputs.config.i2c_buses:
            return Outcome.NOT_APPLICABLE, "the configuration declares that the design has no I2C bus"
        return None

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config = inputs.design, inputs.config
        ev = RuleEvaluation()
        if config.i2c_buses is None:
            return ev.set_level(Outcome.INDETERMINATE, "i2c_buses not declared; declare [] if the design has none")
        if config.rail_voltages is None:
            return ev.set_level(Outcome.INDETERMINATE, "rail_voltages not declared: a pull-up is a resistor to a rail of declared voltage")
        if not inputs.boms:
            # Which pull-ups are fitted is a fact about a build. The netlist as drawn is not one (A-58).
            return ev.set_level(Outcome.INDETERMINATE, "no BOM supplied: which pull-ups are fitted is not established")
        rails = config.rail_voltages.by_net
        net_of = design.net_of_pin
        builds: list[tuple[str, set[str], set[str], object]] = []
        for bom in inputs.boms:
            if not bom.dnp_known:
                ev.indeterminate(f"variant:{bom.variant}", f"BOM {bom.variant} carries no fitting information (no DNP or "
                                 "Fitted column, and no fitting_from_boms declaration), so its pull-ups cannot be judged",
                                 [bom_file_evidence(bom, "no DNP column")])
                continue
            state = bom.dnp_state()
            builds.append((bom.variant, {r for r, s in state.items() if s is True},
                           {r for r, s in state.items() if s is None}, bom))
        resistors = [(ref, [net_of.get((ref, p.number)) for p in design.components[ref].pins])
                     for ref in sorted(design.components, key=natural_key)
                     if refdes_prefix(ref) in config.resistor_prefixes and len(design.components[ref].pins) == 2]
        for bus in config.i2c_buses:
            rise, v_low, i_sink = I2C_MODES[bus.mode]
            for line, nets in (("SCL", bus.scl), ("SDA", bus.sda)):
                on_line = set(nets)
                links: list[tuple[str, str, str, float | None, str]] = []  # series resistors: (refdes, net, net, ohms, quoted)
                pulls: list[tuple[str, str, str, float | None, str]] = []  # (refdes, line net, rail, ohms, quoted)
                for ref, ends in resistors:
                    if None in ends or ends[0] == ends[1]:
                        continue
                    if ends[0] in on_line and ends[1] in on_line:
                        ohms, quoted = read_parameter(design.components[ref].parameters, RESISTANCE_PARAMETERS,
                                                      parse_resistance, design.components[ref].parameter_conflicts)
                        links.append((ref, ends[0], ends[1], ohms, quoted))
                    elif ends[0] in on_line or ends[1] in on_line:
                        here, rail = (ends[0], ends[1]) if ends[0] in on_line else (ends[1], ends[0])
                        if rail in rails and rails[rail].max_v > 0:  # a rail that can be off still pulls up when on
                            ohms, quoted = read_parameter(design.components[ref].parameters, RESISTANCE_PARAMETERS,
                                                          parse_resistance, design.components[ref].parameter_conflicts)
                            pulls.append((ref, here, rail, ohms, quoted))
                # A device is a part with more than one pin that is not a resistor; a one-pin part is a test point.
                all_devices = {net: sorted(((n.refdes, f"{n.refdes}.{n.pin}") for n in design.nets[net].nodes
                                            if len(design.components[n.refdes].pins) > 1
                                            and refdes_prefix(n.refdes) not in config.resistor_prefixes),
                                           key=lambda d: natural_key(d[0]))
                               for net in nets}
                for variant, not_fitted, unknown, bom in builds:
                    base = f"variant:{variant}:bus:{bus.name}:{line}"
                    # A device that is not fitted in this variant needs no pull-up.
                    devices = {net: [label for ref, label in found if ref not in not_fitted]
                               for net, found in all_devices.items()}
                    unsure = sorted({ref for ref, *_ in links if ref in unknown}, key=natural_key)
                    if unsure:
                        ev.indeterminate(base, f"variant {variant}, bus {bus.name} {line}: fitting unknown for series "
                                               f"resistor {', '.join(unsure)}, so the line's segments cannot be told apart")
                        continue
                    beyond = [f"{ref} ({quoted})" for ref, _a, _b, ohms, quoted in links
                              if ref not in not_fitted and (ohms is None or ohms > SERIES_LINK_MAX_OHM)]
                    if beyond:
                        ev.indeterminate(base, f"variant {variant}, bus {bus.name} {line}: series resistor "
                                               f"{'; '.join(beyond)} is not established as {SERIES_LINK_MAX_OHM:g} ohm or less, "
                                               "which is outside what this rule calculates")
                        continue
                    group = {net: net for net in nets}

                    def root(net: str) -> str:
                        while group[net] != net:
                            net = group[net]
                        return net

                    for ref, a, b, _link_ohms, _link_text in links:
                        if ref not in not_fitted:
                            group[max(root(a), root(b))] = min(root(a), root(b))
                    segments: dict[str, list[str]] = {}
                    for net in nets:
                        segments.setdefault(root(net), []).append(net)
                    with_devices = sorted((seg for seg in segments.values() if any(devices[n] for n in seg)),
                                          key=lambda seg: (-sum(len(devices[n]) for n in seg), sorted(seg)))
                    if not with_devices:
                        ev.indeterminate(base, f"variant {variant}, bus {bus.name} {line}: no device pin is on the declared nets")
                        continue
                    open_links = [ref for ref, *_ in links if ref in not_fitted]
                    for index, segment in enumerate(with_devices):
                        subject = base if index == 0 else f"{base}:segment:{sorted(segment)[0]}"
                        where = f"bus {bus.name} {line}" + ("" if len(with_devices) == 1 else f" segment {', '.join(sorted(segment))}")
                        pins = [pin for net in segment for pin in devices[net]]
                        all_pulls = [p for p in pulls if p[1] in segment]
                        fitted = [p for p in all_pulls if p[0] not in not_fitted]
                        unsure = [p[0] for p in fitted if p[0] in unknown]
                        unread = [f"{p[0]} ({p[4]})" for p in fitted if p[3] is None or p[3] <= 0]
                        evidence = [netlist_evidence(design, f"nets {', '.join(sorted(segment))}",
                                                     f"device pins {', '.join(pins)}; pull-ups: "
                                                     + (", ".join(f"{p[0]} to {p[2]} ({p[4]})" for p in fitted) or "none")),
                                    config_evidence(config, f"i2c_buses.{bus.name}",
                                                    f"{bus.mode} mode; capacitance "
                                                    f"{'not declared' if bus.capacitance_pf is None else f'{bus.capacitance_pf:g} pF'}")]
                        if bom is not None and bom.dnp_known:
                            evidence.append(_bom_note(bom, [p[0] for p in all_pulls if p[0] in not_fitted] + open_links))
                        if unsure:
                            ev.indeterminate(subject, f"variant {variant}, {where}: fitting unknown for pull-up {', '.join(unsure)}")
                            continue
                        if unread:
                            ev.indeterminate(subject, f"variant {variant}, {where}: resistance not established for "
                                                      f"{'; '.join(unread)}")
                            continue
                        if not fitted:
                            ev.evaluated.add(subject)
                            gone = [p[0] for p in all_pulls]
                            why = (f" ({', '.join(gone)} not fitted)" if gone else
                                   f" (cut off from the rest of the line: {', '.join(open_links)} not fitted)"
                                   if open_links and len(with_devices) > 1 else "")
                            ev.fail(subject, f"variant {variant}: {where} ({', '.join(pins)}) has no pull-up fitted{why}",
                                    Severity.HIGH, evidence, {"pullups": [], "not_fitted": gone, "open_links": open_links})
                            continue
                        r_eff = 1.0 / sum(1.0 / p[3] for p in fitted)
                        in_series = [(ref, ohms) for ref, a, b, ohms, _text in links
                                     if ref not in not_fitted and a in segment and b in segment and ohms]
                        if in_series:
                            total = sum(ohms for _ref, ohms in in_series)
                            lumped = rise / (RISE_FACTOR * (r_eff + total))
                            ev.indeterminate(
                                subject,
                                f"variant {variant}: {where} has a pull-up of {_ohms(r_eff)} "
                                f"({', '.join(p[0] for p in fitted)}) and {total:g} ohm in series "
                                f"({', '.join(ref for ref, _o in in_series)}). Levels and rise time with series resistance "
                                "depend on where the capacitance sits and are not calculated. As an estimate only, with all "
                                f"the capacitance beyond the series resistance the {rise * 1e9:g} ns rise time of {bus.mode} "
                                f"mode is met up to {lumped * 1e12:.0f} pF",
                                evidence, {"pullups": [p[0] for p in fitted], "r_effective_ohm": round(r_eff, 3),
                                           "series_ohm": total, "series": [ref for ref, _o in in_series]})
                            continue
                        v_rail = max(rails[p[2]].max_v for p in fitted)
                        r_min = (v_rail - v_low) / i_sink
                        c_supported = rise / (RISE_FACTOR * r_eff)
                        context = {"pullups": [p[0] for p in fitted], "r_effective_ohm": round(r_eff, 3),
                                   "r_min_ohm": round(r_min, 3), "supported_capacitance_pf": round(c_supported * 1e12, 1)}
                        parts = ", ".join(p[0] for p in fitted)
                        if r_eff < r_min:
                            ev.evaluated.add(subject)
                            ev.fail(subject, f"variant {variant}: {where} pull-up is {_ohms(r_eff)} ({parts}); "
                                             f"{bus.mode} mode needs at least {_ohms(r_min)} so a device can pull the line to "
                                             f"{v_low:g} V at {i_sink * 1e3:g} mA from {v_rail:g} V",
                                    self.severity, evidence, context)
                            continue
                        if bus.capacitance_pf is None:
                            ev.indeterminate(subject, f"variant {variant}: {where} pull-up is {_ohms(r_eff)} ({parts}), "
                                                      f"which meets the {rise * 1e9:g} ns rise time of {bus.mode} mode up to "
                                                      f"{c_supported * 1e12:.0f} pF; the bus capacitance is not declared",
                                             evidence, context)
                            continue
                        ev.evaluated.add(subject)
                        r_max = rise / (RISE_FACTOR * bus.capacitance_pf * 1e-12)
                        if r_eff > r_max:
                            ev.fail(subject, f"variant {variant}: {where} pull-up is {_ohms(r_eff)} ({parts}); at "
                                             f"{bus.capacitance_pf:g} pF, {bus.mode} mode needs {_ohms(r_max)} or less to meet "
                                             f"the {rise * 1e9:g} ns rise time",
                                    self.severity, evidence, {**context, "r_max_ohm": round(r_max, 3)})
        return ev


def _ohms(value: float) -> str:
    return f"{value / 1e3:.3g} k" if value >= 1000 else f"{value:.3g} ohm"


def _bom_note(bom, removed: list[str]):
    return bom_file_evidence(bom, "resistors of this line not fitted: "
                             + (", ".join(bom.fitting_fact(r) for r in dict.fromkeys(removed)) or "none"))
