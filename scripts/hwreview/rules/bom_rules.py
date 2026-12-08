"""Netlist-to-BOM reconciliation: R-BOM-001 to R-BOM-006.

These rules compare part attributes. They cannot validate connectivity,
because a BOM carries no pin-to-net information; that is R-VAL-001's job
(Astra A-25).
"""

from __future__ import annotations

from ..bom import Bom, ValueComparison, compare_values, footprints_match
from ..capability import Capability
from ..config import ReviewConfig, natural_key, refdes_prefix
from ..evidence import EvidenceKind
from ..outcomes import Outcome, Severity
from .base import ReviewInputs, Rule, RuleEvaluation, bom_evidence, bom_file_evidence, netlist_evidence


def _no_boms(ev: RuleEvaluation) -> RuleEvaluation:
    return ev.set_level(Outcome.INDETERMINATE, "no BOM supplied")


class RefdesAgreement(Rule):
    rule_id = "R-BOM-001"
    version = "1.2.0"
    title = "Reference designators agree between netlist and BOM"
    description = (
        "Every netlist designator appears exactly once in each variant's BOM and every BOM designator exists "
        "in the netlist. Prefixes in non_bom_prefixes (fiducials, logos, mounting holes) are exempt. BOM rows "
        "that could not be read are reported as indeterminate. Under a fitting_from_boms declaration (BOMs "
        "list fitted parts only) a netlist part absent from a BOM passes, with a visible note, only when the "
        "full BOM lists it or the schematic marks it not fitted; any other absence still fails, and so does a "
        "part on a variant BOM that the full BOM does not list."
    )
    severity = Severity.HIGH
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.BOM})
    config_keys = ("non_bom_prefixes", "fitting_from_boms")

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config = inputs.design, inputs.config
        ev = RuleEvaluation()
        if not inputs.boms:
            return _no_boms(ev)
        declared = config.fitting_from_boms
        full = next((b for b in inputs.boms if declared and b.variant == declared.full_bom), None)
        on_full = full.lines_by_refdes() if full is not None else {}
        for bom in inputs.boms:
            v = bom.variant
            for row, problem in bom.issues:
                ev.indeterminate(f"variant:{v}:row:{row}", f"BOM {v} row {row}: {problem}")
            by_ref = bom.lines_by_refdes()
            occurrences: dict[str, int] = {}
            for line in bom.lines:
                for ref in line.refdes:
                    occurrences[ref] = occurrences.get(ref, 0) + 1
            netlist_refs = {r for r in design.components if refdes_prefix(r) not in config.non_bom_prefixes}
            for ref in sorted(set(netlist_refs) | set(by_ref), key=natural_key):
                subject = f"variant:{v}:refdes:{ref}"
                ev.evaluated.add(subject)
                if ref in netlist_refs and ref not in by_ref and ref in bom.absent_not_fitted:
                    ev.note(subject, f"{ref} is not on BOM {v}: inferred not fitted under the fitting_from_boms "
                                     f"declaration ({bom.absent_not_fitted[ref]}); not independently verified")
                elif ref in netlist_refs and ref not in by_ref:
                    ev.fail(
                        subject,
                        f"{ref} is in the netlist but missing from BOM {v}",
                        self.severity,
                        [netlist_evidence(design, f"component {ref}", "present in netlist"),
                         bom_file_evidence(bom, f"{ref} not listed")],
                        {"problem": "missing_from_bom"},
                    )
                elif ref in by_ref and ref not in design.components:
                    line = by_ref[ref][0]
                    ev.fail(
                        subject,
                        f"{ref} is on BOM {v} row {line.row} but not in the netlist",
                        self.severity,
                        [bom_evidence(bom, line, f"lists {ref}"),
                         netlist_evidence(design, "components", f"{ref} not present")],
                        {"problem": "missing_from_netlist"},
                    )
                elif full is not None and bom is not full and ref in by_ref and ref not in on_full:
                    line = by_ref[ref][0]
                    ev.fail(
                        subject,
                        f"{ref} is on BOM {v} row {line.row} but not on the full BOM {full.variant}",
                        self.severity,
                        [bom_evidence(bom, line, f"lists {ref}"), bom_file_evidence(full, f"{ref} not listed")],
                        {"problem": "missing_from_full_bom"},
                    )
                elif occurrences.get(ref, 0) > 1:
                    rows = sorted({line.row for line in by_ref[ref]})
                    ev.fail(
                        subject,
                        f"{ref} appears {occurrences[ref]} times in BOM {v} (rows {', '.join(map(str, rows))})",
                        self.severity,
                        [bom_evidence(bom, line, f"lists {ref}") for line in by_ref[ref]],
                        {"problem": "duplicate", "count": occurrences[ref]},
                    )
        return ev


