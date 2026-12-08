"""The text of a layout rule on a net, as an ECAD tool writes it into a netlist export.

A schematic can carry layout directives: a net class, and layout rules such
as a length limit. The exports write them beside the nets. They say nothing
about connectivity, and no rule of this tool evaluates them. They are read so
that a raw export can be used as exported, and they are read narrowly, so
that nothing else is read past in their place (review round 14, A-94).

The grammar below was established from real exports, not from a format
specification. A layout rule is one line::

    <rule name> [<setting> = <number><unit>  <setting> = <number><unit> ...]

for example ``Length Constraint [Min Length = 0mm    Max Length = 50mm]``.
The name and the setting names are words of letters; each setting has a
number with an optional unit. Text of any other shape is not a layout rule:
a line of node references, a bracket, free text.

Three rule families have been seen in real exports (``KNOWN_FAMILIES``). A
rule of the right shape with another name is read, since the shape leaves no
room for connectivity, and is reported as a family not yet seen, to be
verified against the exporter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: Rule families seen in real exports, casefolded.
KNOWN_FAMILIES = frozenset({"daisy chain stub length", "length constraint", "matched net lengths"})

_RULE = re.compile(r"^(?P<name>[A-Za-z]+(?: [A-Za-z]+)*)\s*\[(?P<body>[^\[\]]+)\]$")
_SETTING = re.compile(r"\s*(?P<key>[A-Za-z]+(?: [A-Za-z]+)*)\s*=\s*(?P<value>-?\d+(?:\.\d+)?)\s*(?P<unit>mm|mil|um|µm|in|ps|ns|%)?(?=\s|$)")


@dataclass(frozen=True)
class LayoutRule:
    family: str  # the rule's name as written
    settings: tuple[tuple[str, str], ...]  # (setting name, value with its unit)

    @property
    def known(self) -> bool:
        """The family is one seen in a real export."""
        return self.family.casefold() in KNOWN_FAMILIES


def parse_layout_rule(text: str) -> LayoutRule | None:
    """Read one layout rule, or None when the text is not of that shape."""
    match = _RULE.match(text.strip())
    if match is None:
        return None
    body = match.group("body")
    settings: list[tuple[str, str]] = []
    position = 0
    while body[position:].strip():
        setting = _SETTING.match(body, position)
        if setting is None:
            return None
        settings.append((setting.group("key"), setting.group("value") + (setting.group("unit") or "")))
        position = setting.end()
    return LayoutRule(match.group("name"), tuple(settings)) if settings else None


def unverified_families(texts) -> list[str]:
    """Names of the rule families in ``texts`` that have not been seen in a real export."""
    rules = (parse_layout_rule(text) for text in texts)
    return sorted({rule.family for rule in rules if rule is not None and not rule.known})
