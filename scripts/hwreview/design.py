"""Typed design file: the parser's output and the input to every 1A rule.

Schema id ``hwreview.design/1``; ``references/design_schema.md`` documents
every field. An ECAD-specific parser (added once the pilot board's ECAD tool is
known) writes this format together with its capability report. Hand-written
files are fine for fixtures and tests.

Loading validates the whole file and reports every problem at once rather than
stopping at the first. Reference designators are canonicalised to upper case
and pin numbers to strings, so "u3"/"U3" and 1/"1" cannot diverge silently.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Mapping

from .jsonio import loads as strict_loads
from . import SCHEMA_DESIGN
from .capability import Capability, CapabilityReport

PIN_TYPES = frozenset(
    {
        "input",
        "output",
        "bidirectional",
        "tri_state",
        "passive",
        "power_in",
        "power_out",
        "power",  # a power pin whose direction the export does not say (Altium "Power")
        "open_collector",
        "open_emitter",
        "no_connect",
        "unspecified",
    }
)
NET_KINDS = frozenset({"signal", "power", "ground"})
PORT_KINDS = frozenset({"hierarchical", "off_sheet", "global"})


class DesignSchemaError(ValueError):
    """The design file does not satisfy the schema. Lists every problem found."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("design file failed validation:\n  - " + "\n  - ".join(self.problems))


@dataclass(frozen=True)
class Pin:
    number: str
    name: str | None = None
    type: str | None = None  # one of PIN_TYPES, or None when not exported
    hidden: bool = False
    no_connect: bool = False  # an intentional no-connect marker is on this pin


@dataclass(frozen=True)
class Component:
    refdes: str
    pins: tuple[Pin, ...]
    value: str | None = None
    footprint: str | None = None
    mpn: str | None = None
    manufacturer: str | None = None
    sheet: str | None = None
    dnp: bool | None = None  # schematic DNP attribute; None when not exported
    #: Library parameters of the part as the export wrote them (name -> text). What the library
    #: says, not what the datasheet says.
    parameters: Mapping[str, str] = field(default_factory=dict)
    #: Names of parameters the exports stated differently. They are absent from ``parameters``;
    #: a rule that reads a quantity under several names must treat it as unknown if any of
    #: those names is here (A-57).
    parameter_conflicts: tuple[str, ...] = ()

    @cached_property
    def pin_map(self) -> dict[str, Pin]:
        return {p.number: p for p in self.pins}


@dataclass(frozen=True)
class Node:
    refdes: str
    pin: str

    @property
    def label(self) -> str:
        return f"{self.refdes}.{self.pin}"


@dataclass(frozen=True)
class Net:
    name: str
    nodes: tuple[Node, ...]
    sheet: str | None = None  # set for nets local to one sheet; None for global nets
    kind: str | None = None  # one of NET_KINDS, or None when unknown


@dataclass(frozen=True)
class Port:
    """A hierarchical port, off-sheet connector or global label instance."""

    name: str
    sheet: str
    net: str
    kind: str


@dataclass(frozen=True)
class NetTie:
    refdes: str
    nets: tuple[str, ...]


@dataclass(frozen=True)
class DesignInfo:
    name: str
    revision: str
    source_tool: str | None = None
    source_format: str | None = None
    #: SHA-256 of the raw ECAD netlist this file was parsed from. Checked
    #: against the export record by ``manifest.check_baseline``.
    source_netlist_sha256: str | None = None


@dataclass(frozen=True)
class Design:
    info: DesignInfo
    capabilities: CapabilityReport
    components: Mapping[str, Component]
    nets: Mapping[str, Net]
    ports: tuple[Port, ...] = ()
    net_ties: tuple[NetTie, ...] = ()
    #: How a parser produced this file: parser, version, input hashes, options.
    #: ``cli run`` re-derives the file from the raw exports and compares.
    derivation: Mapping[str, Any] | None = None

    @cached_property
    def net_of_pin(self) -> dict[tuple[str, str], str]:
        """(refdes, pin) -> net name, for every connected pin."""
        return {(n.refdes, n.pin): net.name for net in self.nets.values() for n in net.nodes}

    def pin(self, node: Node) -> Pin:
        return self.components[node.refdes].pin_map[node.pin]