class QuantityMatches(Rule):
    rule_id = "R-BOM-002"
    version = "1.1.0"
    title = "BOM quantity matches the designator count"
    description = (
        "A line whose quantity differs from its number of designators was usually edited by hand. A row that the "
        "BOM's own DNP or Fitted column marks as not fitted may carry quantity 0: that is how an ECAD tool writes a "
        "variant BOM, and it is consistent. Quantity 0 never establishes that a row is not fitted."
    )
    severity = Severity.MEDIUM
    evidence_kinds = frozenset({EvidenceKind.BOM})

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        ev = RuleEvaluation()
        if not inputs.boms:
            return _no_boms(ev)
        for bom in inputs.boms:
            v = bom.variant
            if not bom.has_column("quantity"):
                ev.indeterminate(f"variant:{v}", f"BOM {v} has no quantity column", [bom_file_evidence(bom, "no quantity column")])
                continue
            for line in bom.lines:
                subject = f"variant:{v}:bomline:{line.first_refdes}"
                if line.quantity is None:
                    ev.indeterminate(
                        subject,
                        f"BOM {v} row {line.row}: quantity {line.quantity_raw!r} is not a whole number",
                        [bom_evidence(bom, line, f"quantity cell {line.quantity_raw!r}")],
                    )
                    continue
                ev.evaluated.add(subject)
                if (line.quantity == 0 and line.refdes and line.dnp is True
                        and (bom.has_column("dnp") or bom.has_column("fitted"))):
                    # Stated not fitted by the BOM's own column, with nothing to buy: consistent.
                    # The designators stay listed, so identity and variant checks still see them.
                    ev.note(subject, f"BOM {v} row {line.row}: quantity 0 on a row the BOM marks not fitted "
                                     f"({len(line.refdes)} designator(s)); consistent")
                    continue
                if line.quantity != len(line.refdes):
                    ev.fail(
                        subject,
                        f"BOM {v} row {line.row}: quantity {line.quantity} but {len(line.refdes)} designators",
                        self.severity,
                        [bom_evidence(bom, line, f"quantity {line.quantity}; designators {' '.join(line.refdes)}")],
                        {"quantity": line.quantity, "refdes": list(line.refdes)},
                    )
        return ev


