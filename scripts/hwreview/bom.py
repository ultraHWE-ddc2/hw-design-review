"""Bill-of-materials loading (CSV or XLSX), one file per assembly variant.

Handles the shapes BOM exports actually come in: grouped lines with a
designator list ("C1, C2, C5-C7") or one line per part; title rows above the
header; UTF-8 or Windows-1252 text; comma, semicolon or tab delimiters; a DNP
column ("DNP" = not fitted) or a fitted column ("Fitted" = yes, inverted).

An ``.xlsx`` workbook is read as exported (``xlsx.read_sheet``), so the file
hashed in the manifest is the one the ECAD tool wrote. A text field the
workbook stores as a **number** (a part number that lost its leading zero, a
footprint such as 0603 stored as 603) is reported as a row issue: the loader
cannot know what the cell was meant to hold.

Some exports repeat the header on the next row (a caption row, then the ECAD
field names). A row whose designator cell is itself a designator caption is
skipped.

Load problems are collected in ``Bom.issues`` rather than raised, so the BOM
rules can report them as indeterminate results with row numbers.

Row numbers are physical rows in the file (the header counts), matching what an
engineer sees when the file is opened in Excel.
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from .xlsx import XlsxError, read_sheet

FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "refdes": (
        "designator",
        "designators",
        "refdes",
        "ref des",
        "reference",
        "references",
        "reference designator",
        "reference designators",
        "part reference",
        "ref",
    ),
    "quantity": ("quantity", "qty", "qnty", "count"),
    "value": ("value", "comment", "val"),
    "footprint": ("footprint", "package", "pcb footprint", "case", "case/package"),
    "mpn": (
        "mpn",
        "manufacturer part number",
        "mfr part number",
        "mfr. part number",
        "manufacturer pn",
        "mfr pn",
        "mfg part number",
        "manufacturer part #",
        "manufacturer part number 1",
    ),
    "manufacturer": ("manufacturer", "mfr", "mfr.", "mfg", "manufacturer name", "manufacturer 1"),
    "dnp": ("dnp", "dni", "dnf", "do not populate", "do not place", "no fit", "not fitted"),
    "fitted": ("fitted", "populate", "populated", "install", "installed", "fit", "mount"),
}

_TRUE = {"yes", "y", "true", "1", "x"}
_FALSE = {"no", "n", "false", "0", "", "-"}
_DNP_WORDS = {"dnp", "dni", "dnf", "nf", "nofit", "no fit", "not fitted", "do not populate", "do not place", "do not install"}
_FIT_WORDS = {"fitted", "fit", "populate", "populated", "install", "installed", "place"}


@dataclass(frozen=True)
class BomLine:
    row: int
    refdes: tuple[str, ...]
    quantity: int | None
    quantity_raw: str
    value: str | None
    footprint: str | None
    mpn: str | None
    manufacturer: str | None
    dnp: bool | None  # None when the DNP state could not be read

    @property
    def first_refdes(self) -> str:
        return self.refdes[0] if self.refdes else f"row{self.row}"


@dataclass(frozen=True)
class Bom:
    variant: str
    source: str
    lines: tuple[BomLine, ...]
    columns: Mapping[str, str]  # logical field -> header text found
    dnp_known: bool  # the file carries DNP information (column, or value tokens when configured)
    issues: tuple[tuple[int, str], ...] = field(default_factory=tuple)  # (row, problem)
    #: Filled by ``apply_fitting_declaration``. Netlist parts this BOM does not list that are read
    #: as not fitted, each with the reason.
    absent_not_fitted: Mapping[str, str] = field(default_factory=dict)
    #: Netlist parts this BOM does not list and nothing explains: their fitting is unknown.
    absent_unknown: frozenset[str] = frozenset()
    #: Where the fitting state comes from when it is not a column of this file.
    fitting_basis: str = ""

    def has_column(self, logical: str) -> bool:
        return logical in self.columns

    def lines_by_refdes(self) -> dict[str, list[BomLine]]:
        result: dict[str, list[BomLine]] = {}
        for line in self.lines:
            for ref in line.refdes:
                result.setdefault(ref, []).append(line)
        return result

    def dnp_state(self) -> dict[str, bool | None]:
        """refdes -> True (not fitted), False (fitted), None (unknown).

        A designator on several lines that disagree about fitting is unknown.
        """
        seen: dict[str, set[bool | None]] = {}
        for line in self.lines:
            for ref in line.refdes:
                seen.setdefault(ref, set()).add(line.dnp if self.dnp_known else None)
        state = {ref: (next(iter(states)) if len(states) == 1 else None) for ref, states in seen.items()}
        for ref in self.absent_not_fitted:
            state.setdefault(ref, True)
        for ref in self.absent_unknown:
            state.setdefault(ref, None)
        return state

    def fitting_fact(self, ref: str) -> str:
        """One line saying what this BOM establishes about a part's fitting, without row numbers."""
        if ref in self.absent_not_fitted:
            return f"{ref}: not on BOM {self.variant}; {self.absent_not_fitted[ref]}"
        if ref in self.absent_unknown:
            return f"{ref}: not on BOM {self.variant}; fitting unknown"
        lines = self.lines_by_refdes().get(ref)
        return f"{ref}: dnp={lines[0].dnp}" if lines else f"{ref}: not on BOM {self.variant}"


