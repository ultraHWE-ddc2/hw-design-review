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

Matching is deliberately narrow. A record applies to a design part only when
the library name, library reference, footprint and the complete list of pin
numbers all match, and every manufacturer part number the BOMs give for that
part is one the record names. Anything else is "no record": the part is then
exactly as it was before pin records existed, and is counted as not covered.

A record that is not signed, or whose content no longer matches the digest in
its sign-off, is a draft. A rule that used a draft record cannot pass.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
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
BASES = frozenset({"quoted", "derived"})
#: Terminal names of discrete parts, for the checks that need to know which end is which.
TERMINALS = frozenset({"gate", "drain", "source", "anode", "cathode", "collector", "base", "emitter", "io"})

#: Library parameters that carry a part's identity in the design file (from the EDIF export).
LIBRARY_NAME = "Library Name"
LIBRARY_REFERENCE = "Library Reference"
#: Library parameters tried for a manufacturer part number when no BOM lists the part.
MPN_PARAMETERS = ("Manufacturer Part Number", "Manufacturer Part Number 1", "Manufacturer_Part_Number", "MPN", "Part Number")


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

    def cite(self) -> str:
        """Where the datasheet says it, for a finding's evidence."""
        e = self.evidence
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
    signed: bool  # reviewed_by is given and the signed digest equals content_sha256

    @property
    def status(self) -> str:
        return f"reviewed by {self.reviewed_by}, {self.reviewed_on}" if self.signed else "DRAFT, not signed"

    def cite(self) -> str:
        return f"{self.source} (sha256 {self.content_sha256[:12]}; {self.status})"