class _AttributeAgreement(Rule):
    """Shared logic for value and footprint comparison.

    Missing on both sides is indeterminate, never a pass (Astra A-27), unless
    the configuration declares the part's prefix as having no such attribute.
    A designator on several BOM lines is indeterminate: R-BOM-001 reports it.
    """

    bom_column: str
    attribute: str
    exempt_prefixes_key: str | None = None

    def compare(self, ref: str, config: ReviewConfig, design_value: str, bom_value: str) -> ValueComparison:
        raise NotImplementedError

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config = inputs.design, inputs.config
        exempt = getattr(config, self.exempt_prefixes_key) if self.exempt_prefixes_key else frozenset()
        ev = RuleEvaluation()
        if not inputs.boms:
            return _no_boms(ev)
        for bom in inputs.boms:
            v = bom.variant
            if not bom.has_column(self.bom_column):
                ev.indeterminate(
                    f"variant:{v}", f"BOM {v} has no {self.attribute} column", [bom_file_evidence(bom, f"no {self.attribute} column")]
                )
                continue
            by_ref = bom.lines_by_refdes()
            for ref in sorted(set(design.components) & set(by_ref), key=natural_key):
                subject = f"variant:{v}:refdes:{ref}"
                if len(by_ref[ref]) > 1:
                    ev.indeterminate(subject, f"{ref} is on {len(by_ref[ref])} lines of BOM {v} (see R-BOM-001)")
                    continue
                line = by_ref[ref][0]
                d_val = getattr(design.components[ref], self.attribute)
                b_val = getattr(line, self.attribute)
                facts = [netlist_evidence(design, f"component {ref}", f"{self.attribute} {d_val!r}"),
                         bom_evidence(bom, line, f"{self.attribute} {b_val!r}")]
                if d_val is None and b_val is None and refdes_prefix(ref) in exempt:
                    continue  # declared to have no such attribute: neither passed nor failed
                if d_val is None or b_val is None:
                    side = "netlist and BOM" if d_val is None and b_val is None else ("netlist" if d_val is None else "BOM")
                    ev.indeterminate(subject, f"{ref}: {self.attribute} missing from the {side}, so it cannot be compared", facts)
                    continue
                result = self.compare(ref, config, d_val, b_val)
                if result.match is None:
                    ev.indeterminate(subject, f"{ref}: {self.attribute} cannot be compared: {result.reason}", facts,
                                     {"aspect": result.aspect})
                    continue
                ev.evaluated.add(subject)
                if not result.match:
                    ev.fail(
                        subject,
                        f"{ref}: netlist {self.attribute} {d_val!r} but BOM {v} row {line.row} says {b_val!r}"
                        + (f" ({result.reason})" if result.reason else ""),
                        self.severity,
                        facts,
                        {"netlist": d_val, "bom": b_val, "line": list(line.refdes), "mpn": line.mpn,
                         "aspect": result.aspect},
                    )
                else:
                    ev.verify(subject, result.compared)
                    if result.uncompared:
                        ev.note(subject, f"{ref}: {result.reason}", result.uncompared_aspects)
        return ev


class ValueAgreement(_AttributeAgreement):
    rule_id = "R-BOM-003"
    version = "1.13.0"
    title = "Component value agrees between netlist and BOM"
    description = (
        "Nominal values are compared numerically when both parse (4k7 = 4.7 kOhm = 4700), unit-aware, with "
        "separated units read ('10 F', '50 V'). Voltage, power, current, tolerance and dielectric stated on "
        "both sides must agree; one side stating an attribute twice with different values is indeterminate. "
        "An attribute stated on one side only, or text not interpreted, is listed in a visible note on the "
        "passing subject, and a finding about that attribute stays open. Text values compare exactly. Missing "
        "on both sides is indeterminate unless the prefix is in no_value_prefixes. A letter used as the decimal "
        "point (4k7, 4n7) is read as a number only on parts whose prefix is in passive_value_prefixes; on any "
        "other part it is a name (4N25) and compares as text. Two numbers written without a prefix or unit "
        "compare exactly (2002411732 is not 2002411733), and digits written with a leading zero (0603, "
        "0430450227) are text, so a zero lost in a spreadsheet is a difference. Only parts whose prefix is in "
        "passive_value_prefixes have a value in this sense: on every other part the field names the part and is "
        "compared whole, as text. Values are exact decimals with no tolerance, and uninterpreted text that differs "
        "between the two sides is indeterminate. Each numeric part class has a declared quantity (value_units): "
        "an omitted unit is read as that one, and a unit of another dimension is a mismatch. On a numeric part a "
        "text that is not read as a number is compared with its case kept: texts that differ only in case, or a "
        "side that is not read against a side that is, are indeterminate; identical texts that neither side reads as "
        "a value are indeterminate too, with the textual agreement recorded as evidence. The letter-as-decimal-point "
        "form written apart (10 R 5, 10 k5) is read as one value; a fraction (1/2) is one token, read as a power "
        "rating or left unread; numeric text left after the value (a short bare number, k5, 1/2, 2Ohm) makes the "
        "comparison indeterminate before any nominal comparison, and so does any other text after the value that "
        "is not a recognised attribute and is not declared as descriptive in value_metadata_tokens (no text is "
        "taken as harmless by its characters, and four digits are not taken as a package code); an unsigned "
        "exponent (1E3) is read on a numeric part class; a capital letter written apart after the value that is "
        "both a tolerance grade and a multiplier or unit (F, G, K, M) is read both ways on each side "
        "independently, and the comparison is indeterminate unless every pairing agrees. The rule's reason says "
        "how many subjects had their nominal value compared and how many were compared as part names only."
    )
    severity = Severity.HIGH
    required_capabilities = frozenset({Capability.COMPONENT_VALUES})
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.BOM})
    config_keys = ("no_value_prefixes", "passive_value_prefixes", "value_units", "value_metadata_tokens")
    bom_column = "value"
    attribute = "value"
    exempt_prefixes_key = "no_value_prefixes"

    def compare(self, ref: str, config: ReviewConfig, design_value: str, bom_value: str) -> ValueComparison:
        # A letter used as the decimal point ("4k7") is read as a number only on parts that carry a
        # numeric value; elsewhere "4N25" is a part name and must not match 4.25 nF (Astra A-50).
        letter_point = refdes_prefix(ref) in config.passive_value_prefixes
        expected = config.value_units.get(refdes_prefix(ref)) if letter_point else None
        return compare_values(design_value, bom_value, ("netlist", "BOM"), letter_point, identifier=not letter_point,
                              expected_unit=expected, unit_required=letter_point,
                              metadata_tokens=config.value_metadata_tokens)

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        ev = super().evaluate(inputs)
        # Coverage by the question answered (round 13, point 3): a part compared as a part name
        # has had its text compared, not its nominal value.
        numeric = sum(1 for s in ev.evaluated if refdes_prefix(s.rsplit(":", 1)[-1]) in inputs.config.passive_value_prefixes)
        named = len(ev.evaluated) - numeric
        coverage = (f"nominal value compared for {numeric} subject(s); part-name text compared for {named} subject(s), "
                    "whose nominal values are not compared") if ev.evaluated else ""
        if ev.evaluated:
            ev.coverage = {"nominal value compared": numeric, "part-name text compared (nominal value not compared)": named}
        # Identical text that is not a value, on a part class declared numeric, is undecided (round
        # 12, point 1). On a board whose value field holds part numbers that is every resistor and
        # capacitor, and the remedy is a declaration, so the rule says which one.
        unread = sum(1 for r in ev.results if "but neither is read as a value" in r.message)
        hint = (f"{unread} subject(s) carry the same text on both sides that is not read as a value. If the value "
                "field of those part classes holds a part number on this board, declare it by taking the class "
                "out of passive_value_prefixes; the texts are then compared as part names") if unread else ""
        if not ev.reason:
            ev.reason = ". ".join(part for part in (coverage, hint) if part)
        return ev


