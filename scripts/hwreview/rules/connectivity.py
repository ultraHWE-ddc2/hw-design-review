"""Connectivity rules on the typed netlist: R-CONN-001 to R-CONN-003.

Drive analysis (R-CONN-002 and R-VAR-002), as revised after review rounds 3
to 7. Principle: nothing is assumed; see references/rules_1A.md.

* **Sources.** A pin of type output or power_out; an available rail; a pin or
  net in ``declared_sources``, while the parts it depends on are fitted.
* **Rails.** A ``supply_nets`` entry or a net exported as power/ground. An
  external rail is available as declared. Any other rail is available while
  one of its source parts is fitted *and every input rail of that part is
  available*, resolved to a fixed point so availability chains through
  regulators, beads and links. A source's input rails are the other rails its
  power or passive pins sit on, unless the rail states ``supplied_from``. A
  supply pin of the source on a net that is not a rail, or no identifiable
  input at all, is an unknown requirement and leaves the rail unresolved.
* **Conditional drivers** (bidirectional, tri_state, open_collector,
  open_emitter) do not establish drive by themselves: a pin able to drive is
  not evidence it drives in the reviewed state. The net needs a pull or a
  declaration (with a reason) in ``declared_sources``.
* **Pulls.** A two-pin resistor whose other terminal sits on a sourced net
  (other than this one) sources this net. Pulls are followed to a fixed point.
* **Unresolved.** Conditional drivers without a pull, power_in or ambiguous
  power pins on an undeclared supply, connector pins not declared, resistor
  networks, untyped pins, resistors to unresolved nets, and a declared supply
  whose every internal source (output/power_out pin) is removed in this
  variant: a rail name alone does not survive the loss of its regulator.

Each sourced net records its **source path**: the parts its drive depends on.
R-VAR-002 bounds parts with unknown fitting: a net passes only if it is still
driven with every unknown part treated as not fitted (A-41).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from ..capability import Capability
from ..config import ReviewConfig, natural_key, refdes_prefix
from ..design import Design, Node
from ..evidence import EvidenceKind
from ..outcomes import Severity
from .base import ReviewInputs, Rule, RuleEvaluation, netlist_evidence

SOURCE_TYPES = frozenset({"output", "power_out"})
CONDITIONAL_TYPES = frozenset({"bidirectional", "tri_state", "open_collector", "open_emitter"})
UNKNOWN_TYPES = frozenset({None, "unspecified"})
SUPPLY_LOAD_TYPES = frozenset({"power_in", "power"})
#: Pin types through which a rail's source part takes its own supply (a regulator's input and
#: ground pins, the far side of a ferrite bead or link).
INPUT_RAIL_PIN_TYPES = frozenset({"power_in", "power", "passive"})
DRIVE_CONFIG_KEYS = ("supply_nets", "declared_sources", "resistor_prefixes", "connector_prefixes", "non_driving_prefixes")


@dataclass(frozen=True)
class DriveMap:
    """Per-net drive state for one set of fitted parts."""

    sourced: dict[str, str]  # net -> why it is sourced
    source_path: dict[str, frozenset[str]]  # net -> parts its drive depends on
    unresolved: dict[str, list[str]]  # net -> what might drive it but is not established
    fitted_nodes: dict[str, list[Node]]


def _rail_states(
    design: Design, config: ReviewConfig, excluded: set[str], variant: str | None
) -> tuple[dict[str, str], dict[str, frozenset[str]], dict[str, list[str]]]:
    """Which rails are available, why, and what each one depends on.

    Returns (sourced, path, unresolved) for every rail: nets declared in
    ``supply_nets`` and nets exported as power or ground. A rail fed by a part
    is available only when that part is fitted and each of the part's own
    input rails is available, so the loss of an upstream rail or regulator
    carries downstream (Fable review F-5). Rails that feed each other in a loop
    never become available and are reported unresolved.
    """
    rails = config.supply_by_net
    rail_set = {n for n, net in design.nets.items() if n in rails or net.kind in ("power", "ground")}
    sourced: dict[str, str] = {}
    path: dict[str, frozenset[str]] = {}
    unresolved: dict[str, list[str]] = {}
    candidates: dict[str, list[str]] = {}  # rail -> its source parts
    for name in sorted(rail_set):
        rail = rails.get(name)
        if rail is not None and rail.external:
            if rail.available_in(variant):
                sourced[name] = f"declared external supply: {rail.reason}"
                path[name] = frozenset()
            else:
                unresolved[name] = [f"declared external supply {name} is not supplied in variant {variant}"]
            continue
        detected = {n.refdes for n in design.nets[name].nodes if design.pin(n).type in SOURCE_TYPES}
        parts = sorted(detected | set(rail.sources if rail else ()), key=natural_key)
        if parts:
            candidates[name] = parts
        else:
            # The export says this is a power or ground net; it does not say the net is powered.
            unresolved[name] = [f"how {name} is powered is not declared; give its sources or an external "
                                "supply in supply_nets"]

    rails_sourced_by: dict[str, set[str]] = {}
    for name, parts in candidates.items():
        for part in parts:
            rails_sourced_by.setdefault(part, set()).add(name)

    def input_rails(part: str, name: str) -> tuple[set[str], list[str]]:
        """The rails ``part`` needs in order to deliver ``name``, and what could not be established.

        An explicit ``supplied_from`` is taken as stated. Otherwise the inference must account
        for every pin that could be a supply input, or it is not complete:

        * a supply pin on an undeclared net, or left unconnected, is an unknown requirement,
          never "needs nothing" (Astra A-48);
        * a passive or untyped pin on a net that is not a rail could be a supply input the
          symbol does not type as one, so it is unknown as well. Finding one input (ground,
          say) does not show that all were found (Astra A-51). A regulator with a passive
          feedback pin therefore needs ``supplied_from`` stated;
        * a part with no input identified at all is unknown too;
        * a pin on a rail the part itself supplies is its output only when it is the one
          candidate there. An explicit supply input on that rail is a circular dependency, and
          one of several untyped pins may be an input (Astra A-72).
        """
        rail = rails.get(name)
        if rail is not None and rail.supplied_from is not None:
            return set(rail.supplied_from), []
        comp = design.components.get(part)
        needs: set[str] = set()
        unknown: list[str] = []
        for pin in comp.pins if comp else ():
            if pin.type not in INPUT_RAIL_PIN_TYPES and pin.type not in UNKNOWN_TYPES:
                continue
            other = design.net_of_pin.get((part, pin.number))
            if other is not None and other in rails_sourced_by[part]:
                # A pin on a rail this part supplies. The one such pin is its output, by the
                # engineer's declaration that the part sources the rail. Anything else is not
                # assumed to be an output (A-72): an explicit supply input there is a circular
                # dependency, and one of several untyped candidates may be a sense or supply input.
                on_rail = [p for p in comp.pins if design.net_of_pin.get((part, p.number)) == other]
                explicit_output = any(p.type in SOURCE_TYPES for p in on_rail)
                candidates = [p for p in on_rail if p.type in INPUT_RAIL_PIN_TYPES or p.type in UNKNOWN_TYPES]
                if pin.type == "power_in":
                    unknown.append(f"supply input pin {part}.{pin.number} is on {other}, a rail this part supplies: a part "
                                   "is not established as powered from its own output; state supplied_from")
                elif explicit_output or len(candidates) > 1:
                    unknown.append(f"{pin.type or 'untyped'} pin {part}.{pin.number} is on {other}, a rail this part "
                                   "supplies, and may be an input (sense, feedback or supply) and not the output; "
                                   "state supplied_from")
                continue
            if other in rail_set:
                needs.add(other)
            elif pin.type in SUPPLY_LOAD_TYPES:
                where = f"on {other}, which is not a declared supply net" if other else "unconnected"
                unknown.append(f"supply pin {part}.{pin.number} is {where}")
            else:
                # On an undeclared net, or unconnected: either way it may be the supply input (A-65).
                where = f"is on {other}, which is not a declared supply net," if other is not None else "is unconnected"
                unknown.append(f"{pin.type or 'untyped'} pin {part}.{pin.number} {where} and may be a supply input; "
                               "state supplied_from")
        if not needs and not unknown:
            unknown.append(f"no input rail identified for {part}; state supplied_from ([] if it needs none)")
        return needs, unknown

    pending = dict(candidates)
    progressed = True
    while progressed:
        progressed = False
        for name in sorted(pending):
            for part in pending[name]:
                if part in excluded:
                    continue
                needs, unknown = input_rails(part, name)
                if not unknown and all(r in sourced for r in needs):
                    fed = f", fed from {', '.join(sorted(needs))}" if needs else ""
                    sourced[name] = f"supply {name} from {part}{fed}"
                    path[name] = frozenset({part}).union(*(path[r] for r in needs))
                    del pending[name]
                    progressed = True
                    break
    for name, parts in sorted(pending.items()):
        fitted_parts = [p for p in parts if p not in excluded]
        if not fitted_parts:
            unresolved[name] = [f"supply {name} has none of its source(s) {', '.join(parts)} fitted"]
            continue
        reasons: list[str] = []
        for part in fitted_parts:
            needs, unknown = input_rails(part, name)
            lacking = sorted(r for r in needs if r not in sourced)
            if lacking:
                reasons.append(f"source {part} is fitted, but its input rail(s) {', '.join(lacking)} are not available")
            reasons += [f"source {part}: {u}" for u in unknown]
        unresolved[name] = [f"supply {name}: " + "; ".join(reasons)]
    return sourced, path, unresolved


def build_drive_map(
    design: Design,
    config: ReviewConfig,
    excluded: Iterable[str] = (),
    variant: str | None = None,
) -> DriveMap:
    """Drive state with the ``excluded`` parts treated as not fitted.

    Rails are resolved first (see ``_rail_states``). Nothing is assumed: a
    power or ground net whose supply is not declared is unresolved, in the
    full netlist as well as in every variant.
    """
    excluded = set(excluded)
    fitted = {name: [n for n in net.nodes if n.refdes not in excluded] for name, net in design.nets.items()}
    declared_pins = {(s.refdes, s.pin): s for s in config.declared_sources if s.kind == "pin"}
    declared_nets = {s.net: s for s in config.declared_sources if s.kind == "net"}
    sourced, path, unresolved = _rail_states(design, config, excluded, variant)
    rail_names = set(sourced) | set(unresolved)
    available_rails = set(sourced)
    pulls: dict[str, list[tuple[str, str]]] = {}  # net -> [(resistor, other net)]
    supply_cache: dict[str, tuple[frozenset[str], str, bool, str]] = {}

    def supply_of(refdes: str) -> tuple[frozenset[str], str, bool, str]:
        """What a driving part's own power depends on: (path, problem, has a supply pin, incomplete).

        A pin can only drive while its part is powered: every supply pin of the part must sit
        on an available rail. Otherwise an output would count as a source in a variant where
        the regulator feeding its part is not fitted (same class as A-45 and A-48). A part
        with no supply pin listed at all gives no way to establish that it is powered.

        ``incomplete`` is set when the part has a passive or untyped pin on a net that is not a
        declared rail: such a pin may be a supply input the symbol does not type as one, so
        finding one supply pin (ground, say) does not show that all were found (A-56, the same
        completeness rule as A-51 applies to rail sources). It stops a pin counting as a source
        on its type alone; a pin the engineer declares stands as declared.
        """
        if refdes not in supply_cache:
            depends: set[str] = set()
            problem = ""
            listed = False
            incomplete = ""
            for pin in design.components[refdes].pins:
                if pin.type == "passive" or pin.type in UNKNOWN_TYPES:
                    net = design.net_of_pin.get((refdes, pin.number))
                    if (net is None or net not in rail_names) and not incomplete:
                        # Unconnected counts too: an unconnected pin that is in fact the supply
                        # input means the part is not powered (A-65).
                        where = "is unconnected" if net is None else f"is on {net}, which is not a declared supply net,"
                        incomplete = (f"its {pin.type or 'untyped'} pin {refdes}.{pin.number} {where} and may be a "
                                      "supply input, so its supply requirements are not completely established; "
                                      "declare the driving pin in declared_sources if it drives")
                    elif net in rail_names and net not in available_rails and not problem:
                        problem = f"its supply {net} is not available ({unresolved[net][0]})"
                    elif net in available_rails:
                        depends |= path[net]
                    continue
                if pin.type not in SUPPLY_LOAD_TYPES:
                    continue
                listed = True
                net = design.net_of_pin.get((refdes, pin.number))
                if net is None:
                    problem = f"its supply pin {refdes}.{pin.number} is unconnected"
                elif net not in rail_names:
                    problem = f"its supply pin {refdes}.{pin.number} is on {net}, which is not a declared supply net"
                elif net not in available_rails:
                    problem = f"its supply {net} is not available ({unresolved[net][0]})"
                else:
                    depends |= path[net]
                    continue
                break
            supply_cache[refdes] = (frozenset(depends), problem, listed, incomplete)
        return supply_cache[refdes]

    def declared_pin_source(node: Node) -> tuple[str, frozenset[str]] | str | None:
        """A fitted, powered, declared pin source: (why, path). A string says why it lapsed; None if not declared."""
        declared = declared_pins.get((node.refdes, node.pin))
        if declared is None:
            return None
        lost = [p for p in declared.depends_on if p in excluded]
        if lost:
            return f"{node.label} declared source depends on {', '.join(lost)}, not fitted here"
        # A declared pin on a part with no supply pin (a connector, a switch) is the engineer's
        # statement and stands; where supply pins are listed they must be on available rails.
        depends, problem, _listed, _incomplete = supply_of(node.refdes)
        if problem:
            return f"{node.label} declared source is not powered: {problem}"
        return (f"{node.label} declared source: {declared.reason}",
                frozenset({node.refdes, *declared.depends_on}) | depends)

    for name in sorted(fitted):
        if name in rail_names:
            continue
        maybe: list[str] = []
        if name in declared_nets:
            decl = declared_nets[name]
            lost = [p for p in decl.depends_on if p in excluded]
            if not lost:
                sourced[name] = f"declared source: {decl.reason}"
                path[name] = frozenset(decl.depends_on)
                continue
            # The declaration has lapsed. The tool cannot tell which pin the declaration was about,
            # so an output pin on the net is not evidence of an independent source (Astra A-52).
            # Only a separately declared pin source sustains the net.
            lapsed = f"declared source {name} depends on {', '.join(lost)}, not fitted here"
            for node in fitted[name]:
                found = declared_pin_source(node)
                if isinstance(found, tuple):
                    sourced[name], path[name] = found
                    break
            else:
                unresolved[name] = [lapsed + "; only a separately declared pin source can sustain this net"]
            continue
        for node in fitted[name]:
            pin = design.pin(node)
            comp = design.components[node.refdes]
            prefix = refdes_prefix(node.refdes)
            found = declared_pin_source(node)
            if found is not None:
                # A declaration is the authority for its pin: if what it depends on is not fitted,
                # the pin's own type must not bring it back as an unconditional source (Astra A-49).
                if isinstance(found, str):
                    maybe.append(found)
                    continue
                sourced[name], path[name] = found
                break
            if pin.type in SOURCE_TYPES:
                depends, problem, listed, incomplete = supply_of(node.refdes)
                if not listed:
                    problem = (f"no supply pin is listed for {node.refdes}, so its power cannot be established; "
                               "declare the pin in declared_sources if it drives")
                problem = problem or incomplete
                if problem:
                    maybe.append(f"{node.label} ({pin.type}) cannot be counted as a source: {problem}")
                    continue
                sourced[name] = f"{node.label} ({pin.type})"
                path[name] = frozenset({node.refdes}) | depends
                break
            if prefix in config.resistor_prefixes:
                if len(comp.pins) == 2:
                    other = next(p.number for p in comp.pins if p.number != node.pin)
                    other_net = design.net_of_pin.get((node.refdes, other))
                    if other_net and other_net != name:
                        pulls.setdefault(name, []).append((node.refdes, other_net))
                else:
                    maybe.append(f"resistor network {node.refdes}")
            elif pin.type in CONDITIONAL_TYPES:
                maybe.append(f"{node.label} ({pin.type}) drives only in some states; add a pull or declare it "
                             "in declared_sources")
            elif pin.type in SUPPLY_LOAD_TYPES:
                maybe.append(f"{node.label} ({pin.type}) on a supply net not declared in supply_nets")
            elif prefix in config.connector_prefixes:
                maybe.append(f"{node.label} connector pin; direction not declared in declared_sources")
            elif pin.type in UNKNOWN_TYPES:
                maybe.append(f"{node.label} has no electrical type")
            elif pin.type == "passive" and prefix not in config.non_driving_prefixes:
                # A passive type gives no direction: the pin may well drive (an IC status output, a
                # transistor's drain, a diode). That cannot prove "no source", so the net is
                # unresolved, as it is for a connector pin. Only the part classes the configuration
                # declares as never driving (capacitors, test points) support a definite failure;
                # pin count says nothing about it.
                maybe.append(f"{node.label} (passive) may drive: the library gives it no direction; declare it in "
                             "declared_sources if it does")
        else:
            if maybe:
                unresolved[name] = maybe

    changed = True
    while changed:
        changed = False
        for name, links in sorted(pulls.items()):
            if name in sourced:
                continue
            for resistor, other in links:
                if other in sourced:
                    sourced[name] = f"pulled through {resistor} to {other}"
                    path[name] = frozenset({resistor}) | path.get(other, frozenset())
                    unresolved.pop(name, None)
                    changed = True
                    break
    changed = True
    while changed:
        changed = False
        for name, links in sorted(pulls.items()):
            if name in sourced:
                continue
            for resistor, other in links:
                if other not in unresolved:
                    continue
                # Carry the upstream reason along, so the message names the root cause.
                note = f"{resistor} to unresolved net {other} ({unresolved[other][0]})"
                if note not in unresolved.get(name, []):
                    unresolved.setdefault(name, []).append(note)
                    changed = True
    return DriveMap(sourced, path, unresolved, fitted)


def classify(design: Design, drive: DriveMap, name: str, nodes: list[Node] | None = None) -> str:
    """'no_inputs', 'driven', 'unresolved' or 'undriven' for one net.

    ``nodes`` are the pins whose inputs must be driven; by default the net's
    pins fitted in ``drive``.
    """
    nodes = drive.fitted_nodes[name] if nodes is None else nodes
    types = [design.pin(n).type for n in nodes]
    has_input = "input" in types
    has_unknown = any(t in UNKNOWN_TYPES for t in types)
    if not has_input and not has_unknown:
        return "no_inputs"
    if name in drive.sourced:
        return "driven"
    if name in drive.unresolved or has_unknown:
        return "unresolved"
    return "undriven"


def _pin_is_nc(design: Design, node: Node) -> bool:
    pin = design.pin(node)
    return pin.no_connect or pin.type == "no_connect"


def describe_pins(design: Design, nodes: Iterable[Node]) -> list[str]:
    return [f"{n.label}:{design.pin(n).type or 'untyped'}" for n in nodes]


class SinglePinNets(Rule):
    rule_id = "R-CONN-001"
    version = "1.0.0"
    title = "Single-pin and empty nets"
    description = (
        "A named net that touches one pin is almost always a missing wire, a mistyped label or an "
        "unconnected sheet port. A pin carrying a no-connect marker is exempt."
    )
    severity = Severity.HIGH
    evidence_kinds = frozenset({EvidenceKind.NETLIST})

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design = inputs.design
        ev = RuleEvaluation()
        for name in sorted(design.nets):
            net = design.nets[name]
            subject = f"net:{name}"
            ev.evaluated.add(subject)
            if not net.nodes:
                ev.fail(
                    subject,
                    f"net {name} has no connections",
                    Severity.LOW,
                    [netlist_evidence(design, f"net {name}", "net lists no nodes")],
                    {"nodes": []},
                )
            elif len(net.nodes) == 1 and not _pin_is_nc(design, net.nodes[0]):
                node = net.nodes[0]
                ev.fail(
                    subject,
                    f"net {name} connects only {node.label}",
                    self.severity,
                    [netlist_evidence(design, f"net {name}", f"only node is {node.label}")],
                    {"nodes": [node.label]},
                )
        return ev


class UndrivenInputs(Rule):
    rule_id = "R-CONN-002"
    version = "1.9.0"
    title = "Logic inputs with no established source"
    description = (
        "A net with input pins must have an established source: an output pin, a declared supply or "
        "declared source, or a resistor pulled to one. Bidirectional, tri-state and open-drain pins drive "
        "only in some states, so they need a pull or a declaration. Unestablished possible sources make "
        "the net indeterminate, not passed."
    )
    severity = Severity.HIGH
    required_capabilities = frozenset({Capability.PIN_ELECTRICAL_TYPES})
    evidence_kinds = frozenset({EvidenceKind.NETLIST})
    config_keys = DRIVE_CONFIG_KEYS

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design = inputs.design
        drive = build_drive_map(design, inputs.config)
        ev = RuleEvaluation()
        for name in sorted(design.nets):
            subject = f"net:{name}"
            status = classify(design, drive, name)
            pins = describe_pins(design, drive.fitted_nodes[name])
            if status == "unresolved":
                ev.indeterminate(
                    subject,
                    f"net {name}: no established source; " + "; ".join(drive.unresolved.get(name, ["untyped pins"])),
                    [netlist_evidence(design, f"net {name}", ", ".join(pins))],
                    {"pins": pins, "unresolved": drive.unresolved.get(name, [])},
                )
                continue
            ev.evaluated.add(subject)
            if status == "undriven":
                inputs_on_net = [n.label for n in drive.fitted_nodes[name] if design.pin(n).type == "input"]
                ev.fail(
                    subject,
                    f"net {name} has input pins ({', '.join(inputs_on_net)}) and no source",
                    self.severity,
                    [netlist_evidence(design, f"net {name}", ", ".join(pins))],
                    {"pins": pins},
                )
        return ev


class UnconnectedPins(Rule):
    rule_id = "R-CONN-003"
    version = "1.1.0"
    title = "Unconnected pins without a no-connect marker"
    description = (
        "Every pin is either on a net or carries an intentional no-connect marker. Parts whose prefix is "
        "listed in ignore_unconnected_prefixes (mounting holes, fiducials) are exempt."
    )
    severity = Severity.MEDIUM
    required_capabilities = frozenset({Capability.NO_CONNECT_MARKERS, Capability.COMPLETE_PIN_LISTS})
    evidence_kinds = frozenset({EvidenceKind.NETLIST})
    config_keys = ("ignore_unconnected_prefixes",)

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config = inputs.design, inputs.config
        connected = design.net_of_pin
        ev = RuleEvaluation()
        for refdes in sorted(design.components, key=natural_key):
            if refdes_prefix(refdes) in config.ignore_unconnected_prefixes:
                continue
            comp = design.components[refdes]
            for pin in comp.pins:
                subject = f"pin:{refdes}.{pin.number}"
                ev.evaluated.add(subject)
                if (refdes, pin.number) in connected or pin.no_connect or pin.type == "no_connect":
                    continue
                label = f"{refdes}.{pin.number}" + (f" ({pin.name})" if pin.name else "")
                ev.fail(
                    subject,
                    f"pin {label} is on no net and has no no-connect marker",
                    self.severity,
                    [netlist_evidence(design, f"component {refdes}", f"pin {label} appears on no net")],
                    {"pin_name": pin.name, "pin_type": pin.type, "hidden": pin.hidden,
                     "part": [comp.value, comp.footprint, comp.mpn]},
                )
        return ev