def apply_fitting_declaration(boms: tuple[Bom, ...], full_bom: str,
                              schematic_dnp: Mapping[str, bool | None]) -> tuple[Bom, ...]:
    """Read fitting from which BOM lists a part, under the engineer's ``fitting_from_boms`` declaration.

    The declaration says: BOMs list fitted parts only, and the BOM named
    ``full_bom`` is the design with no variation applied. Altium writes its
    variant BOMs this way. ``schematic_dnp`` maps every netlist part that is
    expected on a BOM to its schematic not-fitted attribute (None when the
    netlist does not say).

    For each BOM that has no DNP or Fitted column of its own:

    * a part it lists is fitted;
    * a part it does not list, which the full BOM lists, is not fitted in it;
    * a part no BOM lists, which the schematic marks not fitted, is not fitted;
    * any other netlist part it does not list has unknown fitting. Nothing is
      assumed about it, and R-BOM-001 still reports it as missing.

    A BOM that states fitting in a column is left exactly as loaded.
    """
    full = next((b for b in boms if b.variant == full_bom), None)
    if full is None:
        raise BomError(f"fitting_from_boms names full BOM {full_bom!r}, which is not one of the BOMs supplied")
    on_full = full.lines_by_refdes()
    resolved: list[Bom] = []
    for bom in boms:
        if bom.dnp_known:
            resolved.append(bom)
            continue
        listed = bom.lines_by_refdes()
        not_fitted: dict[str, str] = {}
        unknown: set[str] = set()
        for ref, marked in schematic_dnp.items():
            if ref in listed:
                continue
            if bom is not full and ref in on_full:
                not_fitted[ref] = f"listed on full BOM {full.variant}"
            elif marked is True:
                not_fitted[ref] = "marked not fitted in the schematic and listed on no BOM"
            else:
                unknown.add(ref)
        basis = ("lists fitted parts only (declared); it is the full BOM" if bom is full
                 else f"lists fitted parts only (declared); compared with full BOM {full.variant}")
        resolved.append(replace(
            bom, lines=tuple(replace(line, dnp=False) for line in bom.lines), dnp_known=True,
            absent_not_fitted=not_fitted, absent_unknown=frozenset(unknown), fitting_basis=basis,
        ))
    return tuple(resolved)


class BomError(ValueError):
    pass


#: Text fields in which a number-typed spreadsheet cell means something may have been lost.
_TEXT_FIELDS = ("refdes", "value", "footprint", "mpn", "manufacturer")


def load_bom(
    path: str | Path,
    variant: str,
    column_map: Mapping[str, str] | None = None,
    dnp_in_value: bool = False,
) -> Bom:
    """Load one variant's BOM from a CSV file or an Excel workbook, chosen by file extension."""
    if Path(path).suffix.casefold() == ".xlsx":
        try:
            sheet = read_sheet(path)
        except XlsxError as exc:
            raise BomError(str(exc)) from exc
        return _bom_from_rows(path, variant, [list(r) for r in sheet.rows], sheet.numeric, column_map, dnp_in_value)
    return load_bom_csv(path, variant, column_map, dnp_in_value)


def load_bom_csv(
    path: str | Path,
    variant: str,
    column_map: Mapping[str, str] | None = None,
    dnp_in_value: bool = False,
) -> Bom:
    """Load one variant's BOM from CSV."""
    text = _read_text(Path(path))
    rows = list(csv.reader(io.StringIO(text), dialect=_sniff(text)))
    return _bom_from_rows(path, variant, rows, frozenset(), column_map, dnp_in_value)


def _bom_from_rows(
    path: str | Path,
    variant: str,
    rows: list[list[str]],
    numeric: frozenset[tuple[int, int]],
    column_map: Mapping[str, str] | None,
    dnp_in_value: bool,
) -> Bom:
    """Build a BOM from rows of text. ``numeric`` holds the (row, column) of number-typed cells."""
    header_index, columns = _find_header(rows, column_map or {})
    if header_index is None:
        raise BomError(f"{path}: no header row with a designator column found in the first 20 rows")
    header = [_norm_header(h) for h in rows[header_index]]
    index = {logical: header.index(_norm_header(text_)) for logical, text_ in columns.items()}
    refdes_captions = set(FIELD_ALIASES["refdes"]) | {_norm_header(columns["refdes"])}

    lines: list[BomLine] = []
    issues: list[tuple[int, str]] = []
    width = len(rows[header_index])
    for offset, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        if not any(cell.strip() for cell in row):
            continue
        ref_col = index["refdes"]
        if ref_col < len(row) and _norm_header(row[ref_col]) in refdes_captions:
            continue  # a second header row (caption row followed by field names)
        flagged: set[int] = set()  # one report per cell, even when two fields are mapped to one column
        for logical in _TEXT_FIELDS:
            col = index.get(logical)
            if col is not None and col not in flagged and (offset - 1, col) in numeric:
                flagged.add(col)
                issues.append((offset, f"{columns[logical]} cell is stored as a number ({row[col].strip()}), not text; "
                                       "leading zeros or formatting may have been lost"))
        if len(row) < width:
            # An absent cell is not a blank cell: truncated rows are reported and their missing
            # fields are unknown, never read as empty (Astra A-29).
            issues.append((offset, f"row has {len(row)} cells but the header has {width}; missing cells are unknown"))

        def cell(logical: str) -> str | None:
            i = index.get(logical)
            if i is None or i >= len(row):
                return None
            return row[i].strip()

        refs_raw = cell("refdes") or ""
        if not refs_raw:
            issues.append((offset, "row has content but no designator"))
            continue
        refs, ref_issues = expand_refdes(refs_raw)
        issues.extend((offset, msg) for msg in ref_issues)
        qty_raw = cell("quantity") or ""
        quantity: int | None = None
        if qty_raw:
            try:
                q = float(qty_raw)
                quantity = int(q) if q.is_integer() else None
            except ValueError:
                quantity = None
        value = cell("value") or None
        dnp, dnp_problem = _line_dnp(cell, columns, value, dnp_in_value)
        if dnp_problem:
            issues.append((offset, dnp_problem))
        lines.append(
            BomLine(
                row=offset,
                refdes=tuple(refs),
                quantity=quantity,
                quantity_raw=qty_raw,
                value=value,
                footprint=cell("footprint") or None,
                mpn=cell("mpn") or None,
                manufacturer=cell("manufacturer") or None,
                dnp=dnp,
            )
        )
    dnp_known = "dnp" in columns or "fitted" in columns or dnp_in_value
    return Bom(variant, str(path), tuple(lines), columns, dnp_known, tuple(issues))


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def _sniff(text: str) -> type[csv.Dialect] | str:
    try:
        return csv.Sniffer().sniff(text[:8192], delimiters=",;\t")
    except csv.Error:
        return "excel"


