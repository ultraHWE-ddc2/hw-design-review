"""Reviewed pin records: what each pin of a library part is, per its datasheet.

A netlist says which pin is on which net. It does not say what the pin is. The
ECAD library gives each pin an electrical type, but that type is often wrong
or too coarse (a timing pin typed as an input, every microcontroller pin
typed passive), and it carries no voltage limit. On two real boards the
design errors that mattered were pin-function and pin-limit errors, which no
rule could see.

A pin record is an engineer's reviewed statement, from the datasheet, of each
pin's role, whether it must be connected, and the voltages it tolerates. It is
evidence, in the same sense as a declaration in the review configuration: the
tool does not derive it, and a record nobody has signed is a draft.

One JSON file per library part, schema ``hwreview.pinrecord/1``::

    {
      "schema": "hwreview.pinrecord/1",
      "identity": {"library_name": "...", "library_reference": "...", "footprint": "...",
                   "pin_numbers_digest": "<sha256, see pin_numbers_digest>"},
      "applies_to": [{"manufacturer": "...", "mpn": "...", "package": "..."}],
      "pins": [
        {"number": "5", "name": "VS", "role": "supply_input", "connection": "must_connect",
         "limits": [{"kind": "absolute_maximum", "min_v": -65, "max_v": 65, "reference": "2",
                     "applies_when": "always", "duration": "continuous"}],
         "evidence": {"document": "...", "revision": "...", "sha256": "...", "page": "5",
                      "section": "7.1", "basis": "quoted"}}
      ],
      "sign_off": {"reviewed_by": "...", "reviewed_on": "2026-12-07", "revision": 1,
                   "content_sha256": "<sha256 of the record without this block>"}
    }

**Every key is checked, at every level.** A key the schema does not name is
refused, wherever it is: a limit written ``max_volts`` would otherwise be a
limit with no upper end, and the rule that reads it would pass (A-88). A limit
states both ``min_v`` and ``max_v``, each a number or ``null``.

**Matching is deliberately narrow.** A record applies to a design part only
when the library name, library reference, footprint and the complete list of
pin numbers all match, and every statement of the part's identity that the
inputs make is one the record names: each manufacturer part number a BOM, a
library parameter or the design file gives, with its manufacturer where one is
stated. Evidence is collected from all of those, never from the first that
answers, so a library parameter that names another part is not overridden by
a BOM (A-87). One statement the record does not cover means no match. The
value field is used only when nothing else states a part number, and only on
a part class not declared numeric. Anything else is "no record": the part is
then exactly as it was before pin records existed, and is counted as not
covered.

A match can be made and still not be established: when no input states the
manufacturer of the part number, or the part number comes from the value
field alone. Such a match is **provisional**, and counts as a draft does.

One record is for one package. The record binds a footprint to that package,
and the engineer's sign-off is what stands behind the binding. The digest of
the pin numbers detects a different set of pins; it does not show that the
symbol is unchanged.

**A record is approved evidence only when all of this holds:** it carries a
well-formed sign-off whose digest is the digest of its content; every pin's
evidence names a document, its revision and its SHA-256, and a page or a
section; and no pin rests on inference (``basis: inferred``, a role read from
a symbol or pin name with no datasheet read). Otherwise it is a **draft**,
and says why. A draft, and a provisional match, can raise a finding. They
cannot make a subject pass, so they cannot close one (A-86).

The sign-off is an attestation, not authentication: the digest shows what was
signed, not who signed it. It is the engineer's to give. A tool, or an
assistant, that can compute the digest must never write the block.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping

from .config import natural_key, refdes_prefix
from .jsonio import loads as strict_loads

SCHEMA = "hwreview.pinrecord/1"

#: What a pin is. ``analog`` is a pin with a documented analog behaviour that is neither a
#: logic input nor an output: a timing, compensation, sense or reference pin.
ROLES = frozenset({
    "supply_input", "supply_output", "ground", "signal_input", "signal_output", "open_drain_output",
    "bidirectional", "analog", "passive", "no_internal_connection",
})
#: Whether the datasheet lets the pin be left off every net.
CONNECTIONS = frozenset({"must_connect", "may_be_unused", "must_not_connect", "state_dependent"})
LIMIT_KINDS = frozenset({"absolute_maximum", "recommended"})
DURATIONS = frozenset({"continuous", "transient"})
#: Where a pin's entry comes from. ``quoted``: stated by the document at the place cited.
#: ``derived``: reasoned from what the document states, with the reasoning given. ``inferred``:
#: read from a symbol or pin name with no datasheet read; such an entry is never approved
#: evidence, and a record that holds one is a draft.
BASES = frozenset({"quoted", "derived", "inferred"})
#: Terminal names of discrete parts, for the checks that need to know which end is which.
TERMINALS = frozenset({"gate", "drain", "source", "anode", "cathode", "collector", "base", "emitter", "io"})

#: Library parameters that carry a part's identity in the design file (from the EDIF export).
LIBRARY_NAME = "Library Name"
LIBRARY_REFERENCE = "Library Reference"
#: Library parameters that state a manufacturer part number, by the shape of their name, with an
#: optional number: "Manufacturer Part Number", "Manufacturer Part Number 2", "MPN_1", "Part
#: Number". A library that lists alternates numbers them, and every one of them is a statement
#: of what may be fitted; a fixed list of names would read the first and miss the rest (own
#: probe of the A-87 fix).
_MPN_PARAMETER = re.compile(r"^(?:manufacturer[ _]part[ _](?:number|no)|mfr[ _]part[ _]number|mpn|part[ _]number)"
                            r"(?:[ _]?(?P<n>\d+))?$", re.IGNORECASE)
#: The parameter that states the manufacturer, with the same number.
_MAKER_PARAMETER = re.compile(r"^(?:manufacturer|mfr)(?:[ _]name)?(?:[ _]?(?P<n>\d+))?$", re.IGNORECASE)


def identity_parameters(parameters: Mapping[str, str]) -> tuple[list[tuple[str, str, str | None]], list[str]]:
    """Every part-number parameter of a part, and every conflict among its manufacturer parameters.

    Returns ``(found, conflicts)``. ``found`` holds (parameter name, part
    number, manufacturer or None). A manufacturer belongs to the part number
    with the same number; an unnumbered parameter and number 1 are one slot.

    Every manufacturer parameter of a slot is a statement. Two that differ
    (``Manufacturer = A`` beside ``Mfr = B``) leave the manufacturer of that
    slot unresolved, whichever the export lists first: ``conflicts`` names
    them, and no record is matched (review round 15, A-98).
    """
    makers: dict[str, dict[str, tuple[str, str]]] = {}  # slot -> manufacturer key -> (parameter name, text)
    for name in sorted(parameters):
        value = parameters[name]
        match = _MAKER_PARAMETER.match(name.strip())
        if match and value and value.strip():
            makers.setdefault(match.group("n") or "1", {}).setdefault(_key(value), (name, value.strip()))
    conflicts = [f"{' and '.join(f'{name!r} = {text!r}' for name, text in sorted(stated.values()))}"
                 for _slot, stated in sorted(makers.items()) if len(stated) > 1]
    found: list[tuple[str, str, str | None]] = []
    for name in sorted(parameters):
        match = _MPN_PARAMETER.match(name.strip())
        if match and parameters[name] and parameters[name].strip():
            stated = makers.get(match.group("n") or "1", {})
            maker = next(iter(stated.values()))[1] if len(stated) == 1 else None
            found.append((name, parameters[name].strip(), maker))
    return found, conflicts


def is_identity_parameter(name: str) -> bool:
    return name in (LIBRARY_NAME, LIBRARY_REFERENCE) or bool(_MPN_PARAMETER.match(name.strip()) or _MAKER_PARAMETER.match(name.strip()))

#: The keys each object of a record may hold. Anything else is refused (A-88).
_KEYS = {
    "record": frozenset({"schema", "identity", "applies_to", "pins", "sign_off", "_comment"}),
    "identity": frozenset({"library_name", "library_reference", "footprint", "pin_numbers_digest"}),
    "applies_to": frozenset({"manufacturer", "mpn", "package"}),
    "pin": frozenset({"number", "name", "role", "connection", "condition", "needs_external_source", "terminal", "limits",
                      "evidence", "_comment"}),
    "limit": frozenset({"kind", "min_v", "max_v", "reference", "applies_when", "duration"}),
    "evidence": frozenset({"document", "revision", "sha256", "page", "section", "basis", "reasoning"}),
    "sign_off": frozenset({"reviewed_by", "reviewed_on", "revision", "content_sha256"}),
}
#: Roles a pin that must not be connected cannot have: the two statements contradict.
_NEVER_UNCONNECTED = frozenset({"supply_input", "supply_output", "ground"})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class PinRecordError(ValueError):
    """A pin record file that cannot be used; every problem found is listed."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("pin records cannot be used:\n  - " + "\n  - ".join(problems))


