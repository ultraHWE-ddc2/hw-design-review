"""Altium Designer: Protel-format netlist (plus optional pin attributes) to typed design.

Export from Altium with *Design > Netlist For Project > Protel* or *Protel2*
(a ``.NET`` file). Both versions are read; which one a file is, is decided by
its first line. The original format is two kinds of block:

    [            component block
    C1           line 1: designator
    0402         line 2: footprint
    100nF        line 3: comment (Altium's value / part text)
                 lines 4-6: description fields, unused here
    ]
    (            net block
    NetC1_1      line 1: net name
    C1-1         one node per line: <designator>-<pin>
    U1-3
    )

**Part parameters come from the EDIF export.** A Protel 2.0 netlist lists
library parameters for each part, but on a real export it listed only some of
them: the list stopped part-way through the alphabet, so "Voltage Rating" was
missing on 197 of 211 capacitors that the EDIF export of the same project had
it for. ``--edif`` therefore reads each part's parameters from the "EDIF for
PCB" netlist (``edif.py``) and cross-checks them against the Protel netlist: a
parameter both exports state must be the same text in both, and one that is
not is dropped and listed, never chosen between. Only parameters are taken
from the EDIF; connectivity in the design file comes from the Protel netlist
alone, so rule R-VAL-001 still compares two separately read sources.

What the Protel netlist carries, and therefore what this parser declares:
designators, footprints, comments (values) and pin-to-net membership. Not pin
electrical types, intentional no-connects, hidden or unconnected pins, sheets,
ports or DNP.

**Protel netlist 2.0** starts with the line ``PROTEL NETLIST 2.0`` and says
more. Its layout below was established from a real Altium export, not from a
format specification:

    [                        component block: name/value pairs, one per line
    DESIGNATOR
    U6
    FOOTPRINT
    SOT23-6
    PARTTYPE                 Altium's Comment
    LM5050
    DESCRIPTION
    Ideal diode controller
    Library Reference        then every component parameter, as name/value
    CMP-0001
                             and one or more closing pairs: empty name, value '*'
    *
    ]
    (                        net block
    GATE_OR3                 line 1: net name
    U6-5 LM5050-GATE Output  <designator>-<pin> <comment>-<pin name> <electrical type>
    )

So a 2.0 netlist gives the **pin name and electrical type of every connected
pin** without a separate pin-attribute file. It still lists connected pins
only, and carries no no-connect markers, sheets, ports or fitting. The pin
field must start with the part's comment; a line that does not, or whose type
is unknown, is reported instead of being read loosely.

A **pin-attribute CSV** (one row per pin) can add names, electrical types,
hidden flags, No ERC directives and sheets. Two cautions, from review round 3:

* **No ERC is not a no-connect** (A-36). Altium's No ERC suppresses ERC
  checks; it does not by itself say a pin is meant to be unconnected. It is
  read as an intentional no-connect only when the engineer declares that
  project convention (``no_erc_means_no_connect``), and only on pins that are
  on no net. The declaration is recorded in the derivation block.
* **Completeness is an assertion** (A-37). The parser can check that every
  netlist pin is in the file, but not that unconnected or hidden pins are.
  ``pins_complete_asserted_by`` records who asserts the file is complete;
  the capability note says the claim is not independently verified.

Altium's "Power" electrical type covers supply inputs and outputs alike, so it
maps to the ambiguous type ``power``, which never counts as a source.

Every output carries a **derivation** block (parser, version, input hashes,
options). ``hwreview run`` re-derives the design from the raw exports and
refuses a design file that differs (A-31).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import SCHEMA_DESIGN, __version__
from ..config import natural_key
from ..edif import EdifError, read_altium_edif
from ..layoutrules import parse_layout_rule, unverified_families

PARSER_ID = "hwreview.parsers.altium"

#: Altium pin electrical types -> typed-design pin types.
ALTIUM_PIN_TYPES = {
    "input": "input",
    "i/o": "bidirectional",
    "io": "bidirectional",
    "inout": "bidirectional",
    "bidirectional": "bidirectional",
    "output": "output",
    "open collector": "open_collector",
    "opencollector": "open_collector",  # as written in a Protel 2.0 netlist
    "open emitter": "open_emitter",
    "openemitter": "open_emitter",
    "passive": "passive",
    "hiz": "tri_state",
    "hi-z": "tri_state",
    "tri-state": "tri_state",
    "tristate": "tri_state",
    "power": "power",  # direction unknown: Altium does not separate supply inputs from outputs
}

PIN_COLUMNS: dict[str, tuple[str, ...]] = {
    "refdes": ("refdes", "owner", "component", "component designator", "part designator"),
    "pin": ("pin", "pin designator", "pin number", "designator"),
    "name": ("name", "pin name", "display name"),
    "type": ("type", "electrical type", "electrical", "pin type"),
    "hidden": ("hidden", "hide", "is hidden"),
    "no_connect": ("no_connect", "no connect", "nc", "intentional no-connect"),
    "no_erc": ("no erc", "no_erc", "noerc", "no-erc"),
    "sheet": ("sheet", "document", "owner document", "source document"),
}

_TRUE = {"true", "yes", "y", "1", "x"}
_FALSE = {"false", "no", "n", "0", ""}


class AltiumParseError(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("Altium export could not be parsed:\n  - " + "\n  - ".join(problems))


#: First line of a Protel netlist 2.0 file.
PROTEL2_HEADER = "PROTEL NETLIST 2.0"
#: The four fields that open every Protel 2.0 component block, in order.
PROTEL2_FIXED_FIELDS = ("DESIGNATOR", "FOOTPRINT", "PARTTYPE", "DESCRIPTION")
#: Component parameter holding Altium's component kind, and the kinds this parser can read fitting from.
COMPONENT_KIND = "Component Kind"
KIND_STANDARD = "Standard"
KIND_NO_BOM = "Standard (No BOM)"


@dataclass
class ProtelNetlist:
    components: dict[str, dict[str, str | None]] = field(default_factory=dict)  # refdes -> footprint, comment
    nets: list[tuple[str, list[tuple[str, str]], int]] = field(default_factory=list)  # name, nodes, line
    version: int = 1  # 1: original Protel format; 2: Protel netlist 2.0
    #: (refdes, pin) -> (pin name, typed-design pin type), from a 2.0 netlist's node lines.
    pin_info: dict[tuple[str, str], tuple[str | None, str]] = field(default_factory=dict)
    #: Layout directives written after the nets: (net name, rule text, line). No connectivity.
    directives: list[tuple[str, str, int]] = field(default_factory=list)


def read_text(path: str | Path) -> str:
    raw = Path(path).read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def parse_protel(text: str) -> ProtelNetlist:
    """Parse a Protel-format netlist (original or 2.0). Collects every problem before raising."""
    lines = text.splitlines()
    problems: list[str] = []
    result = ProtelNetlist()
    raw_nets: list[tuple[str, list[str], int]] = []
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines) and lines[i].strip().upper() == PROTEL2_HEADER:
        result.version = 2
        i += 1
    while i < len(lines):
        line = lines[i].strip()
        if line in ("[", "(") and result.directives:
            problems.append(f"line {i + 1}: a component or net block after a layout directive; directives are read "
                            "only after the last net")
        if line == "{":
            # A layout directive: the ECAD tool writes each layout rule of a net as a block of
            # exactly four lines after the nets: '{', the net's name, the rule text, '}'. Only
            # that shape is read. It carries no connectivity.
            body = [ln.strip() for ln in lines[i + 1:i + 4]]
            shaped = len(body) == 3 and body[2] == "}" and body[0] and body[1] and body[0] not in "{}[]()" and body[1] not in "{}[]()"
            if shaped and parse_layout_rule(body[1]) is None:
                # Four lines of the right shape whose text is not a layout rule: node references,
                # free text. The block is not read past because it looks like a directive (A-94).
                problems.append(f"line {i + 1}: the text of this block is not a layout rule (a rule name, then its settings "
                                f"in square brackets, as in 'Length Constraint [Max Length = 50mm]'): {body[1][:40]!r}")
                i += 4
            elif shaped:
                result.directives.append((body[0], body[1], i + 1))
                i += 4
            else:
                problems.append(f"line {i + 1}: a layout-directive block must be exactly four lines: '{{', a net name, "
                                "one line of rule text, '}'")
                i += 1
        elif line == "[":
            start = i + 1
            end = _find_close(lines, start, "]")
            if end is None:
                problems.append(f"line {i + 1}: component block is never closed with ']'")
                break
            body = [ln.strip() for ln in lines[start:end]]
            if result.version == 2:
                refdes, info = _component_v2(body, i + 1, problems)
            else:
                refdes = (body[0] if body else "").upper()
                info = {
                    "footprint": (body[1] if len(body) > 1 else "") or None,
                    "comment": (body[2] if len(body) > 2 else "") or None,
                }
                if not refdes:
                    problems.append(f"line {i + 1}: component block has no designator")
            if refdes and refdes in result.components:
                problems.append(f"line {i + 1}: designator {refdes} appears in two component blocks")
            elif refdes:
                result.components[refdes] = info
            i = end + 1
        elif line == "(":
            start = i + 1
            end = _find_close(lines, start, ")")
            if end is None:
                problems.append(f"line {i + 1}: net block is never closed with ')'")
                break
            body = [ln.strip() for ln in lines[start:end] if ln.strip()]
            if not body:
                problems.append(f"line {i + 1}: net block has no name")
            else:
                raw_nets.append((body[0], body[1:], i + 1))
            i = end + 1
        elif line == "":
            i += 1
        else:
            problems.append(f"line {i + 1}: unexpected text outside a block: {line[:40]!r}")
            i += 1

    names: set[str] = set()
    seen_pins: dict[tuple[str, str], str] = {}
    for name, tokens, line_no in raw_nets:
        if name in names:
            problems.append(f"line {line_no}: net {name!r} appears in two net blocks")
            continue
        names.add(name)
        nodes: list[tuple[str, str]] = []
        for token in tokens:
            if result.version == 2:
                node, pin_info, problem = _split_node_v2(token, result.components)
            else:
                node, problem = split_node(token, result.components)
                pin_info = None
            if problem:
                problems.append(f"line {line_no}, net {name!r}: {problem}")
                continue
            assert node is not None
            if pin_info is not None:
                result.pin_info[node] = pin_info
            if node in seen_pins:
                problems.append(f"pin {node[0]}.{node[1]} is on nets {seen_pins[node]!r} and {name!r}")
                continue
            seen_pins[node] = name
            nodes.append(node)
        result.nets.append((name, nodes, line_no))
    for net, _text, line_no in result.directives:
        if net not in names:
            problems.append(f"line {line_no}: a layout directive names net {net!r}, which the file does not define")
    if problems:
        raise AltiumParseError(problems)
    return result


def _component_v2(body: list[str], line_no: int, problems: list[str]) -> tuple[str, dict[str, str | None]]:
    """Read a Protel 2.0 component block: name/value pairs, the four fixed fields first."""
    if len(body) % 2:
        problems.append(f"line {line_no}: component block has an odd number of lines; a field name or value is "
                        "missing, or a value runs over more than one line")
        return "", {}
    names = tuple(body[k] for k in range(0, min(len(body), 8), 2))
    if names != PROTEL2_FIXED_FIELDS:
        problems.append(f"line {line_no}: component block does not start with the fields "
                        f"{', '.join(PROTEL2_FIXED_FIELDS)} (found {', '.join(names) or 'nothing'})")
        return "", {}
    refdes = body[1].upper()
    if not refdes:
        problems.append(f"line {line_no}: component block has no designator")
    parameters: dict[str, str] = {}
    for k in range(8, len(body), 2):
        if body[k] and body[k + 1]:
            parameters.setdefault(body[k], body[k + 1])  # a name written twice: the first is kept
    if body[7]:
        parameters.setdefault("Description", body[7])
    return refdes, {"footprint": body[3] or None, "comment": body[5] or None, "description": body[7] or None,
                    "kind": parameters.get(COMPONENT_KIND), "parameters": parameters}


def _split_node_v2(
    line: str, components: dict[str, dict[str, str | None]]
) -> tuple[tuple[str, str] | None, tuple[str | None, str] | None, str]:
    """Split a Protel 2.0 node line into the node and its (pin name, pin type).

    The line is ``<designator>-<pin> <comment>-<pin name> <electrical type>``.
    The comment and the pin name may both contain spaces and hyphens, so the
    pin field is matched against the part's own comment instead of being split
    on a separator.
    """
    token, _, rest = line.partition(" ")
    node, problem = split_node(token, components)
    if problem:
        return None, None, problem
    assert node is not None
    label = f"{node[0]}.{node[1]}"
    pin_field, _, type_text = rest.strip().rpartition(" ")
    if not type_text:
        return None, None, f"node {label} has no pin name and electrical type"
    mapped = ALTIUM_PIN_TYPES.get(type_text.casefold())
    if mapped is None:
        return None, None, f"node {label} has unknown electrical type {type_text!r}"
    prefix = (components[node[0]].get("comment") or "") + "-"
    pin_field = pin_field.strip()
    if not pin_field.startswith(prefix):
        return None, None, (f"node {label}: pin field {pin_field!r} does not start with the part's comment "
                            f"followed by '-' ({prefix!r})")
    return node, (pin_field[len(prefix):] or None, mapped), ""


def _find_close(lines: list[str], start: int, closer: str) -> int | None:
    opener = "[" if closer == "]" else "("
    for j in range(start, len(lines)):
        stripped = lines[j].strip()
        if stripped == closer:
            return j
        if stripped == opener:
            return None
    return None


def split_node(token: str, known: dict[str, Any]) -> tuple[tuple[str, str] | None, str]:
    """Split 'U1-A1' into ('U1', 'A1') using the known designators."""
    candidates = []
    for pos, ch in enumerate(token):
        if ch == "-" and 0 < pos < len(token) - 1:
            ref = token[:pos].upper()
            if ref in known:
                candidates.append((ref, token[pos + 1 :]))
    if not candidates:
        return None, f"node {token!r} does not start with a known designator followed by '-'"
    if len(candidates) > 1:
        return None, f"node {token!r} is ambiguous: could be {' or '.join(f'{r}.{p}' for r, p in candidates)}"
    return candidates[0], ""


@dataclass(frozen=True)
class PinAttributes:
    name: str | None
    type: str | None
    hidden: bool | None
    no_connect: bool | None  # an explicit intentional no-connect marker
    no_erc: bool | None  # an Altium No ERC directive on the pin
    sheet: str | None


def load_pin_attributes(path: str | Path) -> tuple[dict[tuple[str, str], PinAttributes], set[str]]:
    """Read a pin-attribute CSV. Returns the attributes and the columns present."""
    text = read_text(path)
    try:
        dialect: Any = csv.Sniffer().sniff(text[:8192], delimiters=",;\t")
    except csv.Error:
        dialect = "excel"
    rows = list(csv.reader(io.StringIO(text), dialect))
    if not rows:
        raise AltiumParseError([f"{path}: pin-attribute file is empty"])
    header = [h.strip().casefold() for h in rows[0]]
    index: dict[str, int] = {}
    for logical, aliases in PIN_COLUMNS.items():
        for alias in aliases:
            if alias in header and header.index(alias) not in index.values():
                index[logical] = header.index(alias)
                break
    missing = [c for c in ("refdes", "pin") if c not in index]
    if missing:
        raise AltiumParseError([f"{path}: no {', '.join(missing)} column; header is {rows[0]}"])

    problems: list[str] = []
    attrs: dict[tuple[str, str], PinAttributes] = {}
    for rownum, row in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in row):
            continue
        if len(row) < len(header):
            problems.append(f"{path} row {rownum}: {len(row)} cells but the header has {len(header)}")
            continue

        def cell(logical: str) -> str | None:
            j = index.get(logical)
            return None if j is None else row[j].strip()

        refdes, pin = (cell("refdes") or "").upper(), cell("pin") or ""
        if not refdes or not pin:
            problems.append(f"{path} row {rownum}: no designator or pin")
            continue
        key = (refdes, pin)
        if key in attrs:
            problems.append(f"{path} row {rownum}: pin {refdes}.{pin} listed twice")
            continue
        ptype = cell("type")
        mapped: str | None = None
        if ptype:
            mapped = ALTIUM_PIN_TYPES.get(ptype.casefold())
            if mapped is None:
                problems.append(f"{path} row {rownum}: unknown electrical type {ptype!r} on {refdes}.{pin}")
        attrs[key] = PinAttributes(
            name=cell("name") or None,
            type=mapped,
            hidden=_bool(cell("hidden"), f"{path} row {rownum} hidden", problems),
            no_connect=_bool(cell("no_connect"), f"{path} row {rownum} no-connect", problems),
            no_erc=_bool(cell("no_erc"), f"{path} row {rownum} No ERC", problems),
            sheet=cell("sheet") or None,
        )
    if problems:
        raise AltiumParseError(problems)
    return attrs, set(index)


def _bool(value: str | None, where: str, problems: list[str]) -> bool | None:
    if value is None:
        return None
    text = value.strip().casefold()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    problems.append(f"{where}: {value!r} is not true/false")
    return None


def sha256_text(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_design(
    netlist: ProtelNetlist,
    name: str,
    revision: str,
    netlist_sha256: str,
    pin_attrs: dict[tuple[str, str], PinAttributes] | None = None,
    pin_columns: set[str] | None = None,
    pins_sha256: str | None = None,
    pins_complete_asserted_by: str | None = None,
    no_erc_means_no_connect: bool = False,
    no_bom_means_not_fitted: bool = False,
    edif_parameters: dict[str, dict[str, str]] | None = None,
    edif_sha256: str | None = None,
    edif_disputed: dict[str, dict[str, str]] | None = None,
    edif_directives: list[tuple[str, str, str, int]] | None = None,
) -> dict[str, Any]:
    """Assemble a ``hwreview.design/1`` document, its capability report and derivation block.

    ``edif_disputed`` names, per part, the parameters the EDIF export does not
    establish, each with the reason: stated more than once with different
    values, or written under an identifier that the file also uses for another
    property name. They are treated like a parameter the two exports state
    differently: dropped and listed, never chosen.
    """
    pin_attrs = pin_attrs or {}
    pin_columns = pin_columns or set()
    problems: list[str] = []
    disagreements: list[str] = []
    if edif_parameters is not None:
        only_net = sorted(set(netlist.components) - set(edif_parameters), key=natural_key)
        only_edif = sorted(set(edif_parameters) - set(netlist.components), key=natural_key)
        if only_net or only_edif:
            problems.append("the netlist and the EDIF export do not hold the same parts (netlist only: "
                            f"{', '.join(only_net[:8]) or 'none'}; EDIF only: {', '.join(only_edif[:8]) or 'none'}); "
                            "export both from the same saved project state")
        for ref, info in netlist.components.items():
            merged, differing = merge_parameters(info.get("parameters") or {}, edif_parameters.get(ref, {}))
            unsettled = dict(sorted((edif_disputed or {}).get(ref, {}).items()))
            for name in unsettled:
                merged.pop(name, None)  # the netlist's text is not preferred over an EDIF that contradicts itself
            info["parameters"] = merged
            info["parameter_conflicts"] = sorted({name for name, _a, _b in differing} | set(unsettled))
            info["kind"] = merged.get(COMPONENT_KIND)
            disagreements += [f"{ref} {name!r} (netlist {a!r}, EDIF {b!r})" for name, a, b in differing
                              if name not in unsettled]
            disagreements += [f"{ref} {name!r} ({why})" for name, why in unsettled.items()]
    if no_bom_means_not_fitted:
        no_kind = sorted((r for r, info in netlist.components.items() if not info.get("kind")), key=natural_key)
        if netlist.version != 2:
            problems.append("the 'No BOM means not fitted' convention needs a Protel 2.0 netlist: the original "
                            "format carries no component kind")
        elif len(no_kind) == len(netlist.components):
            problems.append(f"the 'No BOM means not fitted' convention needs the {COMPONENT_KIND!r} parameter, and no "
                            "part in the netlist carries it")

    on_nets = {node for _, nodes, _ in netlist.nets for node in nodes}
    unknown_parts = sorted({r for r, _ in pin_attrs if r not in netlist.components}, key=natural_key)
    if unknown_parts:
        problems.append(f"pin-attribute file names parts not in the netlist: {', '.join(unknown_parts)}")
    if pins_complete_asserted_by is not None:
        if not pin_attrs:
            problems.append("a completeness assertion needs a pin-attribute file")
        if not pins_complete_asserted_by.strip():
            problems.append("a completeness assertion needs the name of the person making it")
        missing = sorted(on_nets - set(pin_attrs))
        if missing:
            shown = ", ".join(f"{r}.{p}" for r, p in missing[:10])
            problems.append(f"pin-attribute file is asserted complete but lacks netlist pins: {shown}"
                            + (f" (+{len(missing) - 10} more)" if len(missing) > 10 else ""))
    if no_erc_means_no_connect and "no_erc" not in pin_columns:
        problems.append("no_erc_means_no_connect is set but the pin-attribute file has no No ERC column")
    if problems:
        raise AltiumParseError(problems)

    # A 2.0 netlist names and types its own pins. A pin-attribute file may add to that (hidden
    # pins, No ERC, sheets, unconnected pins) but must not contradict it.
    merged: dict[tuple[str, str], PinAttributes] = dict(pin_attrs)
    for key, (pin_name, pin_type) in netlist.pin_info.items():
        a = pin_attrs.get(key)
        if a is None:
            merged[key] = PinAttributes(pin_name, pin_type, None, None, None, None)
            continue
        if a.type is not None and a.type != pin_type:
            problems.append(f"pin {key[0]}.{key[1]}: the pin-attribute file says {a.type}, the netlist says {pin_type}")
        if a.name is not None and pin_name is not None and a.name != pin_name:
            problems.append(f"pin {key[0]}.{key[1]}: the pin-attribute file names it {a.name!r}, the netlist {pin_name!r}")
        merged[key] = PinAttributes(a.name or pin_name, a.type or pin_type, a.hidden, a.no_connect, a.no_erc, a.sheet)
    if problems:
        raise AltiumParseError(problems)
    file_attrs, pin_attrs = pin_attrs, merged  # file_attrs: what the pin-attribute file itself said

    pins_by_part: dict[str, set[str]] = {r: set() for r in netlist.components}
    for ref, pin in on_nets | set(pin_attrs):
        pins_by_part.setdefault(ref, set()).add(pin)

    sheets_by_part: dict[str, set[str]] = {}
    for (ref, _), a in pin_attrs.items():
        if a.sheet:
            sheets_by_part.setdefault(ref, set()).add(a.sheet)

    components = []
    for ref in sorted(netlist.components, key=natural_key):
        info = netlist.components[ref]
        pins = []
        for pin in sorted(pins_by_part[ref], key=_pin_key):
            a = pin_attrs.get((ref, pin))
            entry: dict[str, Any] = {"number": pin}
            if a is not None:
                if a.name:
                    entry["name"] = a.name
                if a.type:
                    entry["type"] = a.type
                if a.hidden is not None:
                    entry["hidden"] = a.hidden
                intentional_nc = bool(a.no_connect) or (
                    no_erc_means_no_connect and bool(a.no_erc) and (ref, pin) not in on_nets
                )
                if intentional_nc:
                    entry["no_connect"] = True
            pins.append(entry)
        comp: dict[str, Any] = {"refdes": ref, "value": info["comment"], "footprint": info["footprint"], "pins": pins}
        if no_bom_means_not_fitted and info.get("kind") in (KIND_STANDARD, KIND_NO_BOM):
            comp["dnp"] = info["kind"] == KIND_NO_BOM  # any other kind: fitting not stated
        if info.get("parameters"):
            comp["parameters"] = dict(sorted(info["parameters"].items()))
        if info.get("parameter_conflicts"):
            comp["parameter_conflicts"] = info["parameter_conflicts"]
        sheets = sheets_by_part.get(ref, set())
        if len(sheets) == 1:
            comp["sheet"] = next(iter(sheets))
        components.append(comp)

    nets = [
        {"name": name_, "nodes": [{"refdes": r, "pin": p} for r, p in nodes]}
        for name_, nodes, _ in sorted(netlist.nets, key=lambda n: n[0])
    ]

    unstated = sorted((r for r, info in netlist.components.items() if info.get("kind") not in (KIND_STANDARD, KIND_NO_BOM)),
                      key=natural_key)
    v2 = netlist.version == 2
    typed = bool(pin_attrs) and (v2 or "type" in pin_columns) and all(
        (r, p) in pin_attrs and pin_attrs[(r, p)].type for r, pins in pins_by_part.items() for p in pins
    )
    if typed and v2:
        typed_note = ("from the Protel 2.0 netlist's pin entries (connected pins only); "
                      "Altium 'Power' kept as the ambiguous type 'power'")
    elif typed:
        typed_note = "from the pin-attribute file; Altium 'Power' kept as the ambiguous type 'power'"
    elif v2:
        typed_note = "a pin added by the pin-attribute file has no electrical type"
    else:
        typed_note = "the Protel netlist carries no pin types; supply a pin-attribute file with a type for every pin"
    has_nc = bool(file_attrs) and ("no_connect" in pin_columns or (no_erc_means_no_connect and "no_erc" in pin_columns))
    if "no_connect" in pin_columns:
        nc_note = "from the pin-attribute file's intentional no-connect column"
    elif has_nc:
        nc_note = "No ERC on unconnected pins read as intentional no-connect, by declared project convention"
    else:
        nc_note = ("no intentional no-connect markers: the Protel netlist has none, and No ERC is not read as "
                   "no-connect unless the project convention is declared")
    complete_note = (
        f"asserted complete by {pins_complete_asserted_by.strip()}; checked only against netlist pins, not "
        "against an independent pin inventory" if pins_complete_asserted_by
        else "the Protel netlist lists only connected pins; supply a pin-attribute file asserted complete"
    )
    capabilities = {
        "component_values": _cap(True, "from the Protel netlist comment field; check it holds the value, not the part number"),
        "component_footprints": _cap(True, "from the Protel netlist footprint field"),
        "pin_electrical_types": _cap(typed, typed_note),
        "no_connect_markers": _cap(has_nc, nc_note),
        "complete_pin_lists": _cap(pins_complete_asserted_by is not None, complete_note),
        "hierarchy": _cap(False, "the Protel netlist carries no ports; port export for Altium is not built yet"),
        "net_ties": _cap(False, "net-tie parts are not identified by the Protel netlist"),
        "component_parameters": _cap(
            edif_parameters is not None,
            ("library parameters of each part from the EDIF export; they are what the library says and are not "
             "checked against datasheets. "
             + (f"{len(disagreements)} parameter(s) differ between the netlist and the EDIF export and are treated as "
                f"unknown: {'; '.join(disagreements[:6])}" + (f" (+{len(disagreements) - 6} more)" if len(disagreements) > 6 else "")
                if disagreements else "Every parameter both exports state agrees."))
            if edif_parameters is not None
            else "the Protel netlist does not list every parameter of a part; supply the EDIF export with --edif",
        ),
        "schematic_dnp": _cap(
            no_bom_means_not_fitted,
            f"component kind {KIND_NO_BOM!r} read as not fitted and {KIND_STANDARD!r} as fitted, by declared project "
            "convention; this is the design with no variant applied, and variant fitting is not in the netlist. "
            + (f"Fitting is not stated for {len(unstated)} part(s) whose kind is another kind, is missing or differs "
               f"between the exports: {', '.join(unstated[:10])}" + (f" (+{len(unstated) - 10} more)" if len(unstated) > 10 else "")
               if unstated else "Every part has one of those two kinds.")
            if no_bom_means_not_fitted
            else "Altium keeps fitting in variants; compare each variant's BOM instead",
        ),
    }
    doc = {
        "schema": SCHEMA_DESIGN,
        "design": {
            "name": name,
            "revision": revision,
            "source_tool": "Altium Designer",
            "source_format": "Protel netlist" + (" 2.0" if v2 else "") + (" + pin-attribute CSV" if file_attrs else ""),
            "source_netlist_sha256": netlist_sha256,
        },
        "derivation": {
            "parser": PARSER_ID,
            "parser_version": __version__,
            "inputs": {"netlist": netlist_sha256, "pin_attributes": pins_sha256, "edif_parameters": edif_sha256},
            "options": {
                "name": name,
                "revision": revision,
                "pins_complete_asserted_by": pins_complete_asserted_by,
                "no_erc_means_no_connect": no_erc_means_no_connect,
                "no_bom_means_not_fitted": no_bom_means_not_fitted,
            },
        },
        "capabilities": capabilities,
        "components": components,
        "nets": nets,
        "ports": [],
        "net_ties": [],
    }
    directives = _layout_directives(netlist.directives, edif_directives)
    if directives:
        # Only when the exports carry any, so that a design file made before this was read is
        # still exactly what the parser produces from its exports.
        doc["derivation"]["layout_directives"] = directives
    return doc


def derive(
    netlist_path: str | Path,
    name: str,
    revision: str,
    pins_path: str | Path | None = None,
    pins_complete_asserted_by: str | None = None,
    no_erc_means_no_connect: bool = False,
    no_bom_means_not_fitted: bool = False,
    edif_path: str | Path | None = None,
) -> dict[str, Any]:
    """Parse the raw exports into a typed design document."""
    netlist = parse_protel(read_text(netlist_path))
    attrs, columns = load_pin_attributes(pins_path) if pins_path else ({}, set())
    edif_parameters = None
    edif_directives = None
    edif_disputed: dict[str, dict[str, str]] = {}
    if edif_path:
        try:
            edif = read_altium_edif(edif_path)
        except EdifError as exc:
            raise AltiumParseError(exc.problems) from exc
        edif_parameters = {}
        edif_directives = edif.net_directives
        for ref, inst in edif.instances.items():
            # The export repeats properties. Identical repeats are one statement; a property stated
            # with two different values is disputed, not settled by whichever comes first.
            stated = {name: {value.strip() for value in values} for name, values in inst.properties.items()
                      if name not in EDIF_BOOKKEEPING and values}
            unsettled = {name: "stated more than once in the EDIF with different values"
                         for name, texts in stated.items() if len(texts) > 1}
            # An identifier written with two display names, or a name under two identifiers: which
            # property each value belongs to is not established, so none of them is used (A-83).
            unsettled.update({name: "its EDIF identifier and display name do not pair one to one"
                              for name in inst.ambiguous_properties() if name in stated})
            edif_parameters[ref] = {name: next(iter(texts)) for name, texts in stated.items()
                                    if name not in unsettled and next(iter(texts))}
            if unsettled:
                edif_disputed[ref] = unsettled
    return build_design(
        netlist, name, revision, sha256_text(netlist_path), attrs, columns,
        sha256_text(pins_path) if pins_path else None, pins_complete_asserted_by, no_erc_means_no_connect,
        no_bom_means_not_fitted, edif_parameters, sha256_text(edif_path) if edif_path else None, edif_disputed,
        edif_directives,
    )


#: EDIF instance properties that describe the export, not the part.
EDIF_BOOKKEEPING = frozenset({"UniqueId", "ChannelOffset"})


def _layout_directives(from_netlist: list[tuple[str, str, int]],
                       from_edif: list[tuple[str, str, str, int]] | None) -> dict[str, Any] | None:
    """What the exports say about layout, for the derivation record. None when they say nothing.

    The directives are read so that a raw export can be used as exported. They
    are not evaluated: no rule looks at a net class or a layout rule. The two
    exports are compared and a difference is recorded. A difference is a
    discrepancy in the baseline, to be explained before the baseline is
    accepted. It is not a connectivity failure, and it does not by itself show
    that the files come from different saved states: the two exporters may
    write the same rules differently (review round 14).

    A rule of the right shape whose family has not been seen in a real export
    is listed under ``unverified_families``.
    """
    if not from_netlist and not from_edif:
        return None
    netlist_rules = sorted({(net, text) for net, text, _line in from_netlist})
    record: dict[str, Any] = {"netlist": [{"net": net, "rule": text} for net, text in netlist_rules]}
    if from_edif is not None:
        edif_rules = sorted({(net, text) for net, kind, text, _line in from_edif if kind == "rule"})
        record["edif"] = [{"net": net, kind: text} for net, kind, text, _line in sorted(from_edif, key=lambda d: (d[0], d[1], d[2]))]
        record["exports_agree"] = netlist_rules == edif_rules
    record["nets"] = sorted({net for net, _t, _l in from_netlist} | {net for net, _k, _t, _l in (from_edif or [])})
    unverified = unverified_families([text for _n, text, _l in from_netlist]
                                     + [text for _n, kind, text, _l in (from_edif or []) if kind == "rule"])
    if unverified:  # absent when empty, so a design file derived before this key existed still verifies
        record["unverified_families"] = unverified
    return record


def merge_parameters(from_netlist: dict[str, str], from_edif: dict[str, str]) -> tuple[dict[str, str], list[tuple[str, str, str]]]:
    """Combine one part's parameters from the two exports.

    Returns the parameters that either export states and both agree on, and
    the (name, netlist text, EDIF text) of each one they state differently.
    A differing parameter is left out: neither export is preferred.
    """
    merged: dict[str, str] = {}
    differing: list[tuple[str, str, str]] = []
    for name in sorted(set(from_netlist) | set(from_edif)):
        a, b = from_netlist.get(name), from_edif.get(name)
        if a is not None and b is not None and a.strip() != b.strip():
            differing.append((name, a, b))
        else:
            merged[name] = (a if a is not None else b).strip()  # type: ignore[union-attr]
    return merged, differing


def verify_derivation(design_doc: dict[str, Any], netlist_path: str | Path | None, pins_path: str | Path | None,
                      edif_path: str | Path | None = None) -> list[str]:
    """Re-derive a design file from the raw exports and report every difference.

    An empty list means the file is exactly what this parser produces from
    those exports with the recorded options.
    """
    derivation = design_doc.get("derivation") or {}
    if derivation.get("parser") != PARSER_ID:
        return [f"design file was not produced by {PARSER_ID}"]
    inputs = derivation.get("inputs") or {}
    options = derivation.get("options") or {}
    if netlist_path is None:
        return ["design file records a derivation; supply --netlist to verify it"]
    if inputs.get("pin_attributes") and pins_path is None:
        return ["design file was derived with a pin-attribute file; supply --pins to verify it"]
    if not inputs.get("pin_attributes") and pins_path is not None:
        return ["--pins was supplied but the design file was derived without a pin-attribute file"]
    if inputs.get("edif_parameters") and edif_path is None:
        return ["design file took its part parameters from an EDIF export; supply it (--edif, or --connectivity when "
                "that is the same file) to verify it"]
    if not inputs.get("edif_parameters"):
        edif_path = None  # derived without one: an EDIF given only as the connectivity report plays no part
    try:
        rebuilt = derive(netlist_path, options.get("name", ""), options.get("revision", ""), pins_path,
                         options.get("pins_complete_asserted_by"), bool(options.get("no_erc_means_no_connect")),
                         bool(options.get("no_bom_means_not_fitted")), edif_path)
    except (AltiumParseError, OSError) as exc:
        return [f"re-derivation failed: {exc}"]
    if _canonical(rebuilt) == _canonical(design_doc):
        return []
    differing = sorted(k for k in set(rebuilt) | set(design_doc) if _canonical(rebuilt.get(k)) != _canonical(design_doc.get(k)))
    return [f"design file differs from re-derivation of the supplied exports in: {', '.join(differing)}"]


def _canonical(data: Any) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


def _cap(present: bool, note: str) -> dict[str, Any]:
    return {"present": present, "note": note}


def _pin_key(pin: str) -> tuple[int, str, int]:
    """Numeric pins in numeric order, then BGA-style pins (A1, A2, ... B1)."""
    if pin.isdigit():
        return (0, "", int(pin))
    letters = pin.rstrip("0123456789")
    digits = pin[len(letters):]
    return (1, letters, int(digits) if digits else -1)