def _norm_header(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().strip(":").casefold())


def _find_header(rows: list[list[str]], column_map: Mapping[str, str]) -> tuple[int | None, dict[str, str]]:
    overrides = {k: _norm_header(v) for k, v in column_map.items()}
    for i, row in enumerate(rows[:20]):
        normed = [_norm_header(c) for c in row]
        columns: dict[str, str] = {}
        for logical, aliases in FIELD_ALIASES.items():
            wanted = (overrides[logical],) if logical in overrides else aliases
            for alias in wanted:
                if alias in normed:
                    columns[logical] = row[normed.index(alias)]
                    break
        if "refdes" in columns:
            return i, columns
    return None, {}


_RANGE = re.compile(r"^([A-Za-z_]+)(\d+)-(?:([A-Za-z_]+))?(\d+)$")


def expand_refdes(cell: str) -> tuple[list[str], list[str]]:
    """Split a designator cell into designators, expanding ranges like C5-C7."""
    refs: list[str] = []
    issues: list[str] = []
    for token in re.split(r"[,;\s]+", cell.strip()):
        if not token:
            continue
        token = token.upper()
        match = _RANGE.match(token)
        if match:
            prefix, start, prefix2, end = match.groups()
            if prefix2 not in (None, prefix):
                issues.append(f"range {token!r} mixes prefixes; kept as written")
                refs.append(token)
                continue
            lo, hi = int(start), int(end)
            if hi < lo or hi - lo > 1000:
                issues.append(f"range {token!r} is not expandable; kept as written")
                refs.append(token)
                continue
            refs.extend(f"{prefix}{n}" for n in range(lo, hi + 1))
        else:
            refs.append(token)
    return refs, issues


def parse_dnp(raw: str, inverted: bool) -> bool | None:
    """Read a DNP cell. ``inverted`` is True for a 'Fitted'-style column."""
    text = raw.strip().casefold()
    if text in _DNP_WORDS:
        return True
    if text in _FIT_WORDS:
        return False
    if text in _TRUE:
        return not inverted
    if text in _FALSE:
        # An empty fitted cell is ambiguous; an empty DNP cell means fitted.
        if inverted and text == "":
            return None
        return inverted if text != "" else False
    return None


def _line_dnp(cell, columns: Mapping[str, str], value: str | None, dnp_in_value: bool) -> tuple[bool | None, str]:
    """Fitting state of one line, and a problem description when it cannot be read.

    When the BOM has both a DNP and a Fitted column, both are read and must
    agree; a disagreement leaves the state unknown.
    """
    readings: dict[str, bool | None] = {}
    for logical, inverted in (("dnp", False), ("fitted", True)):
        if logical not in columns:
            continue
        raw = cell(logical)
        if raw is None:
            readings[logical] = None
            continue
        readings[logical] = parse_dnp(raw, inverted=inverted)
    if readings:
        cells = ", ".join(f"{k}={cell(k)!r}" for k in readings)
        if any(v is None for v in readings.values()):
            return None, f"cannot read fitting state ({cells})"
        if len(set(readings.values())) > 1:
            return None, f"DNP and Fitted columns disagree ({cells})"
        return next(iter(readings.values())), ""
    if dnp_in_value:
        tokens = {t.casefold() for t in re.split(r"[\s/,;]+", value or "") if t}
        return bool(tokens & _DNP_WORDS), ""
    return None, ""


# --------------------------------------------------------------------------- values