class FootprintAgreement(_AttributeAgreement):
    rule_id = "R-BOM-004"
    version = "1.2.0"
    title = "Footprint agrees between netlist and BOM"
    description = (
        "Footprints are compared ignoring case, spacing and a library prefix present on only one side. "
        "Missing on either side is indeterminate."
    )
    severity = Severity.HIGH
    required_capabilities = frozenset({Capability.COMPONENT_FOOTPRINTS})
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.BOM})
    bom_column = "footprint"
    attribute = "footprint"

    def compare(self, ref: str, config: ReviewConfig, design_value: str, bom_value: str) -> ValueComparison:
        same = bool(footprints_match(design_value, bom_value))
        return ValueComparison(same, "", None if same else "footprint", compared=("footprint",) if same else ())


class DnpAgreement(Rule):
    rule_id = "R-BOM-005"
    version = "1.2.0"
    title = "Schematic DNP agrees with the BOM"
    description = (
        "The schematic DNP attribute describes one variant. With one BOM that is the variant compared; with "
        "several, schematic_dnp_variant must name it (Astra A-34), or a fitting_from_boms declaration names the "
        "full BOM, which is then the one compared. Only parts the BOM lists are compared: a part the schematic "
        "marks not fitted that a BOM nevertheless lists is a failure; an absent part is R-BOM-001's subject. "
        "Not applicable only when the configuration declares, with a named approver, that fitting is held only "
        "in variants (schematic_dnp_authority)."
    )
    severity = Severity.HIGH
    required_capabilities = frozenset({Capability.SCHEMATIC_DNP})
    evidence_kinds = frozenset({EvidenceKind.NETLIST, EvidenceKind.BOM})
    config_keys = ("schematic_dnp_variant", "schematic_dnp_authority", "schematic_dnp_authority_approved_by",
                   "fitting_from_boms")

    def applicability(self, inputs: ReviewInputs) -> tuple[Outcome, str] | None:
        config = inputs.config
        if config.schematic_dnp_authority == "variants_only":
            return (Outcome.NOT_APPLICABLE,
                    f"configuration declares fitting is held only in variants "
                    f"(approved by {config.schematic_dnp_authority_approved_by})")
        return None

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config = inputs.design, inputs.config
        ev = RuleEvaluation()
        if not inputs.boms:
            return _no_boms(ev)
        declared_full = config.fitting_from_boms.full_bom if config.fitting_from_boms else None
        if len(inputs.boms) > 1 and not (config.schematic_dnp_variant or declared_full):
            return ev.set_level(
                Outcome.INDETERMINATE,
                "several BOMs supplied; set schematic_dnp_variant to name the variant the schematic DNP describes",
            )
        wanted = config.schematic_dnp_variant or declared_full or inputs.boms[0].variant
        bom: Bom | None = next((b for b in inputs.boms if b.variant == wanted), None)
        if bom is None:
            return ev.set_level(Outcome.INDETERMINATE, f"no BOM supplied for schematic_dnp_variant {wanted!r}")
        if not bom.dnp_known:
            return ev.set_level(Outcome.INDETERMINATE, f"BOM {wanted} carries no DNP information")
        by_ref = bom.lines_by_refdes()
        state = bom.dnp_state()
        for ref in sorted(set(design.components) & set(by_ref), key=natural_key):
            subject = f"variant:{wanted}:refdes:{ref}"
            line = by_ref[ref][0]
            d_dnp, b_dnp = design.components[ref].dnp, state.get(ref)
            if d_dnp is None or b_dnp is None:
                ev.indeterminate(
                    subject,
                    f"{ref}: DNP state unknown on the {'netlist' if d_dnp is None else 'BOM'} side",
                    [bom_evidence(bom, line, f"DNP {b_dnp!r}")],
                )
                continue
            ev.evaluated.add(subject)
            if d_dnp != b_dnp:
                word = {True: "DNP", False: "fitted"}
                ev.fail(
                    subject,
                    f"{ref}: schematic says {word[d_dnp]}, BOM {wanted} row {line.row} says {word[b_dnp]}",
                    self.severity,
                    [netlist_evidence(design, f"component {ref}", f"dnp={d_dnp}"),
                     bom_evidence(bom, line, f"dnp={b_dnp}")],
                    {"netlist": d_dnp, "bom": b_dnp},
                )
        return ev