@dataclass(frozen=True)
class PinLimit:
    kind: str  # absolute_maximum or recommended
    min_v: float | None
    max_v: float | None
    reference: str  # the pin of the same part the voltage is measured against
    applies_when: str  # "always", or a state in words
    duration: str  # continuous or transient

    def describe(self) -> str:
        low = "no lower limit" if self.min_v is None else f"{self.min_v:g} V"
        high = "no upper limit" if self.max_v is None else f"{self.max_v:g} V"
        return f"{self.kind.replace('_', ' ')} {low} to {high}"


@dataclass(frozen=True)
class RecordPin:
    number: str
    name: str | None
    role: str
    connection: str
    condition: str | None  # for a state_dependent connection: the condition in words
    needs_external_source: bool | None  # False for a pin the part drives itself, such as a timing pin
    terminal: str | None
    limits: tuple[PinLimit, ...]
    evidence: Mapping[str, Any]

    @property
    def basis(self) -> str:
        return str(self.evidence.get("basis", ""))

    def authority(self) -> str:
        """Who says what this entry says, for a finding's message: a finding must not credit a
        datasheet with a statement nobody read in one (round 14)."""
        return {"quoted": "the datasheet", "derived": "the record, derived from the datasheet,"}.get(
            self.basis, "the record, inferred from the pin name with no datasheet read,")

    def cite(self) -> str:
        """Where the datasheet says it, for a finding's evidence."""
        e = self.evidence
        if e.get("basis") == "inferred":
            return "inferred from the symbol or pin name, no datasheet read" + (f" ({e['reasoning']})" if e.get("reasoning") else "")
        where = ", ".join(str(part) for part in (
            e.get("document"), f"rev {e['revision']}" if e.get("revision") else None,
            f"page {e['page']}" if e.get("page") else None, e.get("section")) if part)
        return where + (" (derived)" if e.get("basis") == "derived" else "")