_PREFIX_MULT = {
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
    # Capitals as written in many schematic comments ("100NF", "10UF", "22PF"). P, N and U have
    # no other meaning; M stays mega and m milli, which only their case can tell apart.
    "P": 1e-12,
    "N": 1e-9,
    "U": 1e-6,
    "": 1.0,
}
_UNITS = {"ω": "ohm", "ohm": "ohm", "ohms": "ohm", "f": "F", "h": "H", "v": "V", "a": "A", "w": "W", "hz": "Hz"}
_SMALL = "pnuµμmPNU"
_PREFIXES = _SMALL + "kKMG"
_UNIT = r"Ω|[Oo][Hh][Mm][Ss]?|[Hh][Zz]|[FfHhVvAaWw]"
# The prefix-as-decimal-point form ("4k7", "2u2"). The digits after the prefix are limited so
# that JEDEC part numbers ("1N4148", "2N7002") are read as names, not as 1.4148 nano-anything.
_RKM_SMALL = re.compile(rf"^(\d+)([{_SMALL}])(\d{{0,2}})({_UNIT})?$")
_RKM_LARGE = re.compile(rf"^(\d+)([kKMGRr])(\d{{0,3}})({_UNIT})?$")
_PLAIN = re.compile(rf"^(\d*\.?\d+)([{_PREFIXES}]?)({_UNIT})?$")
#: A number in exponent notation with a signed exponent ("8.85352E+12", "1e-9").
_EXPONENT = re.compile(r"^(\d*\.?\d+)[eE]([+-]\d{1,3})$")
#: The same with the sign omitted ("1E3"). Safe only on a part class declared numeric: elsewhere
#: a letter E between digits may be part of a name (round 12, point 2).
_EXPONENT_UNSIGNED = re.compile(r"^(\d*\.?\d+)[eE](\d{1,3})$")
#: A single letter that a resistor or capacitor value field may carry as a tolerance grade
#: (EIA: F 1%, G 2%, J 5%, K 10%, M 20%, D 0.5%, C 0.25%, B 0.1%). Written apart after a
#: value it is not distinguishable from a unit letter (F farad) without a field convention,
#: so it makes the comparison indeterminate rather than a unit mismatch (round 12, point 3).
_GRADE_LETTERS = "FGJKMDCB"
_DETACHED_GRADE = re.compile(rf"\s[{_GRADE_LETTERS}]$")
#: The grade letters that are also a multiplier (K, M, G) or a unit (F). Written apart after a
#: value, each has two readings. The others (J, D, C, B) cannot change the number.
_AMBIGUOUS_GRADES = "FGKM"
_PLAIN_GRADES = "JDCB"
#: A number with a prefix and no unit ("10k"), and a unit on its own ("V").
_PREFIXED = re.compile(rf"\d*\.?\d+[{_PREFIXES}]")
_BARE_UNIT = re.compile(rf"(?:{_UNIT})")
#: A value with a letter as its decimal point and no unit ("4k7", "10R5", "2u2").
_LETTER_POINT = re.compile(rf"\d+[{_PREFIXES}Rr]\d{{1,3}}")
#: A token that is only a prefix and/or unit, written apart from its number ("10 F", "4.7 kΩ").
_UNIT_TOKEN = re.compile(rf"^([{_PREFIXES}]?)({_UNIT})$|^[{_PREFIXES}]$")


def _unit(raw: str | None) -> str | None:
    return _UNITS.get(raw.lower()) if raw else None
_DIELECTRIC = {"X7R": "X7R", "X5R": "X5R", "X7S": "X7S", "X6S": "X6S", "X8R": "X8R", "Y5V": "Y5V", "Z5U": "Z5U",
               "C0G": "C0G", "COG": "C0G", "NP0": "C0G", "NPO": "C0G"}


@dataclass(frozen=True)
class ParsedValue:
    text: str  # canonical text: casefolded, whitespace collapsed
    number: Decimal | None  # nominal value in base units when the leading value parses; exact, never a float
    unit: str | None
    attributes: Mapping[str, Any] = field(default_factory=dict)  # voltage, tolerance, power, current, dielectric
    #: Attribute kinds stated more than once with different values ("50V 16V").
    conflicting: Mapping[str, tuple[Any, ...]] = field(default_factory=dict)
    #: Tokens after the nominal value that are not a recognised attribute.
    unparsed: tuple[str, ...] = ()
    #: The leading token as written, when it is digits only with no prefix or unit ("10", "1053101110").
    bare: str | None = None
    #: The text with spacing collapsed and case kept: "4m7" and "4M7" are a thousand million apart.
    raw: str = ""


@dataclass(frozen=True)
class ValueComparison:
    #: True agree, False differ, None cannot be decided (missing or ambiguous).
    match: bool | None
    reason: str
    aspect: str | None = None  # what differs or is ambiguous: "nominal", "unit", "voltage", ...
    #: What was not compared on an agreeing value, for a visible note (round 4 deviation 4).
    uncompared: tuple[str, ...] = ()
    #: The aspect kinds behind ``uncompared`` ("voltage", "text").
    uncompared_aspects: tuple[str, ...] = ()
    #: Aspects positively compared and found in agreement; only these can close a finding (A-46).
    compared: tuple[str, ...] = ()


#: Power of ten for each prefix. Values are kept as exact decimals: a tolerance wide enough to
#: absorb floating-point error is also wide enough to call two different numbers equal (A-53).
_PREFIX_EXP = {prefix: round(math.log10(mult)) for prefix, mult in _PREFIX_MULT.items()}