class PartNumberPresent(Rule):
    rule_id = "R-BOM-006"
    version = "1.0.0"
    title = "Every BOM line has a manufacturer part number"
    description = (
        "A line without an MPN (for example a generic '100nF 0402') cannot support rating checks: those "
        "checks will report indeterminate for its parts. A missing manufacturer name is LOW."
    )
    severity = Severity.MEDIUM
    evidence_kinds = frozenset({EvidenceKind.BOM})

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        ev = RuleEvaluation()
        if not inputs.boms:
            return _no_boms(ev)
        for bom in inputs.boms:
            v = bom.variant
            if not bom.has_column("mpn"):
                subject = f"variant:{v}:bom"
                ev.evaluated.add(subject)
                ev.fail(
                    subject,
                    f"BOM {v} has no manufacturer part number column",
                    self.severity,
                    [bom_file_evidence(bom, "no MPN column found")],
                    {"columns": sorted(bom.columns)},
                )
                continue
            for line in bom.lines:
                subject = f"variant:{v}:bomline:{line.first_refdes}"
                ev.evaluated.add(subject)
                if not line.mpn:
                    ev.fail(
                        subject,
                        f"BOM {v} row {line.row} ({', '.join(line.refdes)}): no manufacturer part number",
                        self.severity,
                        [bom_evidence(bom, line, f"value {line.value!r}, MPN empty")],
                        {"value": line.value},
                    )
                elif not line.manufacturer and bom.has_column("manufacturer"):
                    ev.fail(
                        subject,
                        f"BOM {v} row {line.row}: MPN {line.mpn} has no manufacturer name",
                        Severity.LOW,
                        [bom_evidence(bom, line, f"MPN {line.mpn!r}, manufacturer empty")],
                        {"mpn": line.mpn},
                    )
        return ev
