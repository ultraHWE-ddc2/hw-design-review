"""Altium "EDIF for PCB" netlist reader, for the independent connectivity report.

Export from Altium with *Design > Netlist For Project > EDIF for PCB* (an
``.EDF`` file). Rule R-VAL-001 compares the pin-to-net membership read here
with the typed design that ``parsers/altium.py`` built from the Protel
netlist. This module therefore **shares no code with that parser**: it must
not import it, and a test enforces that.

What the comparison does and does not prove: both files are written by Altium
from one compiled project, by two different exporters, and read here by two
different readers. Agreement shows that this tool read the netlist the way
Altium wrote it. It does not check Altium's own netlisting.

The layout below was established from a real Altium export (640 parts, 267
nets), not from the EDIF 2 0 0 specification. It is read line by line, and not
as general EDIF, for one reason: **Altium does not escape a double quote
inside a string**, so a property such as ``(String "0.098" (2.50mm)" )`` makes
the file invalid EDIF that a conforming reader cannot parse. Every line must
be one of the forms listed in ``_OPENERS`` and ``_LEAVES`` or a lone ``)``;
anything else stops the read with the line number, instead of being skipped.

    (edif <project>
      (library COMPONENT_LIB
        (cell <cell>                         one per library part
          (view netListView
            (interface
              (port (rename &1 "1") (direction INOUT))     every pin of the part
              (port MH1             (direction INOUT))
      (library SHEET_LIB
        (cell <first sheet>                  the whole flattened design
          (view netListView
            (contents
              (Instance U6
                (viewRef NetlistView (cellRef <cell> (LibraryRef COMPONENT_LIB)))
                (Property Comment (String "LM5050" ))
              (Net (rename &12V "12V")
                (Joined
                  (PortRef &5 (InstanceRef U6))

Names: an EDIF identifier cannot start with a digit or hold punctuation, so
Altium writes ``(rename <identifier> "<real name>")`` and refers to the
identifier afterwards. A bare identifier is its own name, less a leading
``&``. Identifiers are matched without regard to case, as EDIF defines.

A cell lists every pin of the library part, connected or not, so the pins a
part has but no net joins can be listed (``unconnected_pins``). Whether hidden
pins are included has not been established.

Altium writes the same cell several times over (in the export above, 153
definitions of 70 cells). A repeat of a library cell is accepted only when it
lists the same pins, directions and view as the first; a repeat that differs
stops the read, because it would be unknown which one an instance refers to.
The cell that holds the design's connectivity may be defined once only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from .layoutrules import parse_layout_rule

#: File name endings read as EDIF.
EDIF_SUFFIXES = (".edf", ".edif", ".edn")

#: Give up after this many problems; the file is not what this reader was built for.
_MAX_PROBLEMS = 25

_ID = r'[^\s()"]+'
_NAME = rf'(?:\(rename\s+(?P<id>{_ID})\s+"(?P<label>.*)"\)|(?P<bare>{_ID}))'


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


#: Lines that open a block closed later by a lone ")".
_OPENERS: dict[str, re.Pattern[str]] = {
    "edif": _rx(rf"^\(edif\s+{_NAME}$"),
    "keywordmap": _rx(r"^\(keywordMap$"),
    "status": _rx(r"^\(status$"),
    "written": _rx(r"^\(written$"),
    "program": _rx(r'^\(program\s+".*"$'),
    "library": _rx(rf"^\(library\s+(?P<bare>{_ID})$"),
    "technology": _rx(r"^\(technology$"),
    "numberdefinition": _rx(r"^\(numberDefinition$"),
    "cell": _rx(rf"^\(cell\s+{_NAME}$"),
    "view": _rx(rf"^\(view\s+(?P<bare>{_ID})$"),
    "interface": _rx(r"^\(interface$"),
    "contents": _rx(r"^\(contents$"),
    "instance": _rx(rf"^\(Instance\s+{_NAME}$"),
    "viewref": _rx(rf"^\(viewRef\s+(?P<bare>{_ID})$"),
    "cellref": _rx(rf"^\(cellRef\s+(?P<bare>{_ID})$"),
    "net": _rx(rf"^\(Net\s+{_NAME}$"),
    "joined": _rx(r"^\(Joined$"),
    "design": _rx(rf"^\(design\s+{_NAME}$"),
}

#: Lines complete in themselves.
_LEAVES: dict[str, re.Pattern[str]] = {
    "edifversion": _rx(r"^\(edifVersion(\s+\d+)+\)$"),
    "ediflevel": _rx(r"^\(edifLevel\s+\d+\)$"),
    "keywordlevel": _rx(r"^\(keywordLevel\s+\d+\)$"),
    "timestamp": _rx(r"^\(timeStamp(\s+\d+)+\)$"),
    "version": _rx(r'^\(version\s+".*"\)$'),
    "author": _rx(r'^\(author\s+".*"\)$'),
    "scale": _rx(r"^\(scale\s+\S+\s+\S+\s+\(unit\s+\w+\)\)$"),
    "celltype": _rx(r"^\(cellType\s+\w+\)$"),
    "viewtype": _rx(r"^\(viewType\s+\w+\)$"),
    "port": _rx(rf"^\(port\s+{_NAME}\s+\(direction\s+(?P<direction>\w+)\)\)$"),
    "libraryref": _rx(rf"^\(libraryRef\s+(?P<bare>{_ID})\)$"),
    "portref": _rx(rf"^\(PortRef\s+(?P<port>{_ID})\s+\(InstanceRef\s+(?P<instance>{_ID})\)\)$"),
}

# A property with a plain name is tried first: its name cannot be confused with its value.
_PROPERTY_PLAIN = _rx(rf'^\(Property\s+(?P<bare>{_ID})\s+\(String\s+"(?P<value>.*)"\s*\)\)$')
_PROPERTY_RENAMED = _rx(rf'^\(Property\s+\(rename\s+(?P<id>{_ID})\s+"(?P<label>.*?)"\)\s+\(String\s+"(?P<value>.*)"\s*\)\)$')


#: Net properties that are layout directives, by identifier (casefolded): what each is.
_NET_DIRECTIVES = {"classname": "class", "rule": "rule"}


class EdifError(ValueError):
    """The file is not an Altium EDIF-for-PCB netlist this reader can read in full."""

    def __init__(self, source: str, problems: list[str]):
        self.problems = problems
        super().__init__(f"{source}: cannot read as an Altium EDIF netlist:\n  - " + "\n  - ".join(problems))


@dataclass
class EdifCell:
    name: str
    line: int
    view: str | None = None  # identifier of the cell's view, casefolded
    ports: dict[str, str] = field(default_factory=dict)  # identifier (casefolded) -> pin number
    directions: dict[str, str] = field(default_factory=dict)  # pin number -> EDIF direction, upper case
    has_contents: bool = False
    interfaces: int = 0  # interface blocks seen in this definition; one is supported


@dataclass
class EdifInstance:
    designator: str
    line: int
    cell: str | None = None  # cell identifier, casefolded
    view: str | None = None  # view identifier the instance refers to, casefolded
    library: str | None = None  # library identifier, casefolded
    properties: dict[str, list[str]] = field(default_factory=dict)  # property name -> values, in file order
    #: property identifier (casefolded) -> every display name it was written with. One identifier
    #: under two names, or one name under two identifiers, is not one property (A-83).
    property_names: dict[str, set[str]] = field(default_factory=dict)

    def ambiguous_properties(self) -> set[str]:
        """Display names whose identity the file does not establish."""
        idents: dict[str, set[str]] = {}
        for ident, names in self.property_names.items():
            for name in names:
                idents.setdefault(name, set()).add(ident)
        return ({name for names in self.property_names.values() if len(names) > 1 for name in names}
                | {name for name, found in idents.items() if len(found) > 1})

    def first(self, name: str) -> str | None:
        """First value of a property, by its real name; None when absent or empty."""
        values = self.properties.get(name)
        return (values[0] or None) if values else None


@dataclass
class EdifNetlist:
    source: str
    instances: dict[str, EdifInstance] = field(default_factory=dict)  # designator (upper case) -> instance
    #: designator -> every pin number its library cell lists.
    pins: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: (net name, ((designator, pin), ...), line of the net).
    nets: list[tuple[str, tuple[tuple[str, str], ...], int]] = field(default_factory=list)
    #: Layout directives on nets: (net name, "class" or "rule", text, line). They carry no
    #: connectivity; they are kept so that a run can say they were read and not evaluated.
    net_directives: list[tuple[str, str, str, int]] = field(default_factory=list)

    def entries(self) -> list[tuple[int, str, str, str]]:
        """(line, designator, pin, net) for every pin on a net."""
        return [(line, ref, pin, name) for name, nodes, line in self.nets for ref, pin in nodes]

    def unconnected_pins(self) -> list[tuple[str, str]]:
        """Pins a part's library cell lists that no net joins."""
        joined = {node for _name, nodes, _line in self.nets for node in nodes}
        return [(ref, pin) for ref, pins in self.pins.items() for pin in pins if (ref, pin) not in joined]