def _scaled(digits: str, prefix: str) -> Decimal:
    return Decimal(digits).scaleb(_PREFIX_EXP[prefix])


def _number(token: str, letter_point: bool = False) -> tuple[Decimal, str | None] | None:
    """Read one token as a number with a unit.

    ``letter_point`` allows a prefix letter used as the decimal point ("4k7",
    "4n7"). That notation is only safe on parts known to carry a numeric value
    (resistors, capacitors, inductors): on anything else "4N25" is an
    optocoupler, not 4.25 nF, so the token is left to be compared as text
    (Astra A-50).
    """
    match = _RKM_SMALL.match(token) or _RKM_LARGE.match(token)
    if match and match.group(3) and not letter_point:
        return None
    if match:
        whole, mult, frac, unit_raw = match.groups()
        if mult in "Rr" and unit_raw and _unit(unit_raw) != "ohm":
            return None  # "10R5F": the R says ohms and the unit says otherwise; not a value this reads (A-71)
        unit = "ohm" if mult in "Rr" else _unit(unit_raw)
        return _scaled(f"{whole}.{frac or '0'}", "" if mult in "Rr" else mult), unit
    match = _PLAIN.match(token)
    if match:
        digits, mult, unit_raw = match.groups()
        return _scaled(digits, mult), _unit(unit_raw)
    match = _EXPONENT.match(token)
    if match:
        # "8.85352E+12": what a spreadsheet leaves of a long number. It is a number, and reading it
        # as one lets the damage show as a different value instead of an unread text.
        return Decimal(match.group(1)).scaleb(int(match.group(2))), None
    match = _EXPONENT_UNSIGNED.match(token) if letter_point else None
    if match:
        # "1E3" on a part class declared numeric (round 12, point 2).
        return Decimal(match.group(1)).scaleb(int(match.group(2))), None
    return None


def _attribute(token: str) -> tuple[str, Any] | None:
    upper = token.upper()
    if upper in _DIELECTRIC:
        return "dielectric", _DIELECTRIC[upper]
    match = re.fullmatch(r"±?(\d*\.?\d+)%", token)
    if match:
        return "tolerance", Decimal(match.group(1))
    match = re.fullmatch(r"(\d+)/(\d+)[Ww]", token)
    if match and int(match.group(2)):
        return "power", Decimal(int(match.group(1))) / Decimal(int(match.group(2)))
    parsed = _number(token)
    if parsed is not None and parsed[1] in ("V", "W", "A"):
        return {"V": "voltage", "W": "power", "A": "current"}[parsed[1]], parsed[0]
    return None


def parse_value(raw: str | None, letter_point: bool = False) -> ParsedValue | None:
    """Parse a component value such as '4k7', '4.7 kΩ', '10 F', '100nF 50V X7R 10%', '0R'.

    The first value (with its unit, even when written apart) is the nominal
    value. Later tokens that state a voltage, power, current, tolerance or
    dielectric are kept as attributes. A whole-token rule applies: '1N4148'
    is a part name, not 1 nano-anything.
    """
    if raw is None or not raw.strip():
        return None
    text = re.sub(r"\s+", " ", raw.strip())
    # '/' separates fields ("100n/50V", "1234/A") but not two numbers ("1/4W", "1/2"): a fraction is
    # kept whole, so it is read as a power rating or left unread, never split into two values (A-77).
    raw_tokens = [t for t in re.split(r"[\s,;]+|(?<!\d)/|/(?!\d)", text) if t]
    # A number followed by a unit written apart is one token, wherever it appears ("10 F", "50 V") (A-43).
    tokens: list[str] = []
    i = 0
    while i < len(raw_tokens):
        token = raw_tokens[i]
        # The letter-as-decimal-point form written apart ("10 R 5", "4 k 7", "10 k5") is one value
        # on a numeric part class; joined here it reads as 10.5 ohm, not as 10 with a stray "5" (A-77).
        if letter_point and re.fullmatch(r"\d+", token) and i + 1 < len(raw_tokens):
            following = raw_tokens[i + 1]
            if (re.fullmatch(rf"[{_PREFIXES}Rr]", following) and i + 2 < len(raw_tokens)
                    and re.fullmatch(r"\d{1,3}", raw_tokens[i + 2])):
                token += following + raw_tokens[i + 2]
                i += 2
            elif re.fullmatch(rf"[{_PREFIXES}Rr]\d{{1,3}}", following):
                token += following
                i += 1
        # A number, then a prefix, then a unit, each possibly written apart ("10 m H", "10k V",
        # "10 F"), are one token. Each step is taken while it applies, so a unit left over after
        # the first join is not dropped as stray text (A-64, A-71).
        while i + 1 < len(raw_tokens):
            following = raw_tokens[i + 1]
            if re.fullmatch(r"\d*\.?\d+", token) and _UNIT_TOKEN.match(following):
                pass
            elif _PREFIXED.fullmatch(token) and _BARE_UNIT.fullmatch(following):
                pass
            elif _LETTER_POINT.fullmatch(token) and _BARE_UNIT.fullmatch(following):
                pass  # "4k7 H" is 4.7 kH, not 4.7 k with a stray letter
            else:
                break
            token += following
            i += 1
        tokens.append(token)
        i += 1
    # Digits alone may be a value written without a unit or an all-digit part number. One written
    # with a leading zero ("0603", "0430450227") is never a value: it is kept as text, so losing
    # the zero in a spreadsheet shows as a difference.
    bare = tokens[0] if tokens and _BARE.fullmatch(tokens[0]) else None
    if bare is not None and _LEADING_ZERO.match(bare):
        bare = None
        nominal = None
    else:
        nominal = _number(tokens[0], letter_point) if tokens else None
    seen: dict[str, list[Any]] = {}
    unparsed: list[str] = []
    for token in tokens[1:] if nominal else []:
        found = _attribute(token)
        if found is None:
            unparsed.append(token)
        else:
            seen.setdefault(found[0], []).append(found[1])
    attributes: dict[str, Any] = {}
    conflicting: dict[str, tuple[Any, ...]] = {}
    for kind, values in seen.items():
        distinct = [v for j, v in enumerate(values) if not any(_same(v, w) for w in values[:j])]
        if len(distinct) > 1:
            conflicting[kind] = tuple(distinct)
        else:
            attributes[kind] = distinct[0]
    return ParsedValue(
        text=text.casefold(),
        number=nominal[0] if nominal else None,
        unit=nominal[1] if nominal else None,
        attributes=attributes,
        conflicting=conflicting,
        unparsed=tuple(unparsed),
        bare=bare,
        raw=text,
    )


