"""Independent ECAD connectivity report.

The parser's interpretation of the netlist is itself checked (Astra A-04,
A-25): the ECAD tool exports a second, independently generated report of
which pin sits on which net, and rule R-VAL-001 compares the two. A BOM cannot
do this job, because a BOM carries no pin-to-net information.

The report is one of:

* a CSV with one row per (reference designator, pin, net). Column names are
  matched case-insensitively against the aliases below;
* an Altium "EDIF for PCB" netlist (``.EDF``), read by ``edif.py``, which
  shares no code with the netlist parser it is used to check.

Entries whose net name matches the configured "unconnected" pattern (for
example KiCad's ``unconnected-(U1-Pad3)``) are ignored, since the typed design
leaves such pins off every net. ``load_connectivity`` picks the reader from
the file name.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Iterable, Mapping

from .edif import EDIF_SUFFIXES, EdifError, read_altium_edif

_ALIASES = {
    "refdes": ("refdes", "designator", "reference", "ref", "component", "part"),
    "pin": ("pin", "pin number", "pin_number", "pad", "pin designator"),
    "net": ("net", "net name", "net_name", "signal", "netname"),
}


class ConnectivityReportError(ValueError):
    pass


@dataclass(frozen=True)
class ConnectivityReport:
    source: str
    entries: tuple[tuple[str, str, str], ...]  # (refdes, pin, net)
    issues: tuple[tuple[int, str], ...] = field(default_factory=tuple)
    #: Pins listed on two different nets in the report: their membership is unknown.
    conflicted: frozenset[tuple[str, str]] = frozenset()
    #: Every pin of every part, connected or not, when the report states it (an EDIF export
    #: does; a CSV of pin-to-net rows cannot). None when the report carries no such list.
    pins: Mapping[str, tuple[str, ...]] | None = None

    @cached_property
    def net_of_pin(self) -> dict[tuple[str, str], str]:
        """First-listed net per pin. Conflicted pins are in ``conflicted``; never judge them by this."""
        mapping: dict[tuple[str, str], str] = {}
        for r, p, n in self.entries:
            mapping.setdefault((r, p), n)
        return mapping

    @cached_property
    def nets(self) -> dict[str, set[tuple[str, str]]]:
        groups: dict[str, set[tuple[str, str]]] = {}
        for r, p, n in self.entries:
            groups.setdefault(n, set()).add((r, p))
        return groups


def load_connectivity(path: str | Path, ignore_net_regex: str) -> ConnectivityReport:
    """Load an independent connectivity report: an Altium EDIF netlist by file name, otherwise a CSV."""
    if Path(path).suffix.casefold() in EDIF_SUFFIXES:
        return load_connectivity_edif(path, ignore_net_regex)
    return load_connectivity_csv(path, ignore_net_regex)


def load_connectivity_edif(path: str | Path, ignore_net_regex: str) -> ConnectivityReport:
    """Read an Altium EDIF-for-PCB netlist as the report. Locations in issues are line numbers."""
    try:
        netlist = read_altium_edif(path)
    except EdifError as exc:
        raise ConnectivityReportError(str(exc)) from exc
    return _build(path, netlist.entries(), ignore_net_regex, [], {ref.upper(): pins for ref, pins in netlist.pins.items()})


def load_connectivity_csv(path: str | Path, ignore_net_regex: str) -> ConnectivityReport:
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise ConnectivityReportError(f"{path}: file is empty")
    header = [h.strip().casefold() for h in rows[0]]
    index: dict[str, int] = {}
    for logical, aliases in _ALIASES.items():
        for alias in aliases:
            if alias in header:
                index[logical] = header.index(alias)
                break
        else:
            raise ConnectivityReportError(f"{path}: no {logical!r} column (accepted: {', '.join(aliases)})")
    issues: list[tuple[int, str]] = []
    triples: list[tuple[int, str, str, str]] = []
    for rownum, row in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in row):
            continue
        try:
            triples.append((rownum, row[index["refdes"]], row[index["pin"]], row[index["net"]]))
        except IndexError:
            issues.append((rownum, "row is shorter than the header"))
    return _build(path, triples, ignore_net_regex, issues)


def _build(path: str | Path, triples: Iterable[tuple[int, str, str, str]], ignore_net_regex: str,
           issues: list[tuple[int, str]], pins: Mapping[str, tuple[str, ...]] | None = None) -> ConnectivityReport:
    """Make the report from (row or line, designator, pin, net) entries, whichever file they came from."""
    ignore = re.compile(ignore_net_regex, re.IGNORECASE)
    seen: dict[tuple[str, str], tuple[int, str]] = {}
    entries: list[tuple[str, str, str]] = []
    conflicted: set[tuple[str, str]] = set()
    recorded: set[tuple[str, str, str]] = set()
    for rownum, refdes, pin, net in triples:
        refdes, pin, net = refdes.strip().upper(), pin.strip(), net.strip()
        if not refdes or not pin:
            issues.append((rownum, "row has no designator or pin"))
            continue
        if not net or ignore.search(net):
            continue
        key = (refdes, pin)
        if (refdes, pin, net) in recorded:
            continue  # an exact repeat adds nothing
        if key in seen:
            first_row, first_net = seen[key]
            issues.append((rownum, f"pin {refdes}.{pin} also listed on net {first_net!r} at row {first_row}"))
            conflicted.add(key)
            # Keep every membership, so each implicated report net knows it holds a conflicted pin (A-42).
        else:
            seen[key] = (rownum, net)
        recorded.add((refdes, pin, net))
        entries.append((refdes, pin, net))
    return ConnectivityReport(str(path), tuple(entries), tuple(sorted(issues)), frozenset(conflicted), pins)