def _name(match: re.Match[str]) -> tuple[str, str]:
    """(identifier casefolded, real name) from a line matched with ``_NAME``."""
    groups = match.groupdict()
    if groups.get("bare") is not None:
        bare = groups["bare"]
        return bare.casefold(), bare[1:] if bare.startswith("&") else bare
    return groups["id"].casefold(), groups["label"]


def read_altium_edif(path: str | Path) -> EdifNetlist:
    """Read an Altium EDIF-for-PCB netlist. Raises ``EdifError`` listing every problem found."""
    source = str(path)
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    return parse_altium_edif(text, source)


def parse_altium_edif(text: str, source: str = "<text>") -> EdifNetlist:
    problems: list[str] = []
    libraries: dict[str, dict[str, EdifCell]] = {}
    instances: dict[str, EdifInstance] = {}  # identifier -> instance
    designators: dict[str, int] = {}  # designator -> line first seen
    raw_nets: list[tuple[str, list[tuple[str, str, int]], int]] = []
    net_names: dict[str, int] = {}
    net_idents: dict[str, int] = {}  # identifier (casefolded) -> line first seen
    stack: list[tuple[str, int]] = []  # (block kind, line opened)
    library: dict[str, EdifCell] | None = None
    library_id: str | None = None
    cell: EdifCell | None = None
    repeat_of: EdifCell | None = None  # the earlier definition, while reading a repeated cell
    instance: EdifInstance | None = None
    net_nodes: list[tuple[str, str, int]] | None = None
    net_joined = 0  # Joined blocks seen in the net being read
    net_name: str | None = None  # display name of the net being read
    net_directives: list[tuple[str, str, str, int]] = []
    design_blocks = 0
    design_cell: str | None = None
    design_library: str | None = None

    def inside(*kinds: str) -> bool:
        """True when the innermost open blocks are exactly ``kinds`` (outermost first)."""
        return tuple(k for k, _ in stack[-len(kinds):]) == kinds

    def problem(line_no: int, message: str) -> None:
        problems.append(f"line {line_no}: {message}")
        if len(problems) >= _MAX_PROBLEMS:
            raise EdifError(source, problems + ["stopped: too many problems"])

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if line == ")":
            if not stack:
                problem(line_no, "a block is closed that was never opened")
                continue
            kind, _opened = stack.pop()
            if kind == "library":
                library = library_id = None
            elif kind == "cell":
                if cell is not None and repeat_of is not None:
                    if cell.has_contents or repeat_of.has_contents:
                        # Instances and nets are collected for the whole file, so two definitions of
                        # the cell that holds them cannot be told apart or compared (A-66).
                        problem(cell.line, f"cell {cell.name!r}, which holds connectivity, is defined more than once "
                                           f"(first at line {repeat_of.line})")
                    elif (cell.ports != repeat_of.ports or cell.directions != repeat_of.directions
                          or cell.view != repeat_of.view):
                        problem(cell.line, f"cell {cell.name!r} is defined again with different pins or a different "
                                           f"view (first at line {repeat_of.line})")
                cell = repeat_of = None
            elif kind == "instance":
                instance = None
            elif kind == "net":
                net_nodes = None
            continue
        if line.casefold().startswith("(property"):
            match = _PROPERTY_PLAIN.match(line) or _PROPERTY_RENAMED.match(line)
            if match is None:
                problem(line_no, f"property line not in the expected form: {line[:80]!r}")
            elif inside("net") and net_nodes is not None:
                # A layout directive on a net: the ECAD tool writes a net class and layout rules
                # as properties after the net's Joined block. Only those two, only there. Any
                # other property in a net is refused: nothing is skipped because it is unknown.
                ident, name = _name(match)
                if not net_joined:
                    problem(line_no, f"net property {name!r} before the net's Joined block")
                elif ident not in _NET_DIRECTIVES:
                    problem(line_no, f"net property {name!r} is not one this reader knows (ClassName, Rule)")
                elif not match.group("value").strip():
                    problem(line_no, f"net property {name!r} is empty")
                elif _NET_DIRECTIVES[ident] == "rule" and parse_layout_rule(match.group("value")) is None:
                    problem(line_no, f"net property {name!r} does not hold a layout rule (a rule name, then its settings "
                                     f"in square brackets): {match.group('value')[:40]!r}")
                else:
                    net_directives.append((net_name or "", _NET_DIRECTIVES[ident], match.group("value"), line_no))
            elif instance is None or not inside("instance"):
                problem(line_no, "property outside a component instance")
            else:
                ident, name = _name(match)
                instance.properties.setdefault(name, []).append(match.group("value"))
                instance.property_names.setdefault(ident, set()).add(name)
            continue

        for kind, pattern in _LEAVES.items():
            match = pattern.match(line)
            if match:
                break
        else:
            kind, match = "", None
        if match:
            if kind == "port":
                if cell is None or not inside("cell", "view", "interface"):
                    problem(line_no, "port outside a cell interface")
                    continue
                ident, pin = _name(match)
                if ident in cell.ports:
                    problem(line_no, f"cell {cell.name!r} lists port identifier {ident!r} twice")
                elif pin in cell.directions:
                    problem(line_no, f"cell {cell.name!r} lists pin {pin!r} twice")
                else:
                    cell.ports[ident] = pin
                    cell.directions[pin] = match.group("direction").upper()
            elif kind == "libraryref":
                if inside("instance", "viewref", "cellref") and instance is not None:
                    if instance.library is not None:
                        problem(line_no, f"{instance.designator} has more than one library reference; one is supported")
                    instance.library = match.group("bare").casefold()
                elif inside("design", "cellref"):
                    if design_library is not None:
                        problem(line_no, "the design block has more than one library reference; one is supported")
                    design_library = match.group("bare").casefold()
                else:
                    problem(line_no, "library reference outside a component instance or the design block")
            elif kind == "portref":
                if net_nodes is None or not inside("net", "joined"):
                    problem(line_no, "pin reference outside a net")
                else:
                    net_nodes.append((match.group("instance").casefold(), match.group("port").casefold(), line_no))
            continue

        for kind, pattern in _OPENERS.items():
            match = pattern.match(line)
            if match:
                break
        else:
            problem(line_no, f"not a line this reader knows: {line[:80]!r}")
            continue
        if kind == "library":
            library_id = match.group("bare").casefold()
            if library_id in libraries:
                problem(line_no, f"library {library_id!r} appears twice")
            library = libraries.setdefault(library_id, {})
        elif kind == "cell":
            ident, name = _name(match)
            cell = EdifCell(name, line_no)
            if library is None or not inside("library"):
                problem(line_no, "cell outside a library")
            elif ident in library:
                repeat_of = library[ident]  # compared with the first definition when the cell closes
            else:
                library[ident] = cell
        elif kind == "contents":
            if cell is None or not inside("cell", "view"):
                problem(line_no, "contents outside a cell")
            else:
                if cell.has_contents:
                    problem(line_no, f"cell {cell.name!r} has more than one contents block; one is supported")
                cell.has_contents = True
        elif kind == "interface":
            # Structure that is stated once is read once. A second interface, contents or Joined
            # block is not merged into the first: the file is refused (A-78 and our own probes).
            if cell is not None and inside("cell", "view"):
                if cell.interfaces:
                    problem(line_no, f"cell {cell.name!r} has more than one interface block; one is supported")
                cell.interfaces += 1
        elif kind == "joined":
            if net_nodes is not None and inside("net"):
                if net_joined:
                    problem(line_no, "a net has more than one Joined block; one is supported")
                net_joined += 1
        elif kind == "instance":
            ident, name = _name(match)
            instance = EdifInstance(name.upper(), line_no)
            if not inside("cell", "view", "contents"):
                problem(line_no, "component instance outside a sheet's contents")
            elif ident in instances:
                problem(line_no, f"instance identifier {ident!r} appears twice")
            elif instance.designator in designators:
                problem(line_no, f"designator {instance.designator} appears twice "
                                 f"(first at line {designators[instance.designator]})")
            else:
                instances[ident] = instance
                designators[instance.designator] = line_no
        elif kind == "view":
            if cell is not None and inside("cell"):
                if cell.view is not None:
                    problem(line_no, f"cell {cell.name!r} has more than one view; only one is supported")
                cell.view = match.group("bare").casefold()
            else:
                problem(line_no, "view outside a cell")
        elif kind == "viewref":
            if instance is not None and inside("instance"):
                # One instance names one view of one cell. A second reference is not an
                # alternative to choose from: every reference is validated, and a file that carries
                # two is refused rather than read by whichever came last (A-78).
                if instance.view is not None:
                    problem(line_no, f"{instance.designator} has more than one view reference; one is supported")
                instance.view = match.group("bare").casefold()
            else:
                problem(line_no, "view reference outside a component instance")
        elif kind == "cellref":
            if inside("instance", "viewref") and instance is not None:
                if instance.cell is not None:
                    problem(line_no, f"{instance.designator} has more than one cell reference; one is supported")
                instance.cell = match.group("bare").casefold()
            elif inside("design"):
                if design_cell is not None:
                    problem(line_no, "the design block refers to more than one cell")
                design_cell = match.group("bare").casefold()
            else:
                problem(line_no, "cell reference outside a component instance or the design block")
        elif kind == "net":
            ident, name = _name(match)
            net_nodes = []
            net_joined = 0
            net_name = name
            if not inside("cell", "view", "contents"):
                problem(line_no, "net outside a sheet's contents")
            elif ident in net_idents:
                # Two nets under one identifier, whatever their display names: which is meant is
                # not knowable from the file (A-73).
                problem(line_no, f"net identifier {ident!r} is used twice (first at line {net_idents[ident]})")
            elif name in net_names:
                problem(line_no, f"net {name!r} appears twice (first at line {net_names[name]})")
            else:
                net_names[name] = line_no
                net_idents[ident] = line_no
                raw_nets.append((name, net_nodes, line_no))
        elif kind == "design":
            design_blocks += 1
        stack.append((kind, line_no))

    for kind, opened in stack:
        problem(opened, f"{kind} block is never closed; the file may be truncated")
    if design_blocks == 0:
        problems.append("no design block; the file may be truncated")
    elif design_blocks > 1:
        problems.append(f"{design_blocks} design blocks; exactly one is supported")
    sheets = [c for cells in libraries.values() for c in cells.values() if c.has_contents]
    if len(sheets) != 1:
        problems.append(f"expected one cell holding the flattened design, found {len(sheets)}; "
                        "a hierarchical EDIF netlist is not supported")
    elif design_blocks == 1:
        # The design block says which cell is the design. The connectivity read above came from
        # the one cell with contents, so the two must be the same cell (A-55).
        root = libraries.get(design_library or "", {}).get(design_cell or "")
        if root is None:
            problems.append(f"the design block refers to cell {design_cell!r} in library {design_library!r}, "
                            "which is not defined")
        elif root is not sheets[0]:
            problems.append(f"the design block selects cell {root.name!r}, which is not the cell holding the "
                            f"connectivity ({sheets[0].name!r}); the file is inconsistent or not a flat netlist")

    result = EdifNetlist(source)
    result.net_directives = net_directives
    cell_of: dict[str, EdifCell] = {}  # instance identifier -> its library cell
    for ident, inst in instances.items():
        found = libraries.get(inst.library or "", {}).get(inst.cell or "")
        if found is None:
            problems.append(f"line {inst.line}: {inst.designator} refers to a cell that is not defined "
                            f"({inst.cell!r} in library {inst.library!r})")
            continue
        if found.has_contents:
            problems.append(f"line {inst.line}: {inst.designator} is an instance of a sheet, not of a part; "
                            "a hierarchical EDIF netlist is not supported")
            continue
        if inst.view != found.view:
            problems.append(f"line {inst.line}: {inst.designator} refers to view {inst.view!r} of cell "
                            f"{found.name!r}, whose view is {found.view!r}")
            continue
        cell_of[ident] = found
        result.instances[inst.designator] = inst
        result.pins[inst.designator] = tuple(found.ports.values())
    for name, nodes, line in raw_nets:
        resolved: list[tuple[str, str]] = []
        for inst_id, port_id, node_line in nodes:
            inst = instances.get(inst_id)
            if inst is None:
                problems.append(f"line {node_line}: net {name!r} refers to an instance that is not defined ({inst_id!r})")
                continue
            found = cell_of.get(inst_id)
            if found is None:
                continue  # already reported with the instance
            pin = found.ports.get(port_id)
            if pin is None:
                problems.append(f"line {node_line}: net {name!r} refers to pin {port_id!r} of {inst.designator}, "
                                f"which its cell {found.name!r} does not list")
                continue
            if (inst.designator, pin) in resolved:
                problems.append(f"line {node_line}: net {name!r} lists pin {inst.designator}.{pin} more than once")
                continue
            resolved.append((inst.designator, pin))
        result.nets.append((name, tuple(resolved), line))
    if problems:
        raise EdifError(source, problems[:_MAX_PROBLEMS])
    return result