@dataclass(frozen=True)
class PinRecord:
    source: str  # file name, for citations
    library_name: str
    library_reference: str
    footprint: str
    pin_numbers_digest: str
    applies_to: tuple[tuple[str, str, str], ...]  # (manufacturer, mpn, package)
    pins: Mapping[str, RecordPin]
    content_sha256: str  # of the record without its sign-off block
    reviewed_by: str | None
    reviewed_on: str | None
    revision: int | None
    #: Approved evidence: a well-formed sign-off over this exact content, and complete evidence
    #: for every pin. See the module docstring.
    signed: bool
    #: Why the record is a draft; empty when it is signed.
    draft_reasons: tuple[str, ...] = ()

    @property
    def package(self) -> str:
        """The one package the record is for (every ``applies_to`` entry names the same one)."""
        return self.applies_to[0][2] if self.applies_to else ""

    @property
    def status(self) -> str:
        if self.signed:
            return f"reviewed by {self.reviewed_by}, {self.reviewed_on}, revision {self.revision}"
        return "DRAFT, " + "; ".join(self.draft_reasons or ("not signed",))

    def cite(self) -> str:
        return f"{self.source} (sha256 {self.content_sha256[:12]}; {self.status})"

    def covers(self, manufacturer: str | None, mpn: str) -> bool:
        """Whether the record names this part number, by this manufacturer when one is stated."""
        return any(_key(named) == _key(mpn) and (manufacturer is None or _key(maker) == _key(manufacturer))
                   for maker, named, _package in self.applies_to)


@dataclass(frozen=True)
class IdentityEvidence:
    """One statement, by one input, of what a design part is."""

    source: str  # "BOM <variant>", "library parameter '<name>'", "the design file", "the value field"
    manufacturer: str | None
    mpn: str

    def describe(self) -> str:
        return f"{self.source} gives {self.manufacturer + ' ' if self.manufacturer else ''}{self.mpn}"