def _same(a: Any, b: Any) -> bool:
    return a == b if isinstance(a, str) or isinstance(b, str) else _close(a, b)


def _close(a: Decimal, b: Decimal) -> bool:
    """Exact equality of two decimal values: 4.7 k is 4700, and 2002411732 is not 2002411733."""
    return a == b


_BARE = re.compile(r"\d*\.?\d+")
_LEADING_ZERO = re.compile(r"0\d")


def _compare_one_reading(a: str | None, b: str | None, labels: tuple[str, str] = ("first", "second"),
                         letter_point: bool = False, identifier: bool = False,
                         expected_unit: str | None = None, unit_required: bool = False,
                         metadata_tokens: frozenset[str] = frozenset()) -> ValueComparison:
    """Compare nominal value and every attribute both sides state (A-35, A-43).

    ``identifier`` says the two texts name a part and are not an engineering
    value. They are then compared whole, ignoring only case and spacing: a
    part number that happens to look like a value ("2002411733R") is never
    read as one (A-53).

    ``expected_unit`` is the quantity declared for the part's class ("ohm" for
    a resistor). A side that omits its unit is read in that unit, and an
    explicit unit of another dimension is a mismatch: "10k" on a resistor is
    not "10kH" (A-64). With ``unit_required`` and no declared quantity, a
    comparison in which either side omits its unit is undecided.

    An attribute stated twice with different values on one side makes the
    comparison undecidable (match None), never a silent agreement. On an
    agreeing value, attributes stated on one side only and unrecognised text
    are listed in ``uncompared`` so the report can show them.
    """
    pa, pb = parse_value(a, letter_point), parse_value(b, letter_point)
    if pa is None or pb is None:
        return ValueComparison(None, "value missing on one side", "value")
    if identifier:
        same = pa.text == pb.text
        return ValueComparison(same, "" if same else "text differs", None if same else "text",
                               compared=("text",) if same else ())
    if unit_required and (pa.number is None or pb.number is None):
        # A numeric part class, and a text this parser does not read as a number. Case is not
        # folded here: it can be the whole difference between milli and mega (A-71).
        if pa.number is None and pb.number is None:
            if pa.raw == pb.raw:
                # The texts agree, which is evidence of consistency, but neither is a value this
                # reader can place in the declared quantity, so the numeric comparison the rule
                # exists for is not established (round 12, point 1).
                return ValueComparison(None, f"the texts agree ({pa.raw!r}) but neither is read as a value"
                                             + (f" in the declared quantity ({expected_unit})" if expected_unit else "")
                                             + ", so the nominal value is not established; the textual agreement is "
                                               "recorded as evidence only", "nominal")
            if pa.text == pb.text:
                return ValueComparison(None, "the two texts differ only in case, which can change the magnitude "
                                             "(m is milli, M is mega), and neither is read as a number", "text")
            return ValueComparison(False, "text differs", "text")
        unread = labels[0] if pa.number is None else labels[1]
        return ValueComparison(None, f"{unread} is not read as a number, so it cannot be compared with the value on "
                                     "the other side", "nominal")
    if pa.number is None or pb.number is None:
        same = pa.text == pb.text
        return ValueComparison(same, "" if same else "text differs", None if same else "text",
                               compared=("text",) if same else ())
    unit_a, unit_b = pa.unit or expected_unit, pb.unit or expected_unit
    if unit_required and (unit_a is None or unit_b is None):
        return ValueComparison(None, "a unit is omitted and no quantity is declared for this part class in value_units",
                               "unit")
    if unit_a and unit_b and unit_a != unit_b:
        if unit_required and expected_unit:
            # A single letter written apart after the value ("10k F") may be a tolerance grade as
            # well as a unit. Without a field convention the mismatch is not definite (round 12, point 3).
            for parsed, label, unit in ((pa, labels[0], unit_a), (pb, labels[1], unit_b)):
                if unit != expected_unit and _DETACHED_GRADE.search(parsed.raw):
                    return ValueComparison(None, f"{label} ends in a single letter written apart ({parsed.raw[-1]!r}) that "
                                                 f"may be a tolerance grade rather than a unit, so its unit is not "
                                                 f"established against {expected_unit}", "unit")
        return ValueComparison(False, f"units differ ({unit_a} vs {unit_b})", "unit")
    if expected_unit and unit_a and unit_a != expected_unit:
        return ValueComparison(False, f"both sides state {unit_a}, which conflicts with the quantity declared for this "
                                      f"part class in value_units ({expected_unit})", "unit")
    if unit_required:
        # The value notation of a numeric part is a grammar: the nominal value, then recognised
        # attributes (voltage, power, current, tolerance, dielectric, a tolerance grade letter).
        # Any other text is unconsumed. What it means is not known: "milliohm" and a multiplication
        # sign change the quantity as surely as "k5" does, and four digits are not a package code
        # because they are four digits. Unconsumed text leaves the comparison undecided unless the
        # engineer has declared that text as descriptive (value_metadata_tokens). Two attempts to
        # tell harmless text from text that changes the number by its characters both leaked
        # (A-77, A-82).
        for parsed, label in ((pa, labels[0]), (pb, labels[1])):
            unconsumed = [t for t in parsed.unparsed if t.casefold() not in metadata_tokens
                          and not (len(t) == 1 and t in _PLAIN_GRADES)]  # J, D, C, B: a grade, never a multiplier
            if unconsumed:
                return ValueComparison(None, f"{label} has text after its value that was not interpreted "
                                             f"({' '.join(unconsumed)!r}), which may change the nominal value; declare it in "
                                             "value_metadata_tokens if it is descriptive", "nominal")
    if pa.bare is not None and pb.bare is not None:
        # Two numbers written without a prefix or unit are compared exactly. The tolerance below
        # exists for scaled values (4k7 against 4700); applied to all-digit part numbers it would
        # call 2002411732 and 2002411733 equal.
        if Decimal(pa.bare) != Decimal(pb.bare):
            return ValueComparison(False, "numbers differ", "nominal")
    elif not _close(pa.number, pb.number):
        return ValueComparison(False, "nominal values differ", "nominal")
    for parsed, label in ((pa, labels[0]), (pb, labels[1])):
        for kind, values in sorted(parsed.conflicting.items()):
            return ValueComparison(None, f"{label} states more than one {kind} ({', '.join(map(str, values))})", kind)
    for key in sorted(set(pa.attributes) & set(pb.attributes)):
        va, vb = pa.attributes[key], pb.attributes[key]
        if not _same(va, vb):
            return ValueComparison(False, f"{key} differs ({va} vs {vb})", key)
    # Text neither side's value explains: stated on one side only it is a note below; stated on both
    # and different ("1234/A" against "1234/B") the two are not shown to be the same thing (A-53).
    if pa.unparsed and pb.unparsed and sorted(t.casefold() for t in pa.unparsed) != sorted(t.casefold() for t in pb.unparsed):
        return ValueComparison(None, f"text not interpreted differs ({' '.join(pa.unparsed)!r} in {labels[0]}, "
                                     f"{' '.join(pb.unparsed)!r} in {labels[1]})", "text")
    # A letter read as a unit on one side ("1234/A" as 1234 A) where the other side has a letter
    # that was not read ("1234/B") is the same doubt in another form.
    for with_unit, without, label in ((pa, pb, labels[1]), (pb, pa, labels[0])):
        if with_unit.unit and not without.unit and without.unparsed:
            return ValueComparison(None, f"one side states a unit ({with_unit.unit}) where {label} has text that was "
                                         f"not interpreted ({' '.join(without.unparsed)!r})", "text")
    uncompared = [f"{k} (stated in {labels[0]} only)" for k in sorted(set(pa.attributes) - set(pb.attributes))]
    uncompared += [f"{k} (stated in {labels[1]} only)" for k in sorted(set(pb.attributes) - set(pa.attributes))]
    aspects = sorted(set(pa.attributes) ^ set(pb.attributes))
    for parsed, label in ((pa, labels[0]), (pb, labels[1])):
        if parsed.unparsed:
            uncompared.append(f"text {' '.join(parsed.unparsed)!r} in {label} not interpreted")
            aspects.append("text")
    compared = ["nominal"] + (["unit"] if pa.unit and pb.unit else []) + sorted(set(pa.attributes) & set(pb.attributes))
    reason = "nominal value agrees" + (f"; not compared: {'; '.join(uncompared)}" if uncompared else "")
    return ValueComparison(True, reason, None, tuple(uncompared), tuple(dict.fromkeys(aspects)), tuple(compared))


