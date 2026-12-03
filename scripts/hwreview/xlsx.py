"""Minimal reader for one worksheet of an Excel workbook (.xlsx), standard library only.

BOMs arrive as spreadsheets more often than as CSV, and asking the engineer to
re-save one as CSV adds a manual step between the export and the review. This
reads the workbook as exported, so the file hashed in the run manifest is the
file the ECAD tool wrote.

What it returns is deliberately plain: every cell as text, in rows whose index
matches the row number Excel shows, plus the set of cells the workbook stores
as **numbers**. That last part matters: a part number such as ``0430450227``
typed into a numeric cell is stored as ``430450227``. The reader cannot
recover the lost zero, but it can say which cells are at risk, and the BOM
loader reports them.

Not supported, and refused instead of guessed at: workbooks with more than one
visible worksheet (export the BOM sheet alone), and files that are not valid
.xlsx packages. Formula cells yield their cached value. Dates are not
interpreted; a BOM has no use for them.
"""

from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_CELL_REF = re.compile(r"^([A-Z]+)(\d+)$")

#: Refuse absurd members instead of loading them into memory.
_MAX_MEMBER_BYTES = 64 * 1024 * 1024


class XlsxError(ValueError):
    pass


@dataclass(frozen=True)
class Sheet:
    name: str
    rows: tuple[tuple[str, ...], ...]  # rows[i] is Excel row i + 1; every row has the same width
    numeric: frozenset[tuple[int, int]]  # (row index, column index) of cells stored as numbers


def column_index(letters: str) -> int:
    """'A' -> 0, 'Z' -> 25, 'AA' -> 26."""
    index = 0
    for ch in letters:
        index = index * 26 + (ord(ch) - ord("A") + 1)
    return index - 1


def read_sheet(path: str | Path) -> Sheet:
    """Read the single visible worksheet of a workbook."""
    try:
        with zipfile.ZipFile(path) as package:
            sheets = _visible_sheets(package, path)
            if len(sheets) != 1:
                names = ", ".join(repr(n) for n, _ in sheets) or "none"
                raise XlsxError(f"{path}: expected one visible worksheet, found {len(sheets)} ({names}); "
                                "export the BOM sheet alone")
            name, member = sheets[0]
            shared = _shared_strings(package, path)
            root = _xml(package, member, path)
    except zipfile.BadZipFile as exc:
        raise XlsxError(f"{path}: not a valid .xlsx file ({exc})") from exc

    cells: dict[tuple[int, int], str] = {}
    numeric: set[tuple[int, int]] = set()
    data = root.find(f"{_MAIN}sheetData")
    next_row = 0
    for row in data.findall(f"{_MAIN}row") if data is not None else ():
        row_index = int(row.get("r")) - 1 if row.get("r") else next_row
        next_row = row_index + 1
        next_col = 0
        for cell in row.findall(f"{_MAIN}c"):
            match = _CELL_REF.match(cell.get("r") or "")
            col_index = column_index(match.group(1)) if match else next_col
            next_col = col_index + 1
            text, is_number = _cell_text(cell, shared, path)
            if text == "":
                continue
            cells[(row_index, col_index)] = text
            if is_number:
                numeric.add((row_index, col_index))

    height = max((r for r, _ in cells), default=-1) + 1
    width = max((c for _, c in cells), default=-1) + 1
    rows = tuple(tuple(cells.get((r, c), "") for c in range(width)) for r in range(height))
    return Sheet(name, rows, frozenset(numeric))


def _xml(package: zipfile.ZipFile, member: str, path: str | Path) -> ET.Element:
    try:
        info = package.getinfo(member)
    except KeyError as exc:
        raise XlsxError(f"{path}: workbook part {member!r} is missing") from exc
    if info.file_size > _MAX_MEMBER_BYTES:
        raise XlsxError(f"{path}: workbook part {member!r} is too large to read ({info.file_size} bytes)")
    try:
        return ET.fromstring(package.read(member))
    except ET.ParseError as exc:
        raise XlsxError(f"{path}: workbook part {member!r} is not valid XML ({exc})") from exc


def _visible_sheets(package: zipfile.ZipFile, path: str | Path) -> list[tuple[str, str]]:
    """(sheet name, package member) for every worksheet that is not hidden."""
    workbook = _xml(package, "xl/workbook.xml", path)
    targets = {
        rel.get("Id"): rel.get("Target") or ""
        for rel in _xml(package, "xl/_rels/workbook.xml.rels", path).findall(f"{_PKG_REL}Relationship")
    }
    result: list[tuple[str, str]] = []
    container = workbook.find(f"{_MAIN}sheets")
    for sheet in container.findall(f"{_MAIN}sheet") if container is not None else ():
        if sheet.get("state") in ("hidden", "veryHidden"):
            continue
        target = targets.get(sheet.get(f"{_REL}id"), "")
        if not target:
            raise XlsxError(f"{path}: worksheet {sheet.get('name')!r} has no part in the workbook")
        member = target.lstrip("/") if target.startswith("/") else str(PurePosixPath("xl") / target)
        result.append((sheet.get("name") or "", member))
    return result


def _shared_strings(package: zipfile.ZipFile, path: str | Path) -> list[str]:
    if "xl/sharedStrings.xml" not in package.namelist():
        return []
    return [_string_item(item) for item in _xml(package, "xl/sharedStrings.xml", path).findall(f"{_MAIN}si")]


def _string_item(item: ET.Element) -> str:
    """Text of a shared or inline string: plain text or rich-text runs, without phonetic guides."""
    parts: list[str] = []
    for child in item:
        if child.tag == f"{_MAIN}t":
            parts.append(child.text or "")
        elif child.tag == f"{_MAIN}r":
            parts.extend(t.text or "" for t in child.findall(f"{_MAIN}t"))
    return "".join(parts)


def _cell_text(cell: ET.Element, shared: list[str], path: str | Path) -> tuple[str, bool]:
    """A cell's text and whether the workbook stores it as a number."""
    kind = cell.get("t") or "n"
    value = cell.find(f"{_MAIN}v")
    raw = value.text if value is not None and value.text is not None else ""
    if kind == "s":
        if raw == "":
            return "", False
        try:
            return shared[int(raw)], False
        except (ValueError, IndexError) as exc:
            raise XlsxError(f"{path}: cell {cell.get('r')} refers to a shared string that does not exist") from exc
    if kind == "inlineStr":
        inline = cell.find(f"{_MAIN}is")
        return (_string_item(inline) if inline is not None else ""), False
    if kind == "b":
        return ("TRUE" if raw == "1" else "FALSE") if raw else "", False
    if kind in ("str", "e"):
        return raw, False
    return raw, raw != ""