# --------------------------------------------------------------------------- loading


def load_design(path: str | Path) -> Design:
    """Load and validate a typed design file."""
    try:
        data = strict_loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as exc:  # not JSON, or a number that is not finite
        raise DesignSchemaError([f"not valid JSON: {exc}"]) from exc
    return design_from_dict(data)


def design_from_dict(data: Any) -> Design:
    """Validate a parsed design document and build the typed model."""
    if not isinstance(data, dict):
        raise DesignSchemaError(["top level must be a JSON object"])
    problems: list[str] = []
    if data.get("schema") != SCHEMA_DESIGN:
        problems.append(f"schema must be {SCHEMA_DESIGN!r}, got {data.get('schema')!r}")
    info = _info(data.get("design"), problems)
    capabilities = _capabilities(data.get("capabilities"), problems)
    components = _components(data.get("components"), problems)
    nets = _nets(data.get("nets"), components, problems)
    ports = _ports(data.get("ports", []), nets, problems)
    ties = _net_ties(data.get("net_ties", []), components, nets, problems)
    derivation = data.get("derivation")
    if derivation is not None and not isinstance(derivation, dict):
        problems.append("derivation must be an object")
        derivation = None
    unknown = set(data) - {"schema", "design", "capabilities", "components", "nets", "ports", "net_ties", "derivation"}
    if unknown:
        problems.append(f"unknown top-level keys: {sorted(unknown)}")
    _check_capability_claims(capabilities, components, problems)
    if problems:
        raise DesignSchemaError(problems)
    assert info is not None
    return Design(info, capabilities, components, nets, ports, ties, derivation)


def _check_capability_claims(caps: CapabilityReport, components: Mapping[str, Component], problems: list[str]) -> None:
    """A declared pin-type capability must be borne out by the data (Astra A-28).

    Pin types are checked here because a parser that claims them must supply
    all of them. Footprints, sheets and DNP states are part-level attributes:
    the capability says the export carries the field, and one part without a
    value must not stop the whole board from loading (a test point with no
    footprint is common). R-BOM-004, R-PORT-001 and R-BOM-005 report each such
    part as indeterminate, so nothing passes on the missing value.
    """
    if caps.has(Capability.PIN_ELECTRICAL_TYPES):
        untyped = [f"{c.refdes}.{p.number}" for c in components.values() for p in c.pins if p.type is None]
        if untyped:
            shown = ", ".join(untyped[:10]) + (f" (+{len(untyped) - 10} more)" if len(untyped) > 10 else "")
            problems.append(f"capability {Capability.PIN_ELECTRICAL_TYPES.value} is declared present but these "
                            f"pins have no type: {shown}")


def _opt_str(obj: dict, key: str, where: str, problems: list[str]) -> str | None:
    value = obj.get(key)
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if not isinstance(value, str):
        problems.append(f"{where}.{key} must be a string")
        return None
    value = value.strip()
    return value or None


def _req_str(obj: dict, key: str, where: str, problems: list[str]) -> str | None:
    value = _opt_str(obj, key, where, problems)
    if value is None and f"{where}.{key} must be a string" not in problems:
        problems.append(f"{where}.{key} is required")
    return value


def _opt_bool(obj: dict, key: str, where: str, problems: list[str], default: bool | None) -> bool | None:
    value = obj.get(key, default)
    if value is None or isinstance(value, bool):
        return value
    problems.append(f"{where}.{key} must be true, false or null")
    return default


def _info(raw: Any, problems: list[str]) -> DesignInfo | None:
    if not isinstance(raw, dict):
        problems.append("design must be an object with at least 'name' and 'revision'")
        return None
    name = _req_str(raw, "name", "design", problems)
    revision = _req_str(raw, "revision", "design", problems)
    return DesignInfo(
        name=name or "",
        revision=revision or "",
        source_tool=_opt_str(raw, "source_tool", "design", problems),
        source_format=_opt_str(raw, "source_format", "design", problems),
        source_netlist_sha256=_opt_str(raw, "source_netlist_sha256", "design", problems),
    )