def _without_detached_grade(raw: str | None) -> tuple[str, str] | None:
    """(the text without it, the letter) when a grade letter that is also a multiplier or unit is written apart."""
    if not raw:
        return None
    tokens = re.sub(r"\s+", " ", raw.strip()).split(" ")
    for index in range(1, len(tokens)):
        if len(tokens[index]) == 1 and tokens[index] in _AMBIGUOUS_GRADES:
            return " ".join(tokens[:index] + tokens[index + 1:]), tokens[index]
    return None


def read_quantity(raw: str | None, unit: str, letter_point: bool = False,
                  metadata_tokens: frozenset[str] = frozenset()) -> Decimal | None:
    """One established quantity from a value text, in ``unit``, or None when the text does not establish one.

    The one-sided counterpart of ``compare_values``, for a rule that needs
    the number itself (a pull-up's resistance), under the same rules of
    reading: nothing is established when a single capital letter that may be
    a tolerance grade or a multiplier is written apart after the value
    ("10 K", "4.7 M"), when the text states a unit of another quantity, or
    when text is left after the value that is neither a recognised attribute,
    a plain grade letter (J, D, C, B) nor declared as descriptive. The class
    of the part does not settle the first case; only a declared field
    convention would (review round 14, A-91).
    """
    if not raw or _without_detached_grade(raw) is not None:
        return None
    value = parse_value(raw, letter_point=letter_point)
    if value is None or value.number is None or value.unit not in (None, unit) or value.conflicting:
        return None
    if any(t.casefold() not in metadata_tokens and not (len(t) == 1 and t in _PLAIN_GRADES) for t in value.unparsed):
        return None
    return value.number


