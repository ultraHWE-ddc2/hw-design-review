"""Parser capability report.

A netlist export does not always carry every semantic a check needs: pin
electrical types, no-connect markers, hidden power pins, hierarchy and so on
(Astra A-04). The parser declares, per capability, whether the export carried
it. A rule that needs a capability the export lacks is refused with outcome
``unsupported``; it is never run on a guess.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable, Mapping


class Capability(str, Enum):
    PIN_ELECTRICAL_TYPES = "pin_electrical_types"  # every pin has an electrical type
    NO_CONNECT_MARKERS = "no_connect_markers"  # intentional no-connects are marked
    COMPLETE_PIN_LISTS = "complete_pin_lists"  # every package pin is listed, hidden ones too
    HIERARCHY = "hierarchy"  # sheet paths and hierarchical/off-sheet ports
    NET_TIES = "net_ties"  # net-tie components are identified
    COMPONENT_VALUES = "component_values"  # schematic value attribute exported
    COMPONENT_FOOTPRINTS = "component_footprints"  # footprint attribute exported
    SCHEMATIC_DNP = "schematic_dnp"  # schematic DNP attribute exported
    COMPONENT_PARAMETERS = "component_parameters"  # each part's library parameters exported


@dataclass(frozen=True)
class CapabilityReport:
    present: frozenset[Capability]
    #: Per capability: how the parser established it, or why it is absent.
    notes: Mapping[Capability, str] = field(default_factory=dict)

    def has(self, capability: Capability) -> bool:
        return capability in self.present

    def missing(self, required: Iterable[Capability]) -> list[Capability]:
        return sorted((c for c in required if c not in self.present), key=lambda c: c.value)

    def to_dict(self) -> dict[str, dict[str, object]]:
        return {
            c.value: {"present": c in self.present, "note": self.notes.get(c, "")}
            for c in sorted(Capability, key=lambda c: c.value)
        }