@dataclass(frozen=True)
class PartRecord:
    """The outcome of matching one design part against the records."""

    record: PinRecord | None
    reason: str  # why there is no record; "" when there is one
    #: Why the match is not established although nothing contradicts it; "" when it is.
    provisional: str = ""
    #: The identity statements the match rests on, for citation.
    identity: tuple[str, ...] = ()

    @property
    def approved(self) -> bool:
        """The record is signed and the part is established to be the one it was written for."""
        return self.record is not None and self.record.signed and not self.provisional

    @property
    def status(self) -> str:
        """Evidence status in a few words, for a finding: what stands behind the record's use here."""
        if self.record is None:
            return ""
        if not self.record.signed:
            return "DRAFT pin record"
        return "approved pin record, provisional match" if self.provisional else "approved pin record"

    def exploratory(self) -> str:
        """Why results from this match are exploratory; "" when the match is approved evidence."""
        if self.record is None or self.approved:
            return ""
        if not self.record.signed:
            return f"{self.record.source} is a {self.record.status}"
        return f"{self.record.source} is matched provisionally: {self.provisional}"


@dataclass(frozen=True)
class PinRecordSet:
    records: tuple[PinRecord, ...] = ()
    directory: str = ""

    @property
    def digest(self) -> str:
        """One digest for the whole set, for the run manifest."""
        return hashlib.sha256("\n".join(sorted(r.content_sha256 for r in self.records)).encode()).hexdigest()

    def match(self, design: Any, boms: Iterable[Any], pin_inventory: Mapping[str, tuple[str, ...]] | None,
              numeric_prefixes: frozenset[str] | None = None) -> dict[str, PartRecord]:
        """Match every design part against the records. See the module docstring for the rule.

        ``pin_inventory`` is the complete pin list of each part, from the
        independent connectivity report. Without it a part's pin list is not
        known to be complete and no record is matched.

        What the part is, is established from every input that states it: each
        BOM that lists it, its library parameters, and the design file's own
        part-number field. The record must name every one of those statements
        (see the module docstring). Only when none of them states a part
        number is the value field used, and only for a part class that is not
        declared numeric (``numeric_prefixes``, the review's
        ``passive_value_prefixes``): on every other class the value field
        names the part. Real BOMs leave the part number of some parts blank,
        and that must not put the part out of reach of its record when the
        netlist itself names it; such a match is provisional.
        """
        by_library: dict[tuple[str, str], list[PinRecord]] = {}
        for record in self.records:
            by_library.setdefault((_key(record.library_name), _key(record.library_reference)), []).append(record)
        from_boms: dict[str, list[IdentityEvidence]] = {}
        for bom in boms:
            for line in bom.lines:
                if line.mpn and line.mpn.strip():
                    maker = line.manufacturer.strip() if line.manufacturer and line.manufacturer.strip() else None
                    for ref in line.refdes:
                        from_boms.setdefault(ref, []).append(IdentityEvidence(f"BOM {bom.variant}", maker, line.mpn.strip()))
        result: dict[str, PartRecord] = {}
        for ref, comp in design.components.items():
            result[ref] = self._match_one(ref, comp, by_library, from_boms.get(ref, []), pin_inventory, numeric_prefixes)
        return result

    @staticmethod
    def _identity(ref: str, comp: Any, from_boms: list[IdentityEvidence],
                  numeric_prefixes: frozenset[str] | None) -> tuple[list[IdentityEvidence], bool]:
        """Every statement of the part's identity, and whether it comes from the value field alone."""
        evidence = list(from_boms)
        for name, mpn, maker in identity_parameters(comp.parameters)[0]:
            evidence.append(IdentityEvidence(f"library parameter {name!r}", maker, mpn))
        if comp.mpn and comp.mpn.strip():
            maker = comp.manufacturer.strip() if comp.manufacturer and comp.manufacturer.strip() else None
            evidence.append(IdentityEvidence("the design file", maker, comp.mpn.strip()))
        unique = list({(e.source, _key(e.manufacturer or ""), _key(e.mpn)): e for e in evidence}.values())
        if unique:
            return unique, False
        if numeric_prefixes is not None and refdes_prefix(ref) not in numeric_prefixes and comp.value and comp.value.strip():
            return [IdentityEvidence("the value field", None, comp.value.strip())], True
        return [], False

    @classmethod
    def _match_one(cls, ref: str, comp: Any, by_library: Mapping[tuple[str, str], list[PinRecord]],
                   from_boms: list[IdentityEvidence], pin_inventory: Mapping[str, tuple[str, ...]] | None,
                   numeric_prefixes: frozenset[str] | None) -> PartRecord:
        disputed = [n for n in comp.parameter_conflicts if is_identity_parameter(n)]
        if disputed:
            return PartRecord(None, f"the exports dispute {' and '.join(repr(n) for n in disputed)}")
        conflicts = identity_parameters(comp.parameters)[1]
        if conflicts:
            return PartRecord(None, "the library parameters state more than one manufacturer for one part number: "
                                    + "; ".join(conflicts))
        library = comp.parameters.get(LIBRARY_NAME)
        reference = comp.parameters.get(LIBRARY_REFERENCE)
        if not library or not reference:
            return PartRecord(None, "the design file does not give the part's library name and library reference")
        candidates = by_library.get((_key(library), _key(reference)), [])
        if not candidates:
            return PartRecord(None, "no record for this library part")
        if pin_inventory is None or ref not in pin_inventory:
            return PartRecord(None, "the part's complete pin list is not established (it comes from the EDIF export)")
        digest = pin_numbers_digest(pin_inventory[ref])
        evidence, value_only = cls._identity(ref, comp, from_boms, numeric_prefixes)
        reasons: list[str] = []
        matched: list[PinRecord] = []
        for record in candidates:
            if _key(record.footprint) != _key(comp.footprint or ""):
                reasons.append(f"footprint is {comp.footprint!r}, the record is for {record.footprint!r}")
            elif record.pin_numbers_digest != digest:
                reasons.append("the part's pin numbers are not the ones the record was written for")
            elif not evidence:
                reasons.append("the part's manufacturer part number is not established by a BOM or the library")
            else:
                # Every statement must be one the record names. A statement it does not name is a
                # contradiction, whatever the other inputs say (A-87).
                uncovered = [e for e in evidence if not record.covers(e.manufacturer, e.mpn)]
                if uncovered:
                    reasons.append("; ".join(f"{e.describe()}, which the record does not apply to" for e in uncovered))
                else:
                    matched.append(record)
        if len(matched) > 1:
            return PartRecord(None, f"{len(matched)} records match this part; which applies is not established")
        if not matched:
            return PartRecord(None, "; ".join(dict.fromkeys(reasons)))
        stated = tuple(e.describe() for e in evidence)
        if value_only:
            return PartRecord(matched[0], "", "the part number is taken from the value field alone; no BOM or library "
                                              "parameter states it or its manufacturer", stated)
        makers: dict[str, bool] = {}
        for e in evidence:
            makers[_key(e.mpn)] = makers.get(_key(e.mpn), False) or e.manufacturer is not None
        unnamed = sorted(mpn for mpn, known in makers.items() if not known)
        if unnamed:
            return PartRecord(matched[0], "", f"no BOM or library parameter states the manufacturer of {', '.join(unnamed)}; "
                                              "the match rests on the part number alone", stated)
        return PartRecord(matched[0], "", "", stated)