def compare_values(a: str | None, b: str | None, labels: tuple[str, str] = ("first", "second"),
                   letter_point: bool = False, identifier: bool = False,
                   expected_unit: str | None = None, unit_required: bool = False,
                   metadata_tokens: frozenset[str] = frozenset()) -> ValueComparison:
    """Compare two values; see ``_compare_one_reading`` for the comparison itself.

    ``metadata_tokens`` are texts the engineer has declared as descriptive in
    a value field (a package code, a qualification mark), casefolded. On a
    numeric part class any other text after the value leaves the comparison
    undecided.

    On a numeric part class, a single capital letter written apart after the
    value ("10 K", "10k F", "4.7 M") may be a multiplier or unit, or an EIA
    tolerance grade (F, G, K, M). Nothing in the field says which, and nothing
    says the two sides follow the same convention. Each side is read both
    ways, independently, and the result stands only when every pairing gives
    it. So "10 K" against "10 K" is undecided: the texts agree, but whether
    the value is 10 or 10 000 is not established (round 12 point 3, round 13
    point 4). The letters J, D, C and B cannot change the number and are read
    as a tolerance grade.
    """
    args = dict(labels=labels, letter_point=letter_point, identifier=identifier, expected_unit=expected_unit,
                unit_required=unit_required, metadata_tokens=metadata_tokens)
    result = _compare_one_reading(a, b, **args)
    if identifier or not unit_required or result.match is None:
        return result
    plain_a, plain_b = _without_detached_grade(a), _without_detached_grade(b)
    if plain_a is None and plain_b is None:
        return result
    readings_a = [a] + ([plain_a[0]] if plain_a else [])
    readings_b = [b] + ([plain_b[0]] if plain_b else [])
    outcomes = {_compare_one_reading(x, y, **args).match for x in readings_a for y in readings_b}
    if outcomes == {result.match}:
        return result
    letter = (plain_a or plain_b)[1]  # type: ignore[index]
    return ValueComparison(None, f"a single letter written apart after the value ({letter!r}) may be a tolerance grade or "
                                 "part of the value; the readings give different results, so the value is not "
                                 "established", "unit")


def values_match(a: str | None, b: str | None, letter_point: bool = False, identifier: bool = False,
                 expected_unit: str | None = None, unit_required: bool = False,
                 metadata_tokens: frozenset[str] = frozenset()) -> bool | None:
    """Compare two values. None when either side is missing or the comparison cannot be decided."""
    return compare_values(a, b, letter_point=letter_point, identifier=identifier, expected_unit=expected_unit,
                          unit_required=unit_required, metadata_tokens=metadata_tokens).match


def mark_unlisted_parts(boms: tuple[Bom, ...], expected: Mapping[str, bool | None]) -> tuple[Bom, ...]:
    """Give every BOM that states fitting a fitting state for every part expected on a BOM.

    A netlist part a BOM does not list, and whose absence nothing explains, has
    unknown fitting in that variant. It is never read as fitted: R-BOM-001
    reporting the missing row does not make a variant check that relied on the
    part correct (A-54). Applies to BOMs with a DNP or Fitted column and to
    those resolved under ``fitting_from_boms`` alike.
    """
    marked: list[Bom] = []
    for bom in boms:
        if not bom.dnp_known:
            marked.append(bom)
            continue
        listed = bom.lines_by_refdes()
        unknown = frozenset(r for r in expected if r not in listed and r not in bom.absent_not_fitted)
        marked.append(bom if unknown == bom.absent_unknown else replace(bom, absent_unknown=unknown))
    return tuple(marked)


def footprints_match(a: str | None, b: str | None) -> bool | None:
    """Compare footprints, ignoring case, spacing and a 'Library:' prefix on one side."""
    if not a or not b:
        return None
    na, nb = _norm_fp(a), _norm_fp(b)
    if na == nb:
        return True
    return na.split(":")[-1] == nb.split(":")[-1] and (":" in na) != (":" in nb)


def _norm_fp(text: str) -> str:
    return re.sub(r"\s+", "", text.strip().casefold())