def _capabilities(raw: Any, problems: list[str]) -> CapabilityReport:
    if raw is None:
        problems.append("capabilities is required: the parser must declare what the export carried")
        return CapabilityReport(frozenset())
    if not isinstance(raw, dict):
        problems.append("capabilities must be an object")
        return CapabilityReport(frozenset())
    known = {c.value: c for c in Capability}
    present: set[Capability] = set()
    notes: dict[Capability, str] = {}
    for key, entry in raw.items():
        cap = known.get(key)
        if cap is None:
            problems.append(f"capabilities.{key} is not a known capability")
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get("present"), bool):
            problems.append(f"capabilities.{key} must be an object with a boolean 'present'")
            continue
        if entry["present"]:
            present.add(cap)
        note = entry.get("note")
        notes[cap] = note if isinstance(note, str) else ""
    for cap in Capability:
        notes.setdefault(cap, "not declared by the parser; treated as absent")
    return CapabilityReport(frozenset(present), notes)


def _components(raw: Any, problems: list[str]) -> dict[str, Component]:
    if not isinstance(raw, list):
        problems.append("components must be a list")
        return {}
    components: dict[str, Component] = {}
    for i, entry in enumerate(raw):
        where = f"components[{i}]"
        if not isinstance(entry, dict):
            problems.append(f"{where} must be an object")
            continue
        refdes = _req_str(entry, "refdes", where, problems)
        if refdes is None:
            continue
        refdes = refdes.upper()
        where = f"component {refdes}"
        if refdes in components:
            problems.append(f"{where}: reference designator appears more than once")
            continue
        pins = _pins(entry.get("pins"), where, problems)
        components[refdes] = Component(
            refdes=refdes,
            pins=pins,
            value=_opt_str(entry, "value", where, problems),
            footprint=_opt_str(entry, "footprint", where, problems),
            mpn=_opt_str(entry, "mpn", where, problems),
            manufacturer=_opt_str(entry, "manufacturer", where, problems),
            sheet=_opt_str(entry, "sheet", where, problems),
            dnp=_opt_bool(entry, "dnp", where, problems, None),
            parameters=_parameters(entry.get("parameters"), where, problems),
            parameter_conflicts=_conflicts(entry.get("parameter_conflicts"), where, problems),
        )
    return components


def _conflicts(raw: Any, where: str, problems: list[str]) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(name, str) and name for name in raw):
        problems.append(f"{where}: parameter_conflicts must be a list of parameter names")
        return ()
    return tuple(raw)


def _parameters(raw: Any, where: str, problems: list[str]) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw.items()):
        problems.append(f"{where}: parameters must be an object of text values")
        return {}
    return dict(raw)


def _pins(raw: Any, where: str, problems: list[str]) -> tuple[Pin, ...]:
    if not isinstance(raw, list):
        problems.append(f"{where}: pins must be a list (empty for parts without pins)")
        return ()
    pins: list[Pin] = []
    seen: set[str] = set()
    for j, entry in enumerate(raw):
        pwhere = f"{where} pins[{j}]"
        if not isinstance(entry, dict):
            problems.append(f"{pwhere} must be an object")
            continue
        number = _req_str(entry, "number", pwhere, problems)
        if number is None:
            continue
        if number in seen:
            problems.append(f"{where}: pin {number} is listed more than once")
            continue
        seen.add(number)
        ptype = _opt_str(entry, "type", pwhere, problems)
        if ptype is not None and ptype not in PIN_TYPES:
            problems.append(f"{where}: pin {number} has unknown type {ptype!r}")
            ptype = None
        pins.append(
            Pin(
                number=number,
                name=_opt_str(entry, "name", pwhere, problems),
                type=ptype,
                hidden=bool(_opt_bool(entry, "hidden", pwhere, problems, False)),
                no_connect=bool(_opt_bool(entry, "no_connect", pwhere, problems, False)),
            )
        )
    return tuple(pins)