def _key(text: str) -> str:
    return " ".join(text.split()).casefold()


def pin_numbers_digest(numbers: Iterable[str]) -> str:
    """SHA-256 of a part's pin numbers, one per line, in natural order.

    It detects a record applied to a symbol with a different set of pins. It
    does not detect a changed function or limit; the evidence and the sign-off
    are what stand behind those.
    """
    ordered = sorted({str(n).strip() for n in numbers}, key=natural_key)
    return hashlib.sha256("\n".join(ordered).encode("utf-8")).hexdigest()


def content_digest(document: Mapping[str, Any]) -> str:
    """SHA-256 of a record's content: canonical JSON of the document without its sign-off block."""
    body = {k: v for k, v in document.items() if k != "sign_off"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _number(value: Any) -> float | None:
    """A finite number, or None. A boolean is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _is_page(value: Any) -> bool:
    """A page locator of an acceptable type: absent, text, or a whole number from 1."""
    return value is None or isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool) and value >= 1)


def _located(value: Any) -> bool:
    """A location a reader can use: a page number, or text that is not blank."""
    return (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, str) and bool(value.strip()))


def parse_record(document: Any, source: str) -> PinRecord:
    """Build one record, or raise with every problem in the document."""
    problems: list[str] = []

    def bad(message: str) -> None:
        problems.append(f"{source}: {message}")

    def text(mapping: Any, key: str, where: str) -> str:
        value = mapping.get(key) if isinstance(mapping, dict) else None
        if not isinstance(value, str) or not value.strip():
            bad(f"{where}.{key} must be a non-empty string")
            return ""
        return value.strip()

    def keys(mapping: Any, kind: str, where: str) -> None:
        """Refuse a key the schema does not name. A misspelt key is not ignored: it is the
        statement it was meant to be, missing (A-88)."""
        if isinstance(mapping, dict):
            unknown = sorted(str(k) for k in set(mapping) - _KEYS[kind])
            if unknown:
                bad(f"{where + ': ' if where else ''}unknown keys {unknown}")

    if not isinstance(document, dict):
        raise PinRecordError([f"{source}: the record must be a JSON object"])
    if document.get("schema") != SCHEMA:
        bad(f"schema must be {SCHEMA!r}")
    keys(document, "record", "")

    identity = document.get("identity")
    keys(identity, "identity", "identity")
    library_name = text(identity, "library_name", "identity")
    library_reference = text(identity, "library_reference", "identity")
    footprint = text(identity, "footprint", "identity")
    digest = text(identity, "pin_numbers_digest", "identity")

    applies: list[tuple[str, str, str]] = []
    raw_applies = document.get("applies_to")
    if not isinstance(raw_applies, list) or not raw_applies:
        bad("applies_to must list at least one manufacturer part number")
    else:
        for index, entry in enumerate(raw_applies):
            where = f"applies_to[{index}]"
            keys(entry, "applies_to", where)
            applies.append((text(entry, "manufacturer", where), text(entry, "mpn", where), text(entry, "package", where)))
        packages = sorted({_key(package) for _maker, _mpn, package in applies if package})
        if len(packages) > 1:
            bad(f"applies_to names more than one package ({', '.join(packages)}): one record is for one package and "
                "one footprint")

    pins: dict[str, RecordPin] = {}
    incomplete: dict[str, list[str]] = {}  # what a pin's evidence lacks -> pin numbers
    raw_pins = document.get("pins")
    if not isinstance(raw_pins, list) or not raw_pins:
        bad("pins must list every pin of the part")
        raw_pins = []
    for index, raw in enumerate(raw_pins):
        where = f"pins[{index}]"
        if not isinstance(raw, dict):
            bad(f"{where} must be an object")
            continue
        keys(raw, "pin", where)
        number = text(raw, "number", where)
        if number in pins:
            bad(f"{where}: pin {number} is listed twice")
        role = raw.get("role")
        if role not in ROLES:
            bad(f"{where}.role must be one of {sorted(ROLES)}")
        connection = raw.get("connection")
        if connection not in CONNECTIONS:
            bad(f"{where}.connection must be one of {sorted(CONNECTIONS)}")
        condition = raw.get("condition")
        if connection == "state_dependent" and not (isinstance(condition, str) and condition.strip()):
            bad(f"{where}: a state_dependent connection needs its condition in words")
        if connection == "must_not_connect" and role in _NEVER_UNCONNECTED:
            bad(f"{where}: a {role} pin cannot be must_not_connect; the two statements contradict each other")
        source_flag = raw.get("needs_external_source")
        if source_flag is not None and not isinstance(source_flag, bool):
            bad(f"{where}.needs_external_source must be true or false")
        terminal = raw.get("terminal")
        if terminal is not None and terminal not in TERMINALS:
            bad(f"{where}.terminal must be one of {sorted(TERMINALS)}")
        evidence = raw.get("evidence")
        keys(evidence, "evidence", f"{where}.evidence")

        def stated(key: str) -> bool:
            return isinstance(evidence.get(key), str) and bool(evidence[key].strip())

        if not isinstance(evidence, dict):
            bad(f"{where}.evidence must be an object")
            evidence = {}
        elif evidence.get("basis") not in BASES:
            bad(f"{where}.evidence.basis must be one of {sorted(BASES)}")
        elif evidence["basis"] != "inferred" and not (stated("document") and stated("revision")):
            # A quoted or derived entry rests on a document. An entry read from a symbol name
            # says so with basis "inferred", and is never approved evidence.
            bad(f"{where}.evidence must name the document and its revision")
        elif evidence["basis"] != "quoted" and not stated("reasoning"):
            bad(f"{where}.evidence: {'an' if evidence['basis'] == 'inferred' else 'a'} {evidence['basis']} entry must give "
                "its reasoning")
        elif evidence.get("sha256") is not None and not (isinstance(evidence["sha256"], str) and _SHA256.match(evidence["sha256"])):
            bad(f"{where}.evidence.sha256 must be the document's SHA-256 as 64 lower-case hex digits")
        elif evidence["basis"] == "inferred":
            incomplete.setdefault("rest on inference from a symbol or pin name, not on a datasheet", []).append(number)
        elif not _is_page(evidence.get("page")) or not isinstance(evidence.get("section", ""), (str, type(None))):
            # A location of the wrong type is a malformed record, not an incomplete one (A-99).
            bad(f"{where}.evidence: page must be a page number or text such as '4' or '3 to 5', and section must be text")
        elif evidence.get("sha256") is None:
            incomplete.setdefault("give no SHA-256 of the document", []).append(number)
        elif len(set(evidence["sha256"])) == 1:
            # Sixty-four zeros have the form of a digest and are the digest of no document (own
            # probe of the A-99 fix: a field that is present and says nothing).
            incomplete.setdefault("give a placeholder, not the SHA-256 of a document", []).append(number)
        elif not (_located(evidence.get("page")) or _located(evidence.get("section"))):
            # Present and blank is no location: a reader cannot open the document at it.
            incomplete.setdefault("give no page or section", []).append(number)
        limits: list[PinLimit] = []
        raw_limits = raw.get("limits", [])
        if not isinstance(raw_limits, list):
            bad(f"{where}.limits must be a list")
            raw_limits = []
        for l_index, raw_limit in enumerate(raw_limits):
            l_where = f"{where}.limits[{l_index}]"
            if not isinstance(raw_limit, dict):
                bad(f"{l_where} must be an object")
                continue
            keys(raw_limit, "limit", l_where)
            if "min_v" not in raw_limit or "max_v" not in raw_limit:
                bad(f"{l_where}: a limit states both min_v and max_v, each a number or null")
            low, high = raw_limit.get("min_v"), raw_limit.get("max_v")
            if raw_limit.get("kind") not in LIMIT_KINDS:
                bad(f"{l_where}.kind must be one of {sorted(LIMIT_KINDS)}")
            if raw_limit.get("duration") not in DURATIONS:
                bad(f"{l_where}.duration must be one of {sorted(DURATIONS)}")
            if (low is not None and _number(low) is None) or (high is not None and _number(high) is None):
                bad(f"{l_where}: min_v and max_v must be finite numbers or null")
            elif low is None and high is None:
                bad(f"{l_where}: a limit needs a min_v or a max_v")
            elif low is not None and high is not None and low > high:
                bad(f"{l_where}: min_v is above max_v")
            limits.append(PinLimit(str(raw_limit.get("kind")), _number(low), _number(high), text(raw_limit, "reference", l_where),
                                   text(raw_limit, "applies_when", l_where), str(raw_limit.get("duration"))))
        pins[number] = RecordPin(number, raw.get("name") if isinstance(raw.get("name"), str) else None, str(role), str(connection),
                                 condition.strip() if isinstance(condition, str) else None, source_flag,
                                 terminal, tuple(limits), evidence)
    for pin in pins.values():
        for limit in pin.limits:
            if limit.reference and limit.reference not in pins:
                bad(f"pin {pin.number}: a limit refers to pin {limit.reference}, which the record does not list")
    if pins and digest and pin_numbers_digest(pins) != digest:
        bad("identity.pin_numbers_digest is not the digest of the pins the record lists; a record must list every pin")

    content = content_digest(document)
    sign_off = document.get("sign_off")
    reviewed_by = reviewed_on = None
    revision = None
    draft: list[str] = []
    if sign_off is None:
        draft.append("not signed")
    elif not isinstance(sign_off, dict):
        bad("sign_off must be an object")
    else:
        # A sign-off block that is present is complete and well formed, or the record is refused:
        # half an approval is not an approval, and is not quietly read as a draft either (A-95).
        keys(sign_off, "sign_off", "sign_off")
        reviewed_by = text(sign_off, "reviewed_by", "sign_off") or None
        reviewed_on = text(sign_off, "reviewed_on", "sign_off") or None
        if reviewed_on is not None:
            try:
                if not _ISO_DATE.match(reviewed_on):
                    raise ValueError(reviewed_on)
                date.fromisoformat(reviewed_on)
            except ValueError:
                bad("sign_off.reviewed_on must be a calendar date written YYYY-MM-DD")
        revision = sign_off.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            bad("sign_off.revision must be a whole number, 1 or more")
            revision = None
        signed_digest = sign_off.get("content_sha256")
        if not (isinstance(signed_digest, str) and _SHA256.match(signed_digest)):
            bad("sign_off.content_sha256 must be the record's content digest as 64 lower-case hex digits")
        elif signed_digest != content:
            # A sign-off covers exactly the content it was given for. Content changed afterwards
            # is not signed: the record falls back to a draft instead of being refused, so the
            # run still shows what it would say.
            draft.append("changed after it was signed")
    # Evidence that is not complete is not approved evidence, signed or not.
    draft += [f"{len(numbers)} pin(s) {what} ({', '.join(sorted(numbers, key=natural_key)[:6])}"
              + (" ..." if len(numbers) > 6 else "") + ")" for what, numbers in sorted(incomplete.items())]
    if problems:
        raise PinRecordError(problems)
    return PinRecord(source, library_name, library_reference, footprint, digest, tuple(applies), pins, content,
                     reviewed_by, reviewed_on, revision, not draft, tuple(draft))


def load_pin_records(directory: str | Path) -> PinRecordSet:
    """Load every ``*.json`` record in a directory. One bad record refuses the whole set."""
    root = Path(directory)
    if not root.is_dir():
        raise PinRecordError([f"{directory}: not a directory"])
    problems: list[str] = []
    records: list[PinRecord] = []
    for path in sorted(root.glob("*.json")):
        try:
            records.append(parse_record(strict_loads(path.read_text(encoding="utf-8")), path.name))
        except PinRecordError as exc:
            problems += exc.problems
        except (ValueError, OSError) as exc:
            problems.append(f"{path.name}: {exc}")
    if problems:
        raise PinRecordError(problems)
    return PinRecordSet(tuple(records), str(root))


def files_of(directory: str | Path) -> list[Path]:
    """The record files of a directory, for the run manifest."""
    return sorted(Path(directory).glob("*.json"))


@dataclass
class Coverage:
    """How many parts have a record, for a rule's reason line."""

    with_record: int = 0
    drafts: int = 0  # matched to a record that is not signed
    provisional: int = 0  # matched to a signed record, on an identity that is not established
    without: dict[str, int] = field(default_factory=dict)  # reason -> parts
    #: Why results are exploratory, one entry per record or match concerned.
    exploratory: set[str] = field(default_factory=set)

    def add(self, part: PartRecord) -> None:
        if part.record is None:
            self.without[part.reason] = self.without.get(part.reason, 0) + 1
            return
        self.with_record += 1
        if not part.record.signed:
            self.drafts += 1
        elif part.provisional:
            self.provisional += 1
        if part.exploratory():
            self.exploratory.add(part.exploratory())

    @property
    def approved(self) -> int:
        return self.with_record - self.drafts - self.provisional

    @property
    def total(self) -> int:
        return self.with_record + sum(self.without.values())

    def describe(self) -> str:
        text = f"{self.with_record} of {self.total} part(s) have a pin record"
        if self.with_record:
            text += (f" ({self.approved} approved, {self.drafts} from a DRAFT record, {self.provisional} matched "
                     "provisionally)")
        return text + "; parts without a record are not checked against a record"

    def counts(self, parts: str = "parts") -> dict[str, int]:
        """The same, as counts for the report's coverage table."""
        counts = {parts: self.total, "with an approved pin record": self.approved, "with a DRAFT pin record": self.drafts,
                  "with a provisional match": self.provisional, "with no pin record": sum(self.without.values())}
        # Why there is no record, by reason: the bulk have none written, and the few that nearly
        # matched are the ones worth a look (review round 15).
        counts.update({f"no pin record: {reason}": n for reason, n in sorted(self.without.items())})
        return counts