@dataclass(frozen=True)
class PartRecord:
    """The outcome of matching one design part against the records."""

    record: PinRecord | None
    reason: str  # why there is no record; "" when there is one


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

        A part's manufacturer part number is taken from the BOMs that list it;
        failing that from its library parameters; failing that from its value
        field, but only for a part class that is not declared numeric
        (``numeric_prefixes``, the review's ``passive_value_prefixes``): on
        every other class the value field names the part. Real BOMs leave the
        part number of some parts blank, and that must not put the part out of
        reach of its record when the netlist itself names it.
        """
        by_library: dict[tuple[str, str], list[PinRecord]] = {}
        for record in self.records:
            by_library.setdefault((_key(record.library_name), _key(record.library_reference)), []).append(record)
        mpns_from_boms: dict[str, set[str]] = {}
        for bom in boms:
            for line in bom.lines:
                if line.mpn:
                    for ref in line.refdes:
                        mpns_from_boms.setdefault(ref, set()).add(_key(line.mpn))
        result: dict[str, PartRecord] = {}
        for ref, comp in design.components.items():
            result[ref] = self._match_one(ref, comp, by_library, mpns_from_boms.get(ref, set()), pin_inventory,
                                          numeric_prefixes)
        return result

    @staticmethod
    def _match_one(ref: str, comp: Any, by_library: Mapping[tuple[str, str], list[PinRecord]], bom_mpns: set[str],
                   pin_inventory: Mapping[str, tuple[str, ...]] | None, numeric_prefixes: frozenset[str] | None) -> PartRecord:
        disputed = [n for n in (LIBRARY_NAME, LIBRARY_REFERENCE) if n in comp.parameter_conflicts]
        if disputed:
            return PartRecord(None, f"the exports dispute {' and '.join(repr(n) for n in disputed)}")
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
        mpns = set(bom_mpns)
        if not mpns:
            mpns = {_key(comp.parameters[n]) for n in MPN_PARAMETERS if comp.parameters.get(n)}
            if comp.mpn:
                mpns.add(_key(comp.mpn))
        if not mpns and numeric_prefixes is not None and refdes_prefix(ref) not in numeric_prefixes and comp.value:
            mpns.add(_key(comp.value))
        reasons: list[str] = []
        matched: list[PinRecord] = []
        for record in candidates:
            if _key(record.footprint) != _key(comp.footprint or ""):
                reasons.append(f"footprint is {comp.footprint!r}, the record is for {record.footprint!r}")
            elif record.pin_numbers_digest != digest:
                reasons.append("the part's pin numbers are not the ones the record was written for")
            elif not mpns:
                reasons.append("the part's manufacturer part number is not established by a BOM or the library")
            elif not mpns <= {_key(mpn) for _m, mpn, _p in record.applies_to}:
                named = {_key(mpn) for _m, mpn, _p in record.applies_to}
                reasons.append(f"part number {', '.join(sorted(mpns - named))} is not one the record applies to")
            else:
                matched.append(record)
        if len(matched) == 1:
            return PartRecord(matched[0], "")
        if len(matched) > 1:
            return PartRecord(None, f"{len(matched)} records match this part; which applies is not established")
        return PartRecord(None, "; ".join(dict.fromkeys(reasons)))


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

    if not isinstance(document, dict):
        raise PinRecordError([f"{source}: the record must be a JSON object"])
    if document.get("schema") != SCHEMA:
        bad(f"schema must be {SCHEMA!r}")
    known = {"schema", "identity", "applies_to", "pins", "sign_off", "_comment"}
    if set(document) - known:
        bad(f"unknown keys {sorted(set(document) - known)}")

    identity = document.get("identity")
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
            applies.append((text(entry, "manufacturer", where), text(entry, "mpn", where), text(entry, "package", where)))

    pins: dict[str, RecordPin] = {}
    raw_pins = document.get("pins")
    if not isinstance(raw_pins, list) or not raw_pins:
        bad("pins must list every pin of the part")
        raw_pins = []
    for index, raw in enumerate(raw_pins):
        where = f"pins[{index}]"
        if not isinstance(raw, dict):
            bad(f"{where} must be an object")
            continue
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
        source_flag = raw.get("needs_external_source")
        if source_flag is not None and not isinstance(source_flag, bool):
            bad(f"{where}.needs_external_source must be true or false")
        terminal = raw.get("terminal")
        if terminal is not None and terminal not in TERMINALS:
            bad(f"{where}.terminal must be one of {sorted(TERMINALS)}")
        evidence = raw.get("evidence")
        if not isinstance(evidence, dict) or not all(isinstance(evidence.get(k), str) and evidence.get(k).strip()
                                                     for k in ("document", "revision")):
            bad(f"{where}.evidence must name the document and its revision")
            evidence = {}
        elif evidence.get("basis") not in BASES:
            bad(f"{where}.evidence.basis must be one of {sorted(BASES)}")
        elif evidence["basis"] == "derived" and not (isinstance(evidence.get("reasoning"), str) and evidence["reasoning"].strip()):
            bad(f"{where}.evidence: a derived entry must give its reasoning")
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
    signed = False
    if sign_off is not None:
        if not isinstance(sign_off, dict):
            bad("sign_off must be an object")
        else:
            reviewed_by = text(sign_off, "reviewed_by", "sign_off") or None
            reviewed_on = text(sign_off, "reviewed_on", "sign_off") or None
            revision = sign_off.get("revision") if isinstance(sign_off.get("revision"), int) else None
            # A sign-off covers exactly the content it was given for. Content changed afterwards
            # is not signed: the record falls back to a draft instead of being refused, so the
            # run still shows what it would say.
            signed = bool(reviewed_by and reviewed_on and sign_off.get("content_sha256") == content)
    if problems:
        raise PinRecordError(problems)
    return PinRecord(source, library_name, library_reference, footprint, digest, tuple(applies), pins, content,
                     reviewed_by, reviewed_on, revision, signed)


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
    drafts: int = 0
    without: dict[str, int] = field(default_factory=dict)  # reason -> parts

    def add(self, part: PartRecord) -> None:
        if part.record is None:
            self.without[part.reason] = self.without.get(part.reason, 0) + 1
        else:
            self.with_record += 1
            self.drafts += 0 if part.record.signed else 1

    def describe(self) -> str:
        total = self.with_record + sum(self.without.values())
        text = f"{self.with_record} of {total} part(s) have a pin record"
        if self.drafts:
            text += f", {self.drafts} of them from a DRAFT record"
        return text + "; parts without a record are not covered by this rule"