def _nets(raw: Any, components: Mapping[str, Component], problems: list[str]) -> dict[str, Net]:
    if not isinstance(raw, list):
        problems.append("nets must be a list")
        return {}
    nets: dict[str, Net] = {}
    owner: dict[tuple[str, str], str] = {}
    for i, entry in enumerate(raw):
        where = f"nets[{i}]"
        if not isinstance(entry, dict):
            problems.append(f"{where} must be an object")
            continue
        name = _req_str(entry, "name", where, problems)
        if name is None:
            continue
        where = f"net {name!r}"
        if name in nets:
            problems.append(f"{where}: net name appears more than once")
            continue
        kind = _opt_str(entry, "kind", where, problems)
        if kind is not None and kind not in NET_KINDS:
            problems.append(f"{where}: unknown kind {kind!r}")
            kind = None
        nodes: list[Node] = []
        raw_nodes = entry.get("nodes")
        if not isinstance(raw_nodes, list):
            problems.append(f"{where}: nodes must be a list")
            raw_nodes = []
        for j, rn in enumerate(raw_nodes):
            if not isinstance(rn, dict):
                problems.append(f"{where} nodes[{j}] must be an object")
                continue
            refdes = _req_str(rn, "refdes", f"{where} nodes[{j}]", problems)
            pin = _req_str(rn, "pin", f"{where} nodes[{j}]", problems)
            if refdes is None or pin is None:
                continue
            refdes = refdes.upper()
            comp = components.get(refdes)
            if comp is None:
                problems.append(f"{where}: node {refdes}.{pin} names an unknown component")
                continue
            if pin not in comp.pin_map:
                problems.append(f"{where}: node {refdes}.{pin} names a pin the component does not list")
                continue
            key = (refdes, pin)
            if key in owner:
                problems.append(f"pin {refdes}.{pin} is on two nets: {owner[key]!r} and {name!r}")
                continue
            owner[key] = name
            nodes.append(Node(refdes, pin))
        nets[name] = Net(name=name, nodes=tuple(nodes), sheet=_opt_str(entry, "sheet", where, problems), kind=kind)
    return nets


def _ports(raw: Any, nets: Mapping[str, Net], problems: list[str]) -> tuple[Port, ...]:
    if not isinstance(raw, list):
        problems.append("ports must be a list")
        return ()
    ports: list[Port] = []
    for i, entry in enumerate(raw):
        where = f"ports[{i}]"
        if not isinstance(entry, dict):
            problems.append(f"{where} must be an object")
            continue
        name = _req_str(entry, "name", where, problems)
        sheet = _req_str(entry, "sheet", where, problems)
        net = _req_str(entry, "net", where, problems)
        kind = _req_str(entry, "kind", where, problems)
        if None in (name, sheet, net, kind):
            continue
        if net not in nets:
            problems.append(f"{where}: net {net!r} does not exist")
            continue
        if kind not in PORT_KINDS:
            problems.append(f"{where}: unknown kind {kind!r}")
            continue
        ports.append(Port(name=name, sheet=sheet, net=net, kind=kind))  # type: ignore[arg-type]
    return tuple(ports)


def _net_ties(
    raw: Any, components: Mapping[str, Component], nets: Mapping[str, Net], problems: list[str]
) -> tuple[NetTie, ...]:
    if not isinstance(raw, list):
        problems.append("net_ties must be a list")
        return ()
    ties: list[NetTie] = []
    for i, entry in enumerate(raw):
        where = f"net_ties[{i}]"
        if not isinstance(entry, dict):
            problems.append(f"{where} must be an object")
            continue
        refdes = _req_str(entry, "refdes", where, problems)
        tied = entry.get("nets")
        if refdes is None:
            continue
        refdes = refdes.upper()
        if refdes not in components:
            problems.append(f"{where}: component {refdes} does not exist")
            continue
        if not isinstance(tied, list) or len(tied) < 2 or not all(isinstance(n, str) for n in tied):
            problems.append(f"{where}: nets must list at least two net names")
            continue
        missing = [n for n in tied if n not in nets]
        if missing:
            problems.append(f"{where}: unknown nets {missing}")
            continue
        ties.append(NetTie(refdes=refdes, nets=tuple(tied)))
    return tuple(ties)
