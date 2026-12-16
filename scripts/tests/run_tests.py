"""Regression tests for the hwreview 1A foundation.

Run:  python -I scripts/tests/run_tests.py

The fixture is a small, correct pilot board (LDO, MCU, I2C sensor, connector,
pull-ups, a pair of 0-ohm option links). Every test copies it and either
leaves it clean (negative control: nothing may be flagged) or seeds one known
error (positive case: the named rule must flag the named subject). Files are
written to a temporary directory and removed afterwards.

Review round 3 (Astra A-26 to A-40) added the drive, missing-data, fitting,
value, waiver, lifecycle, derivation, exploratory-run, content-identity,
coverage, No ERC, naming, execution-failure and golden-fixture tests below.
"""

from __future__ import annotations

import ast
import copy
import csv
import io
import json
import re
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
SKILL_ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

from hwreview import SCHEMA_DESIGN  # noqa: E402
from hwreview.bom import BomError  # noqa: E402
from hwreview.bom import (  # noqa: E402
    compare_values,
    expand_refdes,
    footprints_match,
    load_bom,
    load_bom_csv,
    parse_dnp,
    parse_value,
    values_match,
)
from hwreview.calc import buck  # noqa: E402
from hwreview.capability import Capability  # noqa: E402
from hwreview.cli import main as cli_main  # noqa: E402
from hwreview.config import ConfigError, config_from_dict, load_config, validate_against_design  # noqa: E402
from hwreview.coverage import CoverageError, CoverageRow, load_coverage, validate_coverage  # noqa: E402
from hwreview.design import DesignSchemaError, design_from_dict  # noqa: E402
from hwreview.engine import Label, RuleContractError, decide_label, evaluate_rule, resolve_fitting, run_rules  # noqa: E402
from hwreview.evidence import EvidenceKind  # noqa: E402
from hwreview.jsonio import loads as strict_loads  # noqa: E402
from hwreview.findings import Disposition, Lifecycle, Register, RegisterError  # noqa: E402
from hwreview.edif import EdifError, parse_altium_edif  # noqa: E402
from hwreview.independent import ConnectivityReportError, load_connectivity, load_connectivity_csv  # noqa: E402
from hwreview.manifest import (  # noqa: E402
    BaselineError,
    BaselineRecord,
    ExportRecord,
    InputFile,
    build_manifest,
    check_baseline,
    code_sha256,
    sha256_file,
)
from hwreview.outcomes import Outcome, Severity  # noqa: E402
from hwreview.parsers.altium import (  # noqa: E402
    AltiumParseError,
    build_design,
    derive,
    load_pin_attributes,
    merge_parameters,
    parse_protel,
    split_node,
    verify_derivation,
)
from hwreview.rules import RULES, RULES_1A, RULES_1B, RULESET_ID, RULESET_RUN_ID, rule_by_id  # noqa: E402
from hwreview.rules.base import ReviewInputs, Rule, RuleEvaluation, bom_file_evidence  # noqa: E402
from hwreview.rules.naming import _digit_inserted_mid, normalize_net_leaf  # noqa: E402
from hwreview.pinrecords import (  # noqa: E402
    PinRecordError,
    PinRecordSet,
    content_digest,
    load_pin_records,
    parse_record,
    pin_numbers_digest,
)
from hwreview.report import FINDING_GROUPS, grouped_findings  # noqa: E402
from hwreview.rules.ratings import VOLTAGE_PARAMETERS, parse_ohms, parse_resistance, parse_volts, read_parameter  # noqa: E402

# --------------------------------------------------------------------------- fixture

ALL_CAPS = {c.value: {"present": True, "note": "fixture"} for c in Capability}


def _pins(*spec):
    out = []
    for item in spec:
        number, name, ptype = item[:3]
        pin = {"number": number, "name": name, "type": ptype}
        if len(item) > 3:
            pin.update(item[3])
        out.append(pin)
    return out


def passive2():
    return _pins(("1", None, "passive"), ("2", None, "passive"))


def pilot_design() -> dict:
    comps = [
        {"refdes": "J1", "value": "CONN_5", "footprint": "Conn_1x05", "sheet": "/",
         "pins": _pins(*[(str(i), n, "passive") for i, n in enumerate(["VIN", "GND", "UART_RX", "USB_DP", "USB_DN"], 1)])},
        {"refdes": "U1", "value": "LDO3V3", "footprint": "SOT-23-5", "sheet": "/pwr/",
         "pins": _pins(("1", "VIN", "power_in"), ("2", "GND", "power_in"), ("3", "VOUT", "power_out"), ("4", "EN", "input"))},
        {"refdes": "U2", "value": "MCU", "footprint": "QFN-32", "sheet": "/mcu/",
         "pins": _pins(("1", "VDD", "power_in"), ("2", "VSS", "power_in"), ("3", "RESET_N", "input"),
                       ("4", "SDA", "bidirectional"), ("5", "SCL", "bidirectional"), ("6", "UART_RX", "input"),
                       ("7", "GPIO7", "bidirectional", {"no_connect": True}), ("8", "BOOT", "input"),
                       ("9", "USB_DP", "bidirectional"), ("10", "USB_DN", "bidirectional"))},
        {"refdes": "U3", "value": "SENSOR", "footprint": "DFN-6", "sheet": "/mcu/",
         "pins": _pins(("1", "VDD", "power_in"), ("2", "GND", "power_in"), ("3", "SDA", "bidirectional"),
                       ("4", "SCL", "input"), ("5", "ADDR", "input"))},
    ]
    for ref, val, sheet in (("R1", "10k", "/mcu/"), ("R2", "4k7", "/mcu/"), ("R3", "4k7", "/mcu/"), ("R4", "10k", "/mcu/"),
                            ("R5", "0R", "/pwr/"), ("R6", "0R", "/pwr/")):
        comps.append({"refdes": ref, "value": val, "footprint": "Resistor_SMD:R_0402", "sheet": sheet, "pins": passive2()})
    for ref, val, fp, sheet in (("C1", "10uF", "C_0805", "/pwr/"), ("C2", "10uF", "C_0805", "/pwr/"),
                                ("C3", "100nF", "C_0402", "/mcu/"), ("C4", "100nF", "C_0402", "/mcu/")):
        comps.append({"refdes": ref, "value": val, "footprint": fp, "sheet": sheet, "pins": passive2()})
    comps.append({"refdes": "FID1", "footprint": "Fiducial_1mm", "sheet": "/", "pins": []})
    comps.append({"refdes": "MH1", "footprint": "MountingHole_3.2mm", "sheet": "/", "pins": _pins(("1", None, "passive"))})
    for c in comps:
        c["dnp"] = c["refdes"] == "R5"

    def n(*labels):
        return [{"refdes": lab.split(".")[0], "pin": lab.split(".")[1]} for lab in labels]

    nets = [
        {"name": "VIN", "kind": "power", "nodes": n("J1.1", "U1.1", "C1.1", "R6.1")},
        {"name": "GND", "kind": "ground", "nodes": n("J1.2", "U1.2", "U2.2", "U3.2", "U3.5", "C1.2", "C2.2", "C3.2", "C4.2", "R4.2")},
        {"name": "+3V3", "kind": "power", "nodes": n("U1.3", "U2.1", "U3.1", "C2.1", "C3.1", "C4.1", "R1.1", "R2.1", "R3.1", "R5.1")},
        {"name": "/pwr/EN", "sheet": "/pwr/", "kind": "signal", "nodes": n("U1.4", "R5.2", "R6.2")},
        {"name": "RESET_N", "kind": "signal", "nodes": n("U2.3", "R1.2")},
        {"name": "I2C_SDA", "kind": "signal", "nodes": n("U2.4", "U3.3", "R2.2")},
        {"name": "I2C_SCL", "kind": "signal", "nodes": n("U2.5", "U3.4", "R3.2")},
        {"name": "UART_RX", "kind": "signal", "nodes": n("U2.6", "J1.3")},
        {"name": "/mcu/BOOT", "sheet": "/mcu/", "kind": "signal", "nodes": n("U2.8", "R4.1")},
        {"name": "USB_DP", "kind": "signal", "nodes": n("J1.4", "U2.9")},
        {"name": "USB_DN", "kind": "signal", "nodes": n("J1.5", "U2.10")},
    ]
    return {
        "schema": SCHEMA_DESIGN,
        "design": {"name": "PILOT-1", "revision": "B", "source_tool": "fixture", "source_format": "hand-written"},
        "capabilities": copy.deepcopy(ALL_CAPS),
        "components": comps,
        "nets": nets,
        "ports": [
            {"name": "3V3_IN", "sheet": "/mcu/", "net": "+3V3", "kind": "hierarchical"},
            {"name": "VIN", "sheet": "/pwr/", "net": "VIN", "kind": "hierarchical"},
        ],
        "net_ties": [],
    }


BOM_HEADER = ["Designator", "Quantity", "Value", "Footprint", "Manufacturer", "MPN", "DNP"]


def pilot_bom_rows() -> list[list[str]]:
    return [
        ["J1", "1", "CONN_5", "Conn_1x05", "Molex", "MOLEX-5", ""],
        ["U1", "1", "LDO3V3", "SOT-23-5", "TI", "TLV1117", ""],
        ["U2", "1", "MCU", "QFN-32", "Microchip", "MCU-32", ""],
        ["U3", "1", "SENSOR", "DFN-6", "Bosch", "SENS-6", ""],
        ["R1, R4", "2", "10k", "R_0402", "Yageo", "RC0402-10K", ""],
        ["R2,R3", "2", "4.7k", "R_0402", "Yageo", "RC0402-4K7", ""],
        ["R5", "1", "0R", "R_0402", "Yageo", "RC0402-0R", "DNP"],
        ["R6", "1", "0R", "R_0402", "Yageo", "RC0402-0R", ""],
        ["C1-C2", "2", "10uF", "C_0805", "Murata", "GRM-10U", ""],
        ["C3 C4", "2", "100nF", "C_0402", "Murata", "GRM-100N", ""],
    ]


PILOT_CONFIG = {
    "option_groups": [{"name": "EN_SOURCE", "members": ["R5", "R6"], "rule": "exactly_one"}],
    "supply_nets": [
        {"net": "VIN", "external": True, "reason": "input supply through J1"},
        {"net": "GND", "external": True, "reason": "system ground through J1"},
        {"net": "+3V3", "sources": ["U1"], "reason": "LDO U1 output"},
    ],
    "declared_sources": [{"kind": "pin", "refdes": "J1", "pin": "3", "reason": "UART RX driven by the host"}],
}
ALTIUM_CONFIG = {**PILOT_CONFIG, "schematic_dnp_authority": "variants_only",
                 "schematic_dnp_authority_approved_by": "A. Engineer"}


def connectivity_rows(design: dict) -> list[list[str]]:
    rows = [[node["refdes"], node["pin"], net["name"]] for net in design["nets"] for node in net["nodes"]]
    rows.append(["MH1", "1", "unconnected-(MH1-Pad1)"])  # must be ignored
    return rows


class Workspace:
    """Writes fixture files to a temporary directory."""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def close(self):
        self._tmp.cleanup()

    def write_csv(self, name: str, header: list[str], rows: list[list[str]], encoding="utf-8", delimiter=",") -> Path:
        path = self.root / name
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
        path.write_text(buf.getvalue(), encoding=encoding)
        return path

    def write_json(self, name: str, data) -> Path:
        path = self.root / name
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return path


def build_inputs(ws: Workspace, design: dict | None = None, bom_rows=None, config: dict | None = None,
                 report_rows="auto", tag: str = "") -> ReviewInputs:
    design = design if design is not None else pilot_design()
    config_obj = config_from_dict(PILOT_CONFIG if config is None else config)
    bom_path = ws.write_csv(f"bom{tag}.csv", BOM_HEADER, pilot_bom_rows() if bom_rows is None else bom_rows)
    bom = load_bom_csv(bom_path, "BASE", config_obj.bom_columns, config_obj.dnp_in_value)
    report = None
    if report_rows is not None:
        rows = connectivity_rows(design) if report_rows == "auto" else report_rows
        rpath = ws.write_csv(f"conn{tag}.csv", ["RefDes", "Pin", "Net"], rows)
        report = load_connectivity_csv(rpath, config_obj.report_ignore_net_regex)
    return ReviewInputs(design_from_dict(design), (bom,), report, config_obj)


def run_one(rule_id: str, inputs: ReviewInputs):
    return evaluate_rule(rule_by_id(rule_id), inputs)


def failed_subjects(run) -> set[str]:
    return {r.subject for r in run.failures}


def indeterminate_subjects(run) -> set[str]:
    return {r.subject for r in run.indeterminates}


def move_node(design: dict, label: str, to_net: str, kind: str = "signal") -> None:
    ref, pin = label.split(".")
    for net in design["nets"]:
        net["nodes"] = [nd for nd in net["nodes"] if not (nd["refdes"] == ref and nd["pin"] == pin)]
    target = next((n for n in design["nets"] if n["name"] == to_net), None)
    if target is None:
        target = {"name": to_net, "kind": kind, "nodes": []}
        design["nets"].append(target)
    target["nodes"].append({"refdes": ref, "pin": pin})


def component(design: dict, refdes: str) -> dict:
    return next(c for c in design["components"] if c["refdes"] == refdes)


def add_part(design: dict, refdes: str, pins: list[dict], value="X", footprint="FP") -> None:
    design["components"].append({"refdes": refdes, "value": value, "footprint": footprint, "sheet": "/mcu/",
                                 "dnp": False, "pins": pins})


def add_net(design: dict, name: str, *labels: str) -> None:
    design["nets"].append({"name": name, "kind": "signal",
                           "nodes": [{"refdes": lab.split(".")[0], "pin": lab.split(".")[1]} for lab in labels]})


class Base(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()

    def tearDown(self):
        self.ws.close()


# --------------------------------------------------------------------------- clean fixture (negative control)


class CleanPilot(Base):
    def test_every_rule_passes_on_the_clean_pilot(self):
        runs = run_rules(build_inputs(self.ws), RULES_1A)
        problems = {r.rule_id: (r.outcome.value, r.reason, [x.message for x in r.results]) for r in runs
                    if r.outcome is not Outcome.PASS}
        self.assertEqual(problems, {})

    def test_label_is_passed_with_a_traced_baseline(self):
        runs = run_rules(build_inputs(self.ws), RULES_1A)
        reg = Register("PILOT-1")
        reg.apply_runs(runs, "r1", "t1")
        self.assertEqual(decide_label(runs, reg, baseline_traced=True).label, Label.PASSED)
        self.assertEqual(decide_label(runs, reg, baseline_traced=False).label, Label.INCOMPLETE)

    def test_frozen_rule_list_is_exact(self):
        expected = [
            ("R-VAL-001", "1.2.0"), ("R-CONN-001", "1.0.0"), ("R-CONN-002", "1.9.0"), ("R-CONN-003", "1.1.0"),
            ("R-NAME-001", "1.2.0"), ("R-PORT-001", "1.1.0"), ("R-BOM-001", "1.2.0"), ("R-BOM-002", "1.1.0"),
            ("R-BOM-003", "1.13.0"), ("R-BOM-004", "1.2.0"), ("R-BOM-005", "1.2.0"), ("R-BOM-006", "1.0.0"),
            ("R-VAR-001", "1.4.0"), ("R-VAR-002", "1.10.0"), ("R-VAR-003", "1.4.0"),
        ]
        self.assertEqual([(r.rule_id, r.version) for r in RULES_1A], expected)
        self.assertEqual(RULESET_ID, "1A-2026-11-30-r10")


# --------------------------------------------------------------------------- seeded errors (positive cases)


class SeededErrors(Base):
    def test_split_reset_label_gives_two_single_pin_nets(self):
        d = pilot_design()
        move_node(d, "R1.2", "RST_N")
        run = run_one("R-CONN-001", build_inputs(self.ws, d))
        self.assertEqual(failed_subjects(run), {"net:RESET_N", "net:RST_N"})

    def test_digit_inserted_net_name_is_low(self):
        d = pilot_design()
        move_node(d, "U3.3", "I2C1_SDA")
        run = run_one("R-NAME-001", build_inputs(self.ws, d))
        self.assertEqual(failed_subjects(run), {"netpair:I2C1_SDA <> I2C_SDA"})
        self.assertEqual(run.failures[0].severity, Severity.LOW)

    def test_rail_spelled_two_ways_is_high(self):
        d = pilot_design()
        move_node(d, "U3.1", "+3.3V", kind="power")
        move_node(d, "C4.1", "+3.3V")
        run = run_one("R-NAME-001", build_inputs(self.ws, d))
        self.assertEqual(failed_subjects(run), {"netpair:+3.3V <> +3V3"})
        self.assertEqual(run.failures[0].severity, Severity.HIGH)

    def test_sole_pull_up_marked_dnp(self):
        rows = [r for r in pilot_bom_rows() if r[0] != "R1, R4"]
        rows += [["R1", "1", "10k", "R_0402", "Yageo", "RC0402-10K", "DNP"], ["R4", "1", "10k", "R_0402", "Yageo", "RC0402-10K", ""]]
        inputs = build_inputs(self.ws, bom_rows=rows)
        self.assertEqual(failed_subjects(run_one("R-VAR-001", inputs)), {"variant:BASE:net:RESET_N"})
        self.assertEqual(failed_subjects(run_one("R-VAR-002", inputs)), {"variant:BASE:net:RESET_N"})
        self.assertEqual(failed_subjects(run_one("R-BOM-005", inputs)), {"variant:BASE:refdes:R1"})

    def test_both_option_links_fitted(self):
        rows = pilot_bom_rows()
        rows[6][6] = ""  # R5 fitted as well as R6
        inputs = build_inputs(self.ws, bom_rows=rows)
        self.assertEqual(failed_subjects(run_one("R-VAR-003", inputs)), {"variant:BASE:group:EN_SOURCE"})
        self.assertEqual(failed_subjects(run_one("R-BOM-005", inputs)), {"variant:BASE:refdes:R5"})

    def test_bom_value_copied_from_wrong_row(self):
        rows = pilot_bom_rows()
        rows[5][2] = "1k"
        run = run_one("R-BOM-003", build_inputs(self.ws, bom_rows=rows))
        self.assertEqual(failed_subjects(run), {"variant:BASE:refdes:R2", "variant:BASE:refdes:R3"})

    def test_quantity_does_not_match_designators(self):
        rows = pilot_bom_rows()
        rows[9][1] = "3"
        run = run_one("R-BOM-002", build_inputs(self.ws, bom_rows=rows))
        self.assertEqual(failed_subjects(run), {"variant:BASE:bomline:C3"})

    def test_bom_line_for_a_part_not_in_the_netlist(self):
        rows = pilot_bom_rows() + [["C5", "1", "1uF", "C_0402", "Murata", "GRM-1U", ""]]
        run = run_one("R-BOM-001", build_inputs(self.ws, bom_rows=rows))
        self.assertEqual(failed_subjects(run), {"variant:BASE:refdes:C5"})

    def test_netlist_part_missing_from_bom_and_duplicate_designator(self):
        rows = [r for r in pilot_bom_rows() if r[0] != "U3"] + [["R6", "1", "0R", "R_0402", "Yageo", "RC0402-0R", ""]]
        run = run_one("R-BOM-001", build_inputs(self.ws, bom_rows=rows))
        self.assertEqual(failed_subjects(run), {"variant:BASE:refdes:U3", "variant:BASE:refdes:R6"})

    def test_generic_passive_without_mpn(self):
        rows = pilot_bom_rows()
        rows[8][5] = ""
        run = run_one("R-BOM-006", build_inputs(self.ws, bom_rows=rows))
        self.assertEqual(failed_subjects(run), {"variant:BASE:bomline:C1"})
        self.assertEqual(run.failures[0].severity, Severity.MEDIUM)

    def test_unconnected_pin_without_marker(self):
        d = pilot_design()
        component(d, "U2")["pins"].append({"number": "11", "name": "PA0", "type": "bidirectional"})
        run = run_one("R-CONN-003", build_inputs(self.ws, d))
        self.assertEqual(failed_subjects(run), {"pin:U2.11"})

    def test_input_with_no_source(self):
        d = pilot_design()
        component(d, "U2")["pins"].append({"number": "11", "name": "INT_IN", "type": "input"})
        component(d, "U3")["pins"].append({"number": "6", "name": "INT_EN", "type": "input"})
        add_net(d, "INT", "U2.11", "U3.6")
        run = run_one("R-CONN-002", build_inputs(self.ws, d))
        self.assertEqual(failed_subjects(run), {"net:INT"})

    def test_footprint_mismatch(self):
        rows = pilot_bom_rows()
        rows[9][3] = "C_0603"
        run = run_one("R-BOM-004", build_inputs(self.ws, bom_rows=rows))
        self.assertEqual(failed_subjects(run), {"variant:BASE:refdes:C3", "variant:BASE:refdes:C4"})

    def test_one_sided_port(self):
        d = pilot_design()
        d["ports"].append({"name": "EN_EXT", "sheet": "/pwr/", "net": "/pwr/EN", "kind": "hierarchical"})
        run = run_one("R-PORT-001", build_inputs(self.ws, d))
        self.assertEqual(failed_subjects(run), {"port:/pwr/EN_EXT"})


# --------------------------------------------------------------------------- drive analysis (A-26, A-28)


class DriveAnalysis(Base):
    def _floating(self, extra_pins: dict[str, list[dict]] | None = None, *labels: str):
        d = pilot_design()
        component(d, "U2")["pins"].append({"number": "11", "type": "input"})
        component(d, "U3")["pins"].append({"number": "6", "type": "input"})
        for ref, pins in (extra_pins or {}).items():
            add_part(d, ref, pins)
        add_net(d, "SIG", "U2.11", "U3.6", *labels)
        return d

    def test_resistor_with_both_ends_on_the_net_is_not_a_source(self):
        d = self._floating({"R9": passive2()}, "R9.1", "R9.2")
        self.assertEqual(failed_subjects(run_one("R-CONN-002", build_inputs(self.ws, d))), {"net:SIG"})

    def test_inputs_joined_through_a_resistor_are_both_undriven(self):
        d = pilot_design()
        component(d, "U2")["pins"].append({"number": "11", "type": "input"})
        component(d, "U3")["pins"].append({"number": "6", "type": "input"})
        add_part(d, "R9", passive2())
        add_net(d, "A", "U2.11", "R9.1")
        add_net(d, "B", "U3.6", "R9.2")
        self.assertEqual(failed_subjects(run_one("R-CONN-002", build_inputs(self.ws, d))), {"net:A", "net:B"})

    def test_resistor_chain_to_a_rail_resolves(self):
        d = pilot_design()
        component(d, "U2")["pins"].append({"number": "11", "type": "input"})
        add_part(d, "R9", passive2())
        add_part(d, "R10", passive2())
        add_net(d, "A", "U2.11", "R9.1")
        add_net(d, "MID", "R9.2", "R10.1")
        move_node(d, "R10.2", "+3V3", kind="power")
        run = run_one("R-CONN-002", build_inputs(self.ws, d))
        self.assertEqual(run.outcome, Outcome.PASS)

    def test_undeclared_connector_is_indeterminate(self):
        cfg = {**PILOT_CONFIG, "declared_sources": []}
        run = run_one("R-CONN-002", build_inputs(self.ws, config=cfg))
        self.assertEqual(indeterminate_subjects(run), {"net:UART_RX"})
        self.assertEqual(run.outcome, Outcome.INDETERMINATE)

    def test_supply_load_is_not_a_source(self):
        d = self._floating({"U9": _pins(("1", "VDD", "power_in"))}, "U9.1")
        run = run_one("R-CONN-002", build_inputs(self.ws, d))
        self.assertEqual(indeterminate_subjects(run), {"net:SIG"})

    def test_undeclared_rail_makes_strap_inputs_indeterminate(self):
        d = pilot_design()
        for net in d["nets"]:
            net.pop("kind", None)  # e.g. a netlist that does not mark power nets
        cfg = {**PILOT_CONFIG, "supply_nets": []}
        run = run_one("R-CONN-002", build_inputs(self.ws, d, config=cfg))
        self.assertIn("net:GND", indeterminate_subjects(run))  # U3.5 ADDR strap to GND

    def test_open_collector_needs_a_pull(self):
        d = self._floating({"U9": _pins(("1", "INT", "open_collector"))}, "U9.1")
        run = run_one("R-CONN-002", build_inputs(self.ws, d))
        self.assertEqual(indeterminate_subjects(run), {"net:SIG"})
        d = self._floating({"U9": _pins(("1", "INT", "open_collector")), "R9": passive2()}, "U9.1", "R9.1")
        move_node(d, "R9.2", "+3V3")
        self.assertEqual(run_one("R-CONN-002", build_inputs(self.ws, d, tag="b")).outcome, Outcome.PASS)

    def test_bidirectional_pin_alone_is_conditional_until_declared(self):
        d = self._floating({"U9": _pins(("1", "GPIO", "bidirectional"))}, "U9.1")
        self.assertEqual(indeterminate_subjects(run_one("R-CONN-002", build_inputs(self.ws, d))), {"net:SIG"})
        cfg = {**PILOT_CONFIG, "declared_sources": PILOT_CONFIG["declared_sources"]
               + [{"kind": "pin", "refdes": "U9", "pin": "1", "reason": "push-pull output after boot; reset state reviewed"}]}
        self.assertEqual(run_one("R-CONN-002", build_inputs(self.ws, d, config=cfg, tag="b")).outcome, Outcome.PASS)

    def test_declared_net_with_a_dot_in_its_name(self):
        d = pilot_design()
        component(d, "U2")["pins"].append({"number": "11", "type": "input"})
        component(d, "U3")["pins"].append({"number": "6", "type": "input"})
        add_net(d, "EXT.SIG", "U2.11", "U3.6")
        cfg = {**PILOT_CONFIG, "declared_sources": PILOT_CONFIG["declared_sources"]
               + [{"kind": "net", "net": "EXT.SIG", "reason": "driven by the mating harness"}]}
        self.assertEqual(run_one("R-CONN-002", build_inputs(self.ws, d, config=cfg)).outcome, Outcome.PASS)

    def test_declarations_must_name_things_in_the_design(self):
        from hwreview.config import validate_against_design
        cfg = config_from_dict({**PILOT_CONFIG,
                                "supply_nets": [{"net": "+5V", "sources": ["U8"], "reason": "x"},
                                                {"net": "VIN", "external": True, "variants": ["NOPE_V"], "reason": "x"},
                                                {"net": "+3V3", "sources": ["MH1"], "supplied_from": ["VBAT"],
                                                 "reason": "typo for U1"}],
                                "declared_sources": [{"kind": "pin", "refdes": "J9", "pin": "1", "reason": "x"},
                                                     {"kind": "net", "net": "NOPE", "reason": "x", "depends_on": ["U7"]}],
                                "net_name_allowlist": [{"nets": ["VIN", "GHOST"], "reason": "x", "approved_by": "E"}]})
        design = design_from_dict(pilot_design())
        problems = "\n".join(validate_against_design(cfg, design, ["BASE"]))
        for expected in ("'+5V'", "source U8", "'NOPE_V'", "J9.1", "'NOPE'", "depends on U7",
                         "source MH1, which has no pin on +3V3", "supplied from 'VBAT'", "'GHOST'"):
            self.assertIn(expected, problems)
        self.assertEqual(validate_against_design(config_from_dict(PILOT_CONFIG), design, ["BASE"]), [])
        with self.assertRaises(ConfigError) as ctx:
            config_from_dict({"net_name_allowlist": [["VIN", "VBUS"]]})  # no reason, no approver
        self.assertIn("needs a reason and an approver", str(ctx.exception))
        with self.assertRaises(ConfigError):
            config_from_dict({"declared_sources": [{"kind": "pin", "refdes": "J1", "pin": "3"}]})  # no reason
        with self.assertRaises(ConfigError) as ctx:
            config_from_dict({"supply_nets": ["VIN"]})  # a bare name does not say how the rail is powered
        self.assertIn("how the rail is powered", str(ctx.exception))

    def test_rail_is_unavailable_when_its_regulator_input_rail_is(self):
        cfg = {**PILOT_CONFIG, "supply_nets": [{"net": "VIN", "external": True, "variants": ["ALT"], "reason": "x"},
                                               *PILOT_CONFIG["supply_nets"][1:]]}
        run = run_one("R-VAR-002", build_inputs(self.ws, config=cfg))
        result = next(r for r in run.results if r.subject == "variant:BASE:net:RESET_N")  # 3V3 -> R1 -> RESET_N
        self.assertEqual(result.outcome, Outcome.INDETERMINATE)
        self.assertIn("input rail(s) VIN", result.message)
        # An explicit, empty supplied_from says the source needs no other rail.
        cfg["supply_nets"][2] = {"net": "+3V3", "sources": ["U1"], "supplied_from": [], "reason": "self-powered"}
        run = run_one("R-VAR-002", build_inputs(self.ws, config=cfg, tag="b"))
        self.assertTrue(run.subject_passed("variant:BASE:net:RESET_N"))

    def _bead_chain(self, u1_cell: str):
        """+3V3 (from U1) -> FB1 -> +3V3_A -> R9 -> SIG (an input)."""
        d = pilot_design()
        add_part(d, "FB1", passive2())
        add_part(d, "R9", passive2())
        component(d, "U2")["pins"].append({"number": "11", "type": "input"})
        move_node(d, "FB1.1", "+3V3")
        move_node(d, "FB1.2", "+3V3_A")
        move_node(d, "R9.1", "+3V3_A")
        add_net(d, "SIG", "U2.11", "R9.2")
        rows = pilot_bom_rows() + [["FB1", "1", "X", "FP", "Y", "P", ""], ["R9", "1", "X", "FP", "Y", "P", ""]]
        rows[1][6] = u1_cell
        cfg = {**PILOT_CONFIG, "supply_nets": [*PILOT_CONFIG["supply_nets"],
                                               {"net": "+3V3_A", "sources": ["FB1"], "reason": "filtered by FB1"}]}
        return run_one("R-VAR-002", build_inputs(self.ws, d, rows, config=cfg, tag=u1_cell or "ok"))

    def test_rail_availability_chains_through_a_bead(self):
        self.assertTrue(self._bead_chain("").subject_passed("variant:BASE:net:SIG"))
        self.assertIn("variant:BASE:net:SIG", indeterminate_subjects(self._bead_chain("DNP")))
        unknown = next(r for r in self._bead_chain("maybe").results if r.subject == "variant:BASE:net:SIG")
        self.assertEqual(unknown.context["depends_on"], ["U1"])  # two rails upstream

    def _vin_undeclared(self, plus3v3: dict):
        """VIN is neither a declared rail nor exported as a power net; U1's VIN pin is still power_in."""
        d = pilot_design()
        next(n for n in d["nets"] if n["name"] == "VIN")["kind"] = "signal"
        cfg = {**PILOT_CONFIG, "supply_nets": [PILOT_CONFIG["supply_nets"][1], plus3v3]}
        return d, cfg

    def test_supply_pin_on_an_undeclared_net_is_an_unknown_requirement(self):
        d, cfg = self._vin_undeclared({"net": "+3V3", "sources": ["U1"], "reason": "LDO U1 output"})
        inputs = build_inputs(self.ws, d, config=cfg)
        result = next(r for r in run_one("R-CONN-002", inputs).results if r.subject == "net:RESET_N")
        self.assertEqual(result.outcome, Outcome.INDETERMINATE)
        self.assertIn("supply pin U1.1 is on VIN, which is not a declared supply net", result.message)
        variant = run_one("R-VAR-002", inputs)  # no source in any variant: left to R-CONN-002, never passed
        self.assertFalse(variant.subject_passed("variant:BASE:net:RESET_N"))
        self.assertIn("variant:BASE:net:RESET_N", variant.skipped)
        # Positive control: the engineer states what the source needs.
        d, cfg = self._vin_undeclared({"net": "+3V3", "sources": ["U1"], "supplied_from": ["GND"],
                                       "reason": "LDO U1; input confirmed separately"})
        run = run_one("R-VAR-002", build_inputs(self.ws, d, config=cfg, tag="ok"))
        self.assertTrue(run.subject_passed("variant:BASE:net:RESET_N"))

    def test_source_with_no_identifiable_input_or_an_unconnected_supply_pin(self):
        d = pilot_design()
        add_part(d, "BT1", _pins(("1", "+", "passive")))
        add_part(d, "R9", passive2())
        component(d, "U2")["pins"].append({"number": "11", "type": "input"})
        move_node(d, "BT1.1", "VBAT")
        move_node(d, "R9.1", "VBAT")
        add_net(d, "SIG", "U2.11", "R9.2")
        rows = pilot_bom_rows() + [["BT1", "1", "X", "FP", "Y", "P", ""], ["R9", "1", "X", "FP", "Y", "P", ""]]
        rail = {"net": "VBAT", "sources": ["BT1"], "reason": "coin cell"}
        cfg = {**PILOT_CONFIG, "supply_nets": [*PILOT_CONFIG["supply_nets"], rail]}
        run = run_one("R-CONN-002", build_inputs(self.ws, d, rows, config=cfg))
        result = next(r for r in run.results if r.subject == "net:SIG")
        self.assertEqual(result.outcome, Outcome.INDETERMINATE)
        self.assertIn("no input rail identified for BT1", result.message)
        cfg["supply_nets"][-1] = {**rail, "supplied_from": []}  # a cell needs no other rail
        self.assertTrue(run_one("R-VAR-002", build_inputs(self.ws, d, rows, config=cfg, tag="b"))
                        .subject_passed("variant:BASE:net:SIG"))
        # An unconnected supply pin on a regulator is unknown, not "needs nothing".
        d = pilot_design()
        component(d, "U1")["pins"].append({"number": "5", "name": "VBIAS", "type": "power_in"})
        run = run_one("R-CONN-002", build_inputs(self.ws, d, tag="c"))
        result = next(r for r in run.results if r.subject == "net:RESET_N")
        self.assertEqual(result.outcome, Outcome.INDETERMINATE)
        self.assertIn("supply pin U1.5 is unconnected", result.message)

    def test_declared_pin_dependency_is_not_bypassed_by_its_pin_type(self):
        d = pilot_design()
        component(d, "J1")["pins"][2]["type"] = "output"
        cfg = {**PILOT_CONFIG, "declared_sources": [{"kind": "pin", "refdes": "J1", "pin": "3", "reason": "host TX",
                                                      "depends_on": ["U1"]}]}
        rows = pilot_bom_rows()
        rows[1][6] = "DNP"  # U1 not fitted
        run = run_one("R-VAR-002", build_inputs(self.ws, d, rows, config=cfg))
        result = next(r for r in run.results if r.subject == "variant:BASE:net:UART_RX")
        self.assertEqual(result.outcome, Outcome.INDETERMINATE)
        self.assertIn("J1.3 declared source depends on U1", result.message)
        # Positive control: a genuinely independent, powered output on the same net still drives it.
        add_part(d, "U9", _pins(("1", "TX", "output"), ("2", "VDD", "power_in"), ("3", "GND", "power_in")))
        move_node(d, "U9.1", "UART_RX")
        move_node(d, "U9.2", "VIN")
        move_node(d, "U9.3", "GND")
        rows.append(["U9", "1", "X", "FP", "Y", "P", ""])
        run = run_one("R-VAR-002", build_inputs(self.ws, d, rows, config=cfg, tag="b"))
        self.assertTrue(run.subject_passed("variant:BASE:net:UART_RX"))

    def test_retired_key_gives_the_migration_pointer(self):
        with self.assertRaises(ConfigError) as ctx:
            config_from_dict({"external_sources": ["J1.3"]})
        self.assertEqual(str(ctx.exception),
                         'external_sources was replaced by declared_sources: tagged entries with a reason, for '
                         'example {"kind": "pin", "refdes": "J1", "pin": "3", "reason": "UART RX from host"}')

    def test_ambiguous_power_regulator_dnp_or_unknown_is_not_a_pass(self):
        for cell in ("DNP", "maybe"):
            d = pilot_design()
            component(d, "U1")["pins"][2]["type"] = "power"  # as Altium exports VOUT
            rows = pilot_bom_rows()
            rows[1][6] = cell
            run = run_one("R-VAR-002", build_inputs(self.ws, d, rows, tag=cell))
            self.assertIn("variant:BASE:net:RESET_N", indeterminate_subjects(run), cell)  # 3V3 -> R1 -> RESET_N
            self.assertFalse(run.subject_passed("variant:BASE:net:RESET_N"), cell)

    def test_declared_alternative_rail_source_keeps_the_rail(self):
        d = pilot_design()
        component(d, "U1")["pins"][2]["type"] = "power"
        add_part(d, "U9", _pins(("1", "VOUT", "power"), ("2", "VIN", "power"), ("3", "GND", "power")))
        move_node(d, "U9.1", "+3V3")
        move_node(d, "U9.2", "VIN")
        move_node(d, "U9.3", "GND")
        rows = pilot_bom_rows() + [["U9", "1", "X", "FP", "Y", "P", ""]]
        rows[1][6] = "DNP"
        cfg = {**PILOT_CONFIG, "supply_nets": [*PILOT_CONFIG["supply_nets"][:2],
                                               {"net": "+3V3", "sources": ["U1", "U9"], "reason": "LDO U1 or U9"}]}
        run = run_one("R-VAR-002", build_inputs(self.ws, d, rows, config=cfg))
        self.assertTrue(run.subject_passed("variant:BASE:net:RESET_N"))

    def test_exported_power_net_with_no_declared_supply_is_never_assumed(self):
        d = pilot_design()
        component(d, "U1")["pins"][2]["type"] = "power"
        cfg = {**PILOT_CONFIG, "supply_nets": PILOT_CONFIG["supply_nets"][:2]}  # +3V3 not declared
        inputs = build_inputs(self.ws, d, config=cfg)
        result = next(r for r in run_one("R-CONN-002", inputs).results if r.subject == "net:RESET_N")
        self.assertEqual(result.outcome, Outcome.INDETERMINATE)  # exported as a power net is not "powered"
        self.assertIn("how +3V3 is powered is not declared", result.message)
        self.assertFalse(run_one("R-VAR-002", inputs).subject_passed("variant:BASE:net:RESET_N"))

    def test_passive_pin_that_may_be_a_supply_input_makes_inference_incomplete(self):
        d, cfg = self._vin_undeclared({"net": "+3V3", "sources": ["U1"], "reason": "LDO U1 output"})
        component(d, "U1")["pins"][0]["type"] = "passive"  # VIN pin typed passive; ground is still recognised
        inputs = build_inputs(self.ws, d, config=cfg)
        result = next(r for r in run_one("R-CONN-002", inputs).results if r.subject == "net:RESET_N")
        self.assertEqual(result.outcome, Outcome.INDETERMINATE)
        self.assertIn("passive pin U1.1 is on VIN", result.message)
        self.assertFalse(run_one("R-VAR-002", inputs).subject_passed("variant:BASE:net:RESET_N"))
        # Positive control 1: complete requirements stated explicitly.
        d, cfg = self._vin_undeclared({"net": "+3V3", "sources": ["U1"], "supplied_from": ["GND"],
                                       "reason": "LDO U1; input confirmed separately"})
        component(d, "U1")["pins"][0]["type"] = "passive"
        self.assertTrue(run_one("R-VAR-002", build_inputs(self.ws, d, config=cfg, tag="b"))
                        .subject_passed("variant:BASE:net:RESET_N"))
        # Positive control 2: the passive pin sits on a declared rail, so it is an identified input.
        d = pilot_design()
        component(d, "U1")["pins"][0]["type"] = "passive"
        self.assertTrue(run_one("R-VAR-002", build_inputs(self.ws, d, tag="c")).subject_passed("variant:BASE:net:RESET_N"))

    def test_regulator_with_a_passive_feedback_pin_needs_stated_requirements(self):
        d = pilot_design()
        component(d, "U1")["pins"].append({"number": "5", "name": "FB", "type": "passive"})
        add_net(d, "FB", "U1.5")
        result = next(r for r in run_one("R-CONN-002", build_inputs(self.ws, d)).results if r.subject == "net:RESET_N")
        self.assertIn("passive pin U1.5 is on FB", result.message)
        cfg = {**PILOT_CONFIG, "supply_nets": [*PILOT_CONFIG["supply_nets"][:2],
                                               {"net": "+3V3", "sources": ["U1"], "supplied_from": ["VIN", "GND"],
                                                "reason": "LDO U1; FB is a feedback pin"}]}
        self.assertEqual(run_one("R-CONN-002", build_inputs(self.ws, d, config=cfg, tag="b")).outcome, Outcome.PASS)

    def test_lapsed_net_declaration_needs_a_separately_declared_source(self):
        d = pilot_design()
        component(d, "J1")["pins"][2]["type"] = "output"
        net_decl = {"kind": "net", "net": "UART_RX", "reason": "driven while U1 runs", "depends_on": ["U1"]}
        rows = pilot_bom_rows()
        rows[1][6] = "DNP"  # U1 not fitted
        run = run_one("R-VAR-002", build_inputs(self.ws, d, rows, config={**PILOT_CONFIG, "declared_sources": [net_decl]}))
        result = next(r for r in run.results if r.subject == "variant:BASE:net:UART_RX")
        self.assertEqual(result.outcome, Outcome.INDETERMINATE)  # the same J1.3 output must not bring it back
        self.assertIn("only a separately declared pin source", result.message)
        # Negative control: another powered output on the net is not, by itself, proof of independence.
        add_part(d, "U9", _pins(("1", "TX", "output"), ("2", "VDD", "power_in"), ("3", "GND", "power_in")))
        move_node(d, "U9.1", "UART_RX")
        move_node(d, "U9.2", "VIN")
        move_node(d, "U9.3", "GND")
        rows.append(["U9", "1", "X", "FP", "Y", "P", ""])
        run = run_one("R-VAR-002", build_inputs(self.ws, d, rows, config={**PILOT_CONFIG, "declared_sources": [net_decl]},
                                                tag="b"))
        self.assertIn("variant:BASE:net:UART_RX", indeterminate_subjects(run))
        # Positive control: the engineer declares that pin as an independent source.
        pin_decl = {"kind": "pin", "refdes": "U9", "pin": "1", "reason": "debug UART, always driven"}
        cfg = {**PILOT_CONFIG, "declared_sources": [net_decl, pin_decl]}
        run = run_one("R-VAR-002", build_inputs(self.ws, d, rows, config=cfg, tag="c"))
        self.assertTrue(run.subject_passed("variant:BASE:net:UART_RX"))

    def _buffer(self, u1_cell: str, supply_net: str = "+3V3"):
        """U9, a buffer powered from ``supply_net``, drives an input on U3."""
        d = pilot_design()
        add_part(d, "U9", _pins(("1", "VDD", "power_in"), ("2", "GND", "power_in"), ("3", "Y", "output")))
        component(d, "U3")["pins"].append({"number": "6", "name": "EN", "type": "input"})
        move_node(d, "U9.1", supply_net)
        move_node(d, "U9.2", "GND")
        add_net(d, "BUF_OUT", "U9.3", "U3.6")
        rows = pilot_bom_rows() + [["U9", "1", "X", "FP", "Y", "P", ""]]
        rows[1][6] = u1_cell
        return d, rows

    def test_output_pin_drives_only_while_its_part_is_powered(self):
        subject = "variant:BASE:net:BUF_OUT"
        d, rows = self._buffer("")
        self.assertTrue(run_one("R-VAR-002", build_inputs(self.ws, d, rows)).subject_passed(subject))
        d, rows = self._buffer("DNP")  # the regulator feeding the buffer is not fitted
        result = next(r for r in run_one("R-VAR-002", build_inputs(self.ws, d, rows, tag="b")).results if r.subject == subject)
        self.assertEqual(result.outcome, Outcome.INDETERMINATE)
        self.assertIn("its supply +3V3 is not available", result.message)
        d, rows = self._buffer("maybe")  # unknown fitting two steps upstream is named
        result = next(r for r in run_one("R-VAR-002", build_inputs(self.ws, d, rows, tag="c")).results if r.subject == subject)
        self.assertEqual(result.context["depends_on"], ["U1"])
        d, rows = self._buffer("", supply_net="VAUX")  # supply pin on a net nobody declared
        result = next(r for r in run_one("R-CONN-002", build_inputs(self.ws, d, rows, tag="d")).results
                      if r.subject == "net:BUF_OUT")
        self.assertIn("supply pin U9.1 is on VAUX, which is not a declared supply net", result.message)

    def test_driver_with_no_listed_supply_pin_is_not_established(self):
        d = pilot_design()
        add_part(d, "U9", _pins(("1", "Y", "output")))  # no supply pin in the export (hidden, or typed passive)
        component(d, "U3")["pins"].append({"number": "6", "name": "EN", "type": "input"})
        add_net(d, "OSC", "U9.1", "U3.6")
        result = next(r for r in run_one("R-CONN-002", build_inputs(self.ws, d)).results if r.subject == "net:OSC")
        self.assertEqual(result.outcome, Outcome.INDETERMINATE)
        self.assertIn("no supply pin is listed for U9", result.message)
        cfg = {**PILOT_CONFIG, "declared_sources": PILOT_CONFIG["declared_sources"]
               + [{"kind": "pin", "refdes": "U9", "pin": "1", "reason": "oscillator, powered from +3V3",
                   "depends_on": ["U1"]}]}
        self.assertEqual(run_one("R-CONN-002", build_inputs(self.ws, d, config=cfg, tag="b")).outcome, Outcome.PASS)

    def test_external_supply_limited_to_other_variants(self):
        cfg = {**PILOT_CONFIG, "supply_nets": [{"net": "VIN", "external": True, "variants": ["ALT"], "reason": "x"},
                                               *PILOT_CONFIG["supply_nets"][1:]]}
        run = run_one("R-VAR-002", build_inputs(self.ws, config=cfg))
        self.assertIn("variant:BASE:net:/pwr/EN", indeterminate_subjects(run))  # R6 pulls EN to VIN; R5 is DNP

    def test_declared_net_keeps_its_fitting_dependency(self):
        d = pilot_design()
        component(d, "U2")["pins"].append({"number": "11", "type": "input"})
        component(d, "U3")["pins"].append({"number": "6", "type": "input"})
        add_net(d, "EXT.SIG", "U2.11", "U3.6")
        cfg = {**PILOT_CONFIG, "declared_sources": PILOT_CONFIG["declared_sources"]
               + [{"kind": "net", "net": "EXT.SIG", "reason": "driven by buffer U3", "depends_on": ["U3"]}]}
        rows = pilot_bom_rows()
        rows[3][6] = "DNP"
        run = run_one("R-VAR-002", build_inputs(self.ws, d, rows, config=cfg))
        self.assertIn("variant:BASE:net:EXT.SIG", indeterminate_subjects(run))

    def test_declared_supply_loses_standing_when_its_regulator_is_dnp(self):
        rows = pilot_bom_rows()
        rows[1][6] = "DNP"  # U1, the +3V3 regulator, not fitted in this variant
        run = run_one("R-VAR-002", build_inputs(self.ws, bom_rows=rows))
        self.assertIn("variant:BASE:net:RESET_N", indeterminate_subjects(run))  # pulled to +3V3 through R1

    def _chain(self, r1_cell: str, extra_pullup: bool = False):
        d = pilot_design()
        add_part(d, "R9", passive2())
        move_node(d, "R1.2", "MID")
        move_node(d, "R9.1", "MID")
        move_node(d, "R9.2", "RESET_N")
        rows = [r for r in pilot_bom_rows() if r[0] != "R1, R4"]
        rows += [["R1", "1", "10k", "R_0402", "Y", "P", r1_cell], ["R4", "1", "10k", "R_0402", "Y", "P", ""],
                 ["R9", "1", "X", "FP", "Y", "P", ""]]
        if extra_pullup:
            add_part(d, "R10", passive2())
            move_node(d, "R10.1", "+3V3")
            move_node(d, "R10.2", "RESET_N")
            rows.append(["R10", "1", "X", "FP", "Y", "P", ""])
        return d, rows

    def test_unknown_fitting_upstream_makes_the_input_indeterminate(self):
        d, rows = self._chain("maybe")  # 3V3 -> R1 (unknown) -> MID -> R9 -> RESET_N
        run = run_one("R-VAR-002", build_inputs(self.ws, d, rows))
        self.assertIn("variant:BASE:net:RESET_N", indeterminate_subjects(run))
        self.assertFalse(run.subject_passed("variant:BASE:net:RESET_N"))
        result = next(r for r in run.results if r.subject == "variant:BASE:net:RESET_N")
        self.assertEqual(result.context["depends_on"], ["R1"])

    def test_independent_confirmed_path_still_passes(self):
        d, rows = self._chain("maybe", extra_pullup=True)  # R10 pulls RESET_N to 3V3 directly
        run = run_one("R-VAR-002", build_inputs(self.ws, d, rows))
        self.assertTrue(run.subject_passed("variant:BASE:net:RESET_N"))

    def test_declared_capability_must_be_backed_by_data(self):
        d = pilot_design()
        component(d, "U2")["pins"][2].pop("type")
        with self.assertRaises(DesignSchemaError) as ctx:
            design_from_dict(d)
        self.assertIn("pin_electrical_types is declared present but these pins have no type: U2.3", str(ctx.exception))


# --------------------------------------------------------------------------- missing data, fitting, values (A-27, A-29, A-35)


class MissingData(Base):
    def test_value_missing_on_both_sides_is_indeterminate(self):
        d = pilot_design()
        component(d, "R2").pop("value")
        component(d, "R3").pop("value")
        rows = pilot_bom_rows()
        rows[5][2] = ""
        run = run_one("R-BOM-003", build_inputs(self.ws, d, rows))
        self.assertEqual(indeterminate_subjects(run), {"variant:BASE:refdes:R2", "variant:BASE:refdes:R3"})
        self.assertFalse(run.subject_passed("variant:BASE:refdes:R2"))

    def test_declared_no_value_prefix_is_skipped_not_passed(self):
        d = pilot_design()
        component(d, "J1").pop("value")
        rows = pilot_bom_rows()
        rows[0][2] = ""
        run = run_one("R-BOM-003", build_inputs(self.ws, d, rows, config={**PILOT_CONFIG, "no_value_prefixes": ["J"]}))
        self.assertEqual(run.outcome, Outcome.PASS)
        self.assertFalse(run.subject_passed("variant:BASE:refdes:J1"))

    def test_mismatch_then_both_values_missing_keeps_the_finding_open(self):
        rows = pilot_bom_rows()
        rows[5][2] = "1k"
        reg = Register("PILOT-1")
        reg.apply_runs(run_rules(build_inputs(self.ws, bom_rows=rows), RULES_1A), "r1", "t1")
        d = pilot_design()
        component(d, "R2").pop("value")
        component(d, "R3").pop("value")
        rows[5][2] = ""
        reg.apply_runs(run_rules(build_inputs(self.ws, d, rows, tag="2"), RULES_1A), "r2", "t2")
        bom3 = [f for f in reg.findings.values() if f.rule_id == "R-BOM-003"]
        self.assertTrue(bom3 and all(f.is_open for f in bom3))

    def test_truncated_row_leaves_fitting_unknown(self):
        rows = pilot_bom_rows()
        rows[7] = rows[7][:-1]  # R6 row loses its DNP cell
        inputs = build_inputs(self.ws, bom_rows=rows)
        bom = inputs.boms[0]
        self.assertIsNone(bom.dnp_state()["R6"])
        self.assertTrue(any("missing cells are unknown" in msg for _, msg in bom.issues))
        self.assertEqual(indeterminate_subjects(run_one("R-VAR-003", inputs)), {"variant:BASE:group:EN_SOURCE"})

    def test_conflicting_fitting_columns_and_duplicate_lines(self):
        path = self.ws.write_csv("both.csv", ["Designator", "DNP", "Fitted"], [["R5", "DNP", "Yes"], ["R6", "", "Yes"]])
        bom = load_bom_csv(path, "BASE")
        self.assertEqual(bom.dnp_state(), {"R5": None, "R6": False})
        self.assertTrue(any("disagree" in msg for _, msg in bom.issues))
        path = self.ws.write_csv("dup.csv", ["Designator", "DNP"], [["R5", "DNP"], ["R5", ""]])
        self.assertIsNone(load_bom_csv(path, "BASE").dnp_state()["R5"])

    def test_value_rule_reads_letter_point_notation_only_on_passives(self):
        d = pilot_design()
        component(d, "U3")["value"] = "4N25"   # an optocoupler part name on an IC
        component(d, "C3")["value"] = "4n7"    # 4.7 nF on a capacitor
        component(d, "C4")["value"] = "4n7"
        rows = pilot_bom_rows()
        rows[3][2] = "4.25nF"                  # U3: a numeric value that "4N25" must not match
        rows[9][2] = "4.7nF"                   # C3, C4: the same value written with a decimal point
        run = run_one("R-BOM-003", build_inputs(self.ws, d, rows))
        self.assertEqual(failed_subjects(run), {"variant:BASE:refdes:U3"})
        self.assertTrue(run.subject_passed("variant:BASE:refdes:C3"))
        self.assertTrue(run.subject_passed("variant:BASE:refdes:R2"))  # 4k7 against 4.7k in the fixture
        rows[3][2] = "4N25"
        self.assertTrue(run_one("R-BOM-003", build_inputs(self.ws, d, rows, tag="b")).subject_passed("variant:BASE:refdes:U3"))

    def test_duplicate_designator_makes_attribute_rules_indeterminate(self):
        rows = pilot_bom_rows() + [["R6", "1", "10k", "R_0402", "Yageo", "RC0402-10K", ""]]
        run = run_one("R-BOM-003", build_inputs(self.ws, bom_rows=rows))
        self.assertIn("variant:BASE:refdes:R6", indeterminate_subjects(run))


class Values(unittest.TestCase):
    def test_equivalent_forms(self):
        for a, b in (("4k7", "4.7k"), ("4.7 kΩ", "4700"), ("100nF", "0.1uF"), ("2R2", "2.2"), ("0R", "0"),
                     ("100nF 50V X7R", "100n"), ("100n/50V", "100nF 50V"), ("1nF C0G", "1n NP0"),
                     ("10k 1/4W", "10k 0.25W"), ("10 kΩ", "10k")):
            self.assertTrue(values_match(a, b, letter_point=True), (a, b))

    def test_differences(self):
        for a, b in (("10 F", "10 H"), ("10uF", "10uH"), ("1N4148", "1N4007"), ("100nF 50V X7R", "100nF 16V"),
                     ("10k 1%", "10k 5%"), ("1nF C0G", "1nF X7R"), ("10k", "1k"), ("100nF 50 V", "100nF 16 V")):
            self.assertFalse(values_match(a, b), (a, b))
        self.assertIn("voltage", compare_values("100nF 50V", "100nF 16V").reason)
        self.assertIsNone(values_match(None, "10k"))

    def test_capital_prefixes_lowercase_units_and_part_numbers(self):
        for a, b in (("100NF", "0.1uF"), ("10UF", "10uF"), ("22PF", "22p"), ("10uf", "10UF"), ("100nF 50v", "100n 50V"),
                     ("10k 1/4w", "10k 0.25W"), ("4k99", "4.99k"), ("10MHZ", "10MHz")):
            self.assertTrue(values_match(a, b, letter_point=True), (a, b))
        for name in ("1N4148", "1n4148", "2N7002", "1N914"):
            self.assertIsNone(parse_value(name, letter_point=True).number, name)  # part names, not 1.4148 nF
        self.assertFalse(values_match("1N4148", "1N4007"))
        self.assertFalse(values_match("10m", "10M"))  # milli and mega differ only by case

    def test_part_name_never_matches_a_numeric_value(self):
        # Without knowing the part is a passive, a letter between digits is a name, not a decimal point.
        self.assertFalse(values_match("4N25", "4.25nF"))
        self.assertEqual(compare_values("4N25", "4.25nF").compared, ())
        self.assertTrue(values_match("4N25", "4N25"))
        self.assertFalse(values_match("4N25", "4N35"))
        self.assertFalse(values_match("4k7", "4.7k"))  # same rule: needs the passive context
        # With the context, the notation is a number.
        self.assertTrue(values_match("4n7", "4.7nF", letter_point=True))
        self.assertTrue(values_match("4k7", "4.7k", letter_point=True))
        # Plain forms never needed the context.
        for a, b in (("100nF", "0.1uF"), ("10k", "10000"), ("3.3V", "3.3 V")):
            self.assertTrue(values_match(a, b), (a, b))

    def test_ambiguous_and_one_sided_attributes_are_never_silent(self):
        ambiguous = compare_values("100nF 50V 16V", "100nF 50V", ("netlist", "BOM"))
        self.assertIsNone(ambiguous.match)
        self.assertIn("netlist states more than one voltage", ambiguous.reason)
        one_sided = compare_values("100nF", "100nF 50V AEC-Q200", ("netlist", "BOM"))
        self.assertTrue(one_sided.match)
        self.assertEqual(one_sided.uncompared_aspects, ("voltage", "text"))
        self.assertIn("voltage (stated in BOM only)", one_sided.reason)
        self.assertIn("'AEC-Q200'", one_sided.reason)


# --------------------------------------------------------------------------- findings lifecycle and waivers (A-16, A-30, A-32)


class Lifecycle_(Base):
    def _runs(self, design=None, bom_rows=None, tag="", report_rows="auto", config=None):
        return run_rules(build_inputs(self.ws, design, bom_rows, config, report_rows, tag=tag), RULES_1A)

    def test_fix_closes_only_when_the_same_check_passes_on_the_subject(self):
        bad = pilot_design()
        move_node(bad, "R1.2", "RST_N")
        reg = Register("PILOT-1")
        update = reg.apply_runs(self._runs(bad), "r1", "t1")
        conn = {f.subject: f for f in reg.findings.values() if f.rule_id == "R-CONN-001"}
        self.assertEqual(set(conn), {"net:RESET_N", "net:RST_N"})
        self.assertEqual(len(update.opened), len(reg.findings))

        runs = self._runs(tag="2")  # corrected design
        reg.apply_runs(runs, "r2", "t2")
        self.assertEqual(conn["net:RESET_N"].lifecycle, Lifecycle.VERIFIED_CLOSED)
        self.assertTrue(conn["net:RST_N"].is_open)  # subject vanished: not verified
        self.assertIn("did not examine", conn["net:RST_N"].not_reverified)
        self.assertEqual(decide_label(runs, reg, True).label, Label.FAILED)

        reg.close_by_determination(conn["net:RST_N"].finding_id, "A. Engineer", "label merged into RESET_N", "t3", "ECO-1")
        self.assertEqual(decide_label(runs, reg, True).label, Label.PASSED)

    def test_finding_stays_open_when_its_rule_cannot_run(self):
        bad = pilot_design()
        component(bad, "U2")["pins"].append({"number": "11", "type": "input"})
        component(bad, "U3")["pins"].append({"number": "6", "type": "input"})
        add_net(bad, "INT", "U2.11", "U3.6")
        reg = Register("PILOT-1")
        reg.apply_runs(self._runs(bad), "r1", "t1")
        (f,) = [f for f in reg.findings.values() if f.rule_id == "R-CONN-002"]
        bad["capabilities"]["pin_electrical_types"]["present"] = False
        reg.apply_runs(self._runs(bad, tag="2"), "r2", "t2")
        self.assertTrue(f.is_open)
        self.assertIn("unsupported", f.not_reverified)

    def test_waiver_survives_identical_rerun_and_dies_when_facts_change(self):
        rows = pilot_bom_rows()
        rows[1][4] = ""  # U1: MPN without manufacturer (LOW)
        reg = Register("PILOT-1")
        runs = self._runs(bom_rows=rows)
        reg.apply_runs(runs, "r1", "t1")
        (f,) = reg.findings.values()
        with self.assertRaises(RegisterError):
            reg.decide(f.finding_id, Disposition.ACCEPT, "A. Engineer", "", "t2")  # rationale required
        reg.decide(f.finding_id, Disposition.ACCEPT, "A. Engineer", "single-source TI part", "t2", "email 2026-11-20")
        runs = self._runs(bom_rows=rows, tag="2")
        reg.apply_runs(runs, "r2", "t3")
        self.assertTrue(f.is_waived)
        self.assertEqual(f.decision.reference, "email 2026-11-20")
        self.assertEqual(decide_label(runs, reg, True).label, Label.PASSED_WITH_ACCEPTED)

        rows[1][5] = "TLV1117-ALT"
        runs = self._runs(bom_rows=rows, tag="3")
        update = reg.apply_runs(runs, "r3", "t4")
        self.assertEqual(update.waivers_invalidated, [f.finding_id])
        self.assertEqual(f.lifecycle, Lifecycle.REOPENED)
        self.assertEqual(decide_label(runs, reg, True).label, Label.FAILED)

    def test_naming_waiver_dies_when_net_membership_changes(self):
        d = pilot_design()
        move_node(d, "U3.1", "+3.3V", kind="power")
        reg = Register("PILOT-1")
        reg.apply_runs(self._runs(d), "r1", "t1")
        (f,) = [f for f in reg.findings.values() if f.rule_id == "R-NAME-001"]
        reg.decide(f.finding_id, Disposition.FALSE_POSITIVE, "A. Engineer", "separate sensor rail", "t2")
        move_node(d, "C4.1", "+3.3V")  # another pin moves onto the suspect rail
        update = reg.apply_runs(self._runs(d, tag="2"), "r2", "t3")
        self.assertIn(f.finding_id, update.waivers_invalidated)

    def test_waiver_dies_when_the_rule_configuration_changes(self):
        d = pilot_design()
        move_node(d, "U3.1", "+3.3V", kind="power")
        reg = Register("PILOT-1")
        reg.apply_runs(self._runs(d), "r1", "t1")
        (f,) = [f for f in reg.findings.values() if f.rule_id == "R-NAME-001"]
        reg.decide(f.finding_id, Disposition.ACCEPT, "A. Engineer", "kept apart on purpose", "t2")
        cfg = {**PILOT_CONFIG, "net_name_allowlist": [{"nets": ["VIN", "GND"], "reason": "unrelated pair",
                                                       "approved_by": "A. Engineer"}]}
        update = reg.apply_runs(self._runs(d, tag="2", config=cfg), "r2", "t3")
        self.assertIn(f.finding_id, update.waivers_invalidated)

    def test_allow_list_entry_exempts_but_never_closes(self):
        d = pilot_design()
        move_node(d, "U3.1", "+3.3V", kind="power")
        allow = {**PILOT_CONFIG, "net_name_allowlist": [{"nets": ["+3.3V", "+3V3"], "reason": "separate sensor rail",
                                                         "approved_by": "A. Engineer"}]}
        reg = Register("PILOT-1")
        reg.apply_runs(self._runs(d), "r1", "t1")
        (f,) = [f for f in reg.findings.values() if f.rule_id == "R-NAME-001"]
        runs = self._runs(d, tag="2", config=allow)
        update = reg.apply_runs(runs, "r2", "t2")
        name_run = next(r for r in runs if r.rule_id == "R-NAME-001")
        self.assertTrue(f.is_open)
        self.assertNotIn(f.finding_id, update.closed)
        self.assertIn("exempted by net_name_allowlist", f.not_reverified)
        self.assertEqual([n.subject for n in name_run.exemptions], ["netpair:+3.3V <> +3V3"])
        self.assertIn("approved by A. Engineer", name_run.exemptions[0].message)
        self.assertFalse(name_run.subject_passed("netpair:+3.3V <> +3V3"))
        # On a first run the exemption raises no finding, but it is still listed.
        fresh = Register("PILOT-1")
        fresh.apply_runs(runs, "r1", "t1")
        self.assertFalse([x for x in fresh.findings.values() if x.rule_id == "R-NAME-001"])
        self.assertEqual(name_run.outcome, Outcome.PASS)

    def test_variant_finding_stays_open_when_the_net_goes_undriven_everywhere(self):
        rows = [r for r in pilot_bom_rows() if r[0] != "R1, R4"]
        rows += [["R1", "1", "10k", "R_0402", "Y", "P", "DNP"], ["R4", "1", "10k", "R_0402", "Y", "P", ""]]
        reg = Register("PILOT-1")
        reg.apply_runs(self._runs(bom_rows=rows), "r1", "t1")
        (f,) = [f for f in reg.findings.values() if f.rule_id == "R-VAR-002"]
        d = pilot_design()  # the pull-up is deleted from the schematic instead of being fitted
        d["components"] = [c for c in d["components"] if c["refdes"] != "R1"]
        for net in d["nets"]:
            net["nodes"] = [n for n in net["nodes"] if n["refdes"] != "R1"]
        runs = self._runs(d, [r for r in rows if r[0] != "R1"], tag="2")
        update = reg.apply_runs(runs, "r2", "t2")
        self.assertTrue(f.is_open)
        self.assertNotIn(f.finding_id, update.closed)
        self.assertIn("judged by R-CONN-002", f.not_reverified)
        self.assertEqual(failed_subjects(next(r for r in runs if r.rule_id == "R-CONN-002")), {"net:RESET_N"})

    def test_waivers_survive_an_unrelated_bom_row_and_a_moved_file(self):
        rows = [r for r in pilot_bom_rows() if r[0] != "U3"]  # U3 missing from the BOM (cites the BOM file)
        rows[1][4] = ""                                       # U1 has no manufacturer (cites a BOM row)
        reg = Register("PILOT-1")
        reg.apply_runs(self._runs(bom_rows=rows), "r1", "t1")
        waived = [f for f in reg.findings.values() if f.rule_id in ("R-BOM-001", "R-BOM-006")]
        self.assertEqual(len(waived), 2)
        for f in waived:
            reg.decide(f.finding_id, Disposition.ACCEPT, "A. Engineer", "known", "t2")
        d = pilot_design()  # a new, correct capacitor goes in as the first BOM row; the file also moves
        add_part(d, "C9", passive2(), value="1uF", footprint="C_0402")
        move_node(d, "C9.1", "+3V3")
        move_node(d, "C9.2", "GND")
        moved = [["C9", "1", "1uF", "C_0402", "Murata", "GRM-1U", ""]] + rows
        update = reg.apply_runs(self._runs(d, moved, tag="_moved"), "r2", "t3")
        self.assertEqual(update.waivers_invalidated, [])
        self.assertTrue(all(f.is_waived for f in waived))

    def test_dropping_a_disagreeing_report_pin_does_not_close_the_net_finding(self):
        d = pilot_design()
        rows = [r if r[:2] != ["U3", "3"] else ["U3", "3", "SDA_X"] for r in connectivity_rows(d)]
        reg = Register("PILOT-1")
        reg.apply_runs(self._runs(d, report_rows=rows), "r1", "t1")
        (merge,) = [f for f in reg.findings.values() if f.subject == "net:I2C_SDA"]
        rows = [r for r in rows if r[:2] != ["U3", "3"]]
        update = reg.apply_runs(self._runs(d, report_rows=rows, tag="2"), "r2", "t2")
        self.assertTrue(merge.is_open)
        self.assertNotIn(merge.finding_id, update.closed)
        self.assertTrue(any(f.subject == "pin:U3.3" for f in reg.findings.values()))

    def test_one_sided_value_pass_is_visible_and_does_not_close_a_voltage_finding(self):
        d = pilot_design()
        component(d, "C3")["value"] = "100nF 50V"
        component(d, "C4")["value"] = "100nF 50V"
        rows = pilot_bom_rows()
        rows[9][2] = "100nF 16V"
        reg = Register("PILOT-1")
        reg.apply_runs(self._runs(d, rows), "r1", "t1")
        (f,) = [f for f in reg.findings.values() if f.subject == "variant:BASE:refdes:C3"]
        self.assertEqual(f.obligations, ["voltage"])
        rows[9][2] = "100nF"  # the BOM drops the voltage instead of fixing it
        runs = self._runs(d, rows, tag="2")
        update = reg.apply_runs(runs, "r2", "t2")
        bom3 = next(r for r in runs if r.rule_id == "R-BOM-003")
        self.assertEqual(bom3.uncompared("variant:BASE:refdes:C3"), {"voltage"})
        self.assertTrue(f.is_open)
        self.assertNotIn(f.finding_id, update.closed)
        self.assertIn("did not compare voltage", f.not_reverified)
        rows[9][2] = "100nF 50V"  # now actually fixed
        reg.apply_runs(self._runs(d, rows, tag="3"), "r3", "t3")
        self.assertEqual(f.lifecycle, Lifecycle.VERIFIED_CLOSED)

    def _c3(self, reg, netlist_value: str, bom_value: str, tag: str):
        d = pilot_design()
        component(d, "C3")["value"] = netlist_value
        component(d, "C4")["value"] = netlist_value
        rows = pilot_bom_rows()
        rows[9][2] = bom_value
        reg.apply_runs(self._runs(d, rows, tag=tag), tag, tag)
        return next(f for f in reg.findings.values() if f.subject == "variant:BASE:refdes:C3")

    def test_both_sides_dropping_the_voltage_does_not_close_the_finding(self):
        reg = Register("PILOT-1")
        f = self._c3(reg, "100nF 50V", "100nF 16V", "a")
        self._c3(reg, "100nF", "100nF", "b")
        self.assertTrue(f.is_open)
        self.assertIn("did not compare voltage", f.not_reverified)

    def test_a_later_mismatch_does_not_replace_the_voltage_obligation(self):
        reg = Register("PILOT-1")
        f = self._c3(reg, "100nF 50V", "100nF 16V", "a")
        self._c3(reg, "100nF 50V", "200nF", "b")
        self.assertEqual(f.obligations, ["voltage", "nominal"])
        self._c3(reg, "100nF 50V", "100nF", "c")  # nominal fixed, voltage now on one side only
        self.assertTrue(f.is_open)
        self.assertIn("did not compare voltage", f.not_reverified)
        self._c3(reg, "100nF 50V", "100nF 50V", "d")  # positive control: everything matches
        self.assertEqual(f.lifecycle, Lifecycle.VERIFIED_CLOSED)

    def test_obligations_survive_a_register_round_trip(self):
        reg = Register("PILOT-1")
        f = self._c3(reg, "100nF 50V", "100nF 16V", "a")
        self._c3(reg, "100nF 50V", "200nF", "b")
        path = self.ws.root / "obligations.json"
        reg.save(path)
        again = Register.load(path, "PILOT-1")
        self.assertEqual(again.get(f.finding_id).obligations, ["voltage", "nominal"])

    def test_conflicting_duplicate_report_row_keeps_both_nets_open(self):
        base = pilot_design()
        wrong = [r if r[:2] != ["U3", "3"] else ["U3", "3", "I2C_SCL"] for r in connectivity_rows(base)]
        for order, tag in ((lambda w: [["U3", "3", "I2C_SDA"]] + w, "a"), (lambda w: w + [["U3", "3", "I2C_SDA"]], "b")):
            reg = Register("PILOT-1")
            reg.apply_runs(self._runs(base, report_rows=wrong, tag=f"{tag}1"), "r1", "t1")
            (scl,) = [f for f in reg.findings.values() if f.subject == "reportnet:I2C_SCL"]
            runs = self._runs(base, report_rows=order(wrong), tag=f"{tag}2")
            update = reg.apply_runs(runs, "r2", "t2")
            val = next(r for r in runs if r.rule_id == "R-VAL-001")
            self.assertTrue(scl.is_open, tag)
            self.assertNotIn(scl.finding_id, update.closed)
            self.assertTrue({"reportnet:I2C_SCL", "reportnet:I2C_SDA", "pin:U3.3"} <= indeterminate_subjects(val), tag)

    def test_register_round_trip_and_design_guard(self):
        bad = pilot_design()
        move_node(bad, "R1.2", "RST_N")
        reg = Register("PILOT-1")
        reg.apply_runs(self._runs(bad), "r1", "t1")
        path = self.ws.root / "findings.json"
        reg.save(path)
        again = Register.load(path, "PILOT-1")
        self.assertEqual({k: v.to_dict() for k, v in again.findings.items()}, {k: v.to_dict() for k, v in reg.findings.items()})
        with self.assertRaises(RegisterError):
            Register.load(path, "OTHER-BOARD")
        path.write_text("{ not json", encoding="utf-8")
        with self.assertRaises(RegisterError):
            Register.load(path, "PILOT-1")


class ParserValidation(Base):
    def test_report_disagrees_with_parser(self):
        d = pilot_design()
        rows = [r if r[:2] != ["U3", "3"] else ["U3", "3", "SDA_X"] for r in connectivity_rows(d)]
        run = run_one("R-VAL-001", build_inputs(self.ws, d, report_rows=rows))
        self.assertEqual(failed_subjects(run), {"net:I2C_SDA"})

    def test_parser_split_a_net(self):
        d = pilot_design()
        report = connectivity_rows(d)
        move_node(d, "R1.2", "RESET_N_B")
        run = run_one("R-VAL-001", build_inputs(self.ws, d, report_rows=report))
        self.assertEqual(failed_subjects(run), {"reportnet:RESET_N"})

    def test_pin_missing_from_report_makes_its_net_indeterminate(self):
        d = pilot_design()
        rows = [r for r in connectivity_rows(d) if r[:2] != ["U2", "6"]]
        run = run_one("R-VAL-001", build_inputs(self.ws, d, report_rows=rows))
        self.assertEqual(failed_subjects(run), {"pin:U2.6"})
        self.assertIn("net:UART_RX", indeterminate_subjects(run))

    def test_pin_on_two_report_nets_is_indeterminate(self):
        d = pilot_design()
        rows = connectivity_rows(d) + [["U2", "6", "OTHER"]]
        run = run_one("R-VAL-001", build_inputs(self.ws, d, report_rows=rows))
        self.assertIn("pin:U2.6", indeterminate_subjects(run))
        self.assertIn("net:UART_RX", indeterminate_subjects(run))

    def test_missing_report_is_indeterminate_not_pass(self):
        runs = run_rules(build_inputs(self.ws, report_rows=None), RULES_1A)
        val = next(r for r in runs if r.rule_id == "R-VAL-001")
        self.assertEqual(val.outcome, Outcome.INDETERMINATE)
        reg = Register("PILOT-1")
        reg.apply_runs(runs, "r1", "t1")
        self.assertEqual(decide_label(runs, reg, True).label, Label.INCOMPLETE)


class CapabilityGating(Base):
    def test_missing_capability_makes_rules_unsupported(self):
        d = pilot_design()
        d["capabilities"]["pin_electrical_types"] = {"present": False, "note": "export carries no pin types"}
        runs = {r.rule_id: r for r in run_rules(build_inputs(self.ws, d), RULES_1A)}
        self.assertEqual(runs["R-CONN-002"].outcome, Outcome.UNSUPPORTED)
        self.assertEqual(runs["R-VAR-002"].outcome, Outcome.UNSUPPORTED)
        self.assertIn("export carries no pin types", runs["R-CONN-002"].reason)
        self.assertEqual(runs["R-CONN-001"].outcome, Outcome.PASS)

    def test_option_groups_must_be_declared(self):
        run = run_one("R-VAR-003", build_inputs(self.ws, config={k: v for k, v in PILOT_CONFIG.items() if k != "option_groups"}))
        self.assertEqual(run.outcome, Outcome.INDETERMINATE)
        run = run_one("R-VAR-003", build_inputs(self.ws, config={**PILOT_CONFIG, "option_groups": []}, tag="b"))
        self.assertEqual(run.outcome, Outcome.NOT_APPLICABLE)

    def test_bom_without_dnp_column_is_indeterminate(self):
        path = self.ws.write_csv("nodnp.csv", BOM_HEADER[:-1], [r[:-1] for r in pilot_bom_rows()])
        inputs = ReviewInputs(design_from_dict(pilot_design()), (load_bom_csv(path, "BASE"),), None, config_from_dict(PILOT_CONFIG))
        self.assertEqual(run_one("R-VAR-001", inputs).outcome, Outcome.INDETERMINATE)
        self.assertEqual(run_one("R-BOM-005", inputs).outcome, Outcome.INDETERMINATE)

    def test_two_boms_need_an_explicit_schematic_dnp_variant(self):
        cfg = config_from_dict(PILOT_CONFIG)
        a = load_bom_csv(self.ws.write_csv("a.csv", BOM_HEADER, pilot_bom_rows()), "BASE")
        rows = pilot_bom_rows()
        rows[6][6], rows[7][6] = "", "DNP"
        b = load_bom_csv(self.ws.write_csv("b.csv", BOM_HEADER, rows), "ALT")
        design = design_from_dict(pilot_design())
        forward = run_one("R-BOM-005", ReviewInputs(design, (a, b), None, cfg))
        reverse = run_one("R-BOM-005", ReviewInputs(design, (b, a), None, cfg))
        self.assertEqual(forward.outcome, Outcome.INDETERMINATE)
        self.assertEqual(forward.to_dict(), reverse.to_dict())
        named = config_from_dict({**PILOT_CONFIG, "schematic_dnp_variant": "BASE"})
        self.assertEqual(run_one("R-BOM-005", ReviewInputs(design, (b, a), None, named)).outcome, Outcome.PASS)

    def test_variants_only_authority_needs_an_approver(self):
        with self.assertRaises(ConfigError):
            config_from_dict({"schematic_dnp_authority": "variants_only"})
        run = run_one("R-BOM-005", build_inputs(self.ws, config=ALTIUM_CONFIG))
        self.assertEqual(run.outcome, Outcome.NOT_APPLICABLE)
        self.assertIn("A. Engineer", run.reason)


class EvidenceContract(Base):
    def _broken(self, kinds, evidence):
        class Broken(Rule):
            rule_id, version, title, description = "R-TEST-001", "0", "broken", "broken"
            severity = Severity.LOW
            evidence_kinds = frozenset(kinds)

            def evaluate(self, inputs):
                ev = RuleEvaluation()
                ev.fail("net:X", "broken", Severity.LOW, evidence(inputs))
                return ev

        return Broken()

    def test_fail_without_evidence_is_a_rule_bug(self):
        with self.assertRaises(RuleContractError):
            evaluate_rule(self._broken({EvidenceKind.NETLIST}, lambda i: []), build_inputs(self.ws))

    def test_fail_with_undeclared_evidence_kind_is_a_rule_bug(self):
        rule = self._broken({EvidenceKind.NETLIST}, lambda i: [bom_file_evidence(i.boms[0], "wrong kind")])
        with self.assertRaises(RuleContractError):
            evaluate_rule(rule, build_inputs(self.ws))


# --------------------------------------------------------------------------- helpers


class Helpers(unittest.TestCase):
    def test_net_name_normalisation(self):
        self.assertEqual(normalize_net_leaf("+3.3V"), normalize_net_leaf("3V3"))
        self.assertEqual(normalize_net_leaf("3P3V"), "3V3")
        self.assertNotEqual(normalize_net_leaf("VIN+"), normalize_net_leaf("VIN-"))
        self.assertNotEqual(normalize_net_leaf("USB_DP"), normalize_net_leaf("USB_DN"))
        self.assertNotEqual(normalize_net_leaf("-5V"), normalize_net_leaf("+5V"))
        self.assertEqual(normalize_net_leaf("+5V"), normalize_net_leaf("5V"))

    def test_digit_insertion_ignores_bus_members_and_suffixes(self):
        self.assertTrue(_digit_inserted_mid("I2CSDA", "I2C1SDA"))
        self.assertFalse(_digit_inserted_mid("ADDR1", "ADDR11"))
        self.assertFalse(_digit_inserted_mid("RESET", "RESETN"))
        self.assertFalse(_digit_inserted_mid("DATA1N", "DATA11N"))
        self.assertTrue(_digit_inserted_mid("SPICS", "SPI2CS"))
        self.assertFalse(_digit_inserted_mid("D0", "D10"))

    def test_footprints(self):
        self.assertTrue(footprints_match("Resistor_SMD:R_0402", "R_0402"))
        self.assertTrue(footprints_match("r_0402", "R_0402 "))
        self.assertFalse(footprints_match("R_0402", "R_0603"))

    def test_designator_expansion(self):
        refs, issues = expand_refdes("C1-C3, C7;R2 r4")
        self.assertEqual(refs, ["C1", "C2", "C3", "C7", "R2", "R4"])
        self.assertEqual(issues, [])
        refs, issues = expand_refdes("C1-R3")
        self.assertEqual(refs, ["C1-R3"])
        self.assertTrue(issues)

    def test_dnp_cells(self):
        self.assertTrue(parse_dnp("DNP", inverted=False))
        self.assertFalse(parse_dnp("", inverted=False))
        self.assertTrue(parse_dnp("No", inverted=True))
        self.assertFalse(parse_dnp("Yes", inverted=True))
        self.assertIsNone(parse_dnp("", inverted=True))
        self.assertIsNone(parse_dnp("maybe", inverted=False))


class Naming(Base):
    def test_bipolar_rails_are_not_a_collision(self):
        d = pilot_design()
        add_part(d, "U9", _pins(("1", "VP", "power_in"), ("2", "VN", "power_in")))
        add_net(d, "+5V", "U9.1")
        add_net(d, "-5V", "U9.2")
        self.assertEqual(run_one("R-NAME-001", build_inputs(self.ws, d)).failures, ())

    def test_slash_names_are_global_without_hierarchy(self):
        d = pilot_design()
        d["capabilities"]["hierarchy"]["present"] = False
        add_part(d, "U9", _pins(("1", "EN", "input")))
        add_net(d, "/mcu/EN", "U9.1")
        run = run_one("R-NAME-001", build_inputs(self.ws, d))
        self.assertEqual(run.failures, ())  # '/pwr/EN' and '/mcu/EN' are different global names


class BomLoading(Base):
    def test_title_rows_semicolons_cp1252_and_fitted_column(self):
        path = self.ws.root / "odd.csv"
        text = "Project PILOT-1 BOM;;;\nRev B;;;\nRef Des;Qty;Comment;Fitted\nC1, C4;2;10µF;Yes\nR5;1;0R;No\n"
        path.write_bytes(text.encode("cp1252"))
        bom = load_bom_csv(path, "BASE")
        self.assertEqual([l.refdes for l in bom.lines], [("C1", "C4"), ("R5",)])
        self.assertEqual(bom.lines[0].row, 4)
        self.assertEqual(bom.dnp_state(), {"C1": False, "C4": False, "R5": True})
        self.assertTrue(values_match(bom.lines[0].value, "10uF"))

    def test_row_without_designator_is_an_issue(self):
        path = self.ws.write_csv("issue.csv", BOM_HEADER, pilot_bom_rows() + [["", "1", "10k", "", "", "", ""]])
        bom = load_bom_csv(path, "BASE")
        self.assertEqual(len(bom.issues), 1)
        run = run_one("R-BOM-001", ReviewInputs(design_from_dict(pilot_design()), (bom,), None, config_from_dict(PILOT_CONFIG)))
        self.assertEqual(run.outcome, Outcome.INDETERMINATE)


class DesignSchema(unittest.TestCase):
    def test_all_problems_reported_at_once(self):
        d = pilot_design()
        d["components"].append(copy.deepcopy(component(d, "R1")))
        d["nets"][0]["nodes"].append({"refdes": "U9", "pin": "1"})
        d["nets"][1]["nodes"].append({"refdes": "U1", "pin": "1"})
        component(d, "U2")["pins"][0]["type"] = "power-ish"
        with self.assertRaises(DesignSchemaError) as ctx:
            design_from_dict(d)
        text = "\n".join(ctx.exception.problems)
        for expected in ("R1", "U9.1", "U1.1 is on two nets", "unknown type"):
            self.assertIn(expected, text)

    def test_capabilities_are_required(self):
        d = pilot_design()
        del d["capabilities"]
        with self.assertRaises(DesignSchemaError):
            design_from_dict(d)


# --------------------------------------------------------------------------- manifest and baseline


class Baseline(Base):
    def _records(self, **overrides):
        netlist = self.ws.root / "pilot.net"
        netlist.write_text("raw netlist placeholder\n", encoding="utf-8")
        bom = self.ws.write_csv("bom.csv", BOM_HEADER, pilot_bom_rows())
        inputs = [InputFile.from_path("netlist", netlist), InputFile.from_path("bom:BASE", bom)]
        export = {
            "snapshot_id": "SNAP-7", "design_revision": "B", "ecad_tool": "Tool", "ecad_tool_version": "1.0",
            "exported_at": "2026-11-16T14:00:00+00:00",
            "files": {"netlist": sha256_file(netlist), "bom:BASE": sha256_file(bom)},
        }
        baseline = {"snapshot_id": "SNAP-7", "design_revision": "B", "released_at": "2026-11-16T13:00:00+00:00"}
        export.update(overrides.get("export", {}))
        baseline.update(overrides.get("baseline", {}))
        exp = ExportRecord.load(self.ws.write_json("export.json", export))
        base = BaselineRecord.load(self.ws.write_json("baseline.json", baseline))
        return exp, base, inputs, sha256_file(netlist)

    def test_traced(self):
        exp, base, inputs, net_sha = self._records()
        self.assertTrue(check_baseline(exp, base, inputs, "B", net_sha, allow_untraced=False).traced)

    def test_stale_export_blocks(self):
        exp, base, inputs, net_sha = self._records(baseline={"released_at": "2026-11-16T15:00:00+00:00"})
        with self.assertRaises(BaselineError) as ctx:
            check_baseline(exp, base, inputs, "B", net_sha, allow_untraced=False)
        self.assertIn("stale export", str(ctx.exception))

    def test_changed_file_blocks(self):
        exp, base, inputs, net_sha = self._records(export={"files": {"netlist": "0" * 64, "bom:BASE": "1" * 64}})
        with self.assertRaises(BaselineError):
            check_baseline(exp, base, inputs, "B", net_sha, allow_untraced=False)

    def test_design_parsed_from_another_netlist_blocks(self):
        exp, base, inputs, _ = self._records()
        with self.assertRaises(BaselineError):
            check_baseline(exp, base, inputs, "B", "f" * 64, allow_untraced=False)

    def test_untraced_needs_explicit_permission(self):
        with self.assertRaises(BaselineError):
            check_baseline(None, None, [], "B", None, allow_untraced=False)
        self.assertFalse(check_baseline(None, None, [], "B", None, allow_untraced=True).traced)

    def test_content_id_is_deterministic(self):
        exp, base, inputs, net_sha = self._records()
        status = check_baseline(exp, base, inputs, "B", net_sha, False)
        rules = {r.rule_id: r.version for r in RULES_1A}
        a = build_manifest(inputs, RULESET_ID, rules, "cfg", status, "t1")
        b = build_manifest(inputs, RULESET_ID, rules, "cfg", status, "t2")
        self.assertEqual(a.content_id, b.content_id)
        self.assertNotEqual(a.content_id, build_manifest(inputs, RULESET_ID, rules, "cfg2", status, "t1").content_id)


# --------------------------------------------------------------------------- coverage matrix


class Coverage(Base):
    MATRIX = SKILL_ROOT / "references" / "coverage_matrix.csv"

    def test_shipped_matrix_matches_the_rule_list(self):
        self.assertEqual(validate_coverage(load_coverage(self.MATRIX), [r.rule_id for r in RULES]), [])

    def test_matrix_problems_are_caught(self):
        rows = [r for r in load_coverage(self.MATRIX) if r.rule_id != "R-VAR-003"]
        rows.append(CoverageRow("C-999", "Power", "Something", "Later", "deferred", "", "", "Design engineer"))
        rows.append(CoverageRow("C-998", "Power", "Other", "Later", "not_applicable", "", "x", "Design engineer"))
        problems = "\n".join(validate_coverage(rows, [r.rule_id for r in RULES_1A]))
        self.assertIn("R-VAR-003 has no coverage-matrix row", problems)
        self.assertIn("covered_until_built_by is required", problems)
        self.assertIn("automation must be one of", problems)

    def test_header_only_matrix_is_refused(self):
        path = self.ws.root / "empty.csv"
        path.write_text(self.MATRIX.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
        with self.assertRaises(CoverageError):
            load_coverage(path)


# --------------------------------------------------------------------------- Altium parser


def write_xlsx(path: Path, rows: list[list], extra_sheets: tuple[tuple[str, str | None], ...] = ()) -> Path:
    """Write a minimal workbook the way a spreadsheet export does: shared strings, numbers as numbers.

    ``rows`` holds str cells (text), int cells (number-typed) and None (no cell). An empty row
    is left out of the sheet XML, as Excel leaves it out. ``extra_sheets`` adds (name, state)
    worksheets after the first; state is None (visible) or "hidden".
    """
    strings: list[str] = []
    body = []
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{chr(ord('A') + c)}{r}"
            if isinstance(value, int):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            elif value is not None:
                if value not in strings:
                    strings.append(value)
                cells.append(f'<c r="{ref}" t="s"><v>{strings.index(value)}</v></c>')
        if cells:
            body.append(f'<row r="{r}">{"".join(cells)}</row>')
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    names = [("Sheet1", None), *extra_sheets]
    sheets = "".join(
        f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"' + (f' state="{state}"' if state else "") + "/>"
        for i, (name, state) in enumerate(names, start=1)
    )
    rels = "".join(
        f'<Relationship Id="rId{i}" Type="{rel}/worksheet" Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(names) + 1)
    )
    escape = lambda s: s.replace("&", "&amp;").replace("<", "&lt;")  # noqa: E731
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>{sheets}</sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>')
        z.writestr("xl/sharedStrings.xml",
                   f'<sst xmlns="{main}">' + "".join(f"<si><t>{escape(s)}</t></si>" for s in strings) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{main}"><sheetData>{"".join(body)}</sheetData></worksheet>')
        for i in range(2, len(names) + 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", f'<worksheet xmlns="{main}"><sheetData/></worksheet>')
    return path


class SpreadsheetBom(Base):
    """BOMs as the ECAD tool exports them: a workbook with a title block (first real export, 2026-11-30)."""

    ROWS = [
        ["Bill of Materials for Variant [Board - 002]"],
        [],
        ["MPN", "Description", "Designator", "Quantity"],
        ["Name", "Description", "Designator", "Quantity"],  # the ECAD field names, repeated under the captions
        ["LM317", "Regulator", "U1", 1],
        ["0430450227", "Connector, kept as text", "J1, J2", 2],
        [430450227, "Connector, typed into a number cell", "J3", 1],
    ]

    def test_workbook_with_title_block_and_second_header_row(self):
        bom = load_bom(write_xlsx(self.ws.root / "bom.xlsx", self.ROWS), "BASE")
        self.assertEqual(dict(bom.columns), {"refdes": "Designator", "quantity": "Quantity", "mpn": "MPN"})
        self.assertEqual([l.refdes for l in bom.lines], [("U1",), ("J1", "J2"), ("J3",)])
        self.assertEqual([l.row for l in bom.lines], [5, 6, 7])  # the rows Excel shows; the empty row 2 counts
        self.assertEqual([l.quantity for l in bom.lines], [1, 2, 1])
        self.assertEqual(bom.lines[1].mpn, "0430450227")

    def test_text_field_stored_as_a_number_is_reported_not_trusted(self):
        bom = load_bom(write_xlsx(self.ws.root / "bom.xlsx", self.ROWS), "BASE")
        self.assertEqual(bom.issues, ((7, "MPN cell is stored as a number (430450227), not text; "
                                          "leading zeros or formatting may have been lost"),))
        design = pilot_design()
        run = run_one("R-BOM-001", ReviewInputs(design_from_dict(design), (bom,), None, config_from_dict(PILOT_CONFIG)))
        self.assertIn("variant:BASE:row:7", indeterminate_subjects(run))
        # Positive control: number-typed quantities are what a quantity should be, and are not reported.
        clean = load_bom(write_xlsx(self.ws.root / "clean.xlsx", self.ROWS[:6]), "BASE")
        self.assertEqual(clean.issues, ())

    def test_cell_mapped_to_two_fields_is_reported_once(self):
        bom = load_bom(write_xlsx(self.ws.root / "bom.xlsx", self.ROWS), "BASE", {"value": "MPN"})
        self.assertEqual(len(bom.issues), 1)
        self.assertEqual((bom.lines[0].value, bom.lines[0].mpn), ("LM317", "LM317"))

    def test_workbook_that_cannot_be_read_unambiguously_is_refused(self):
        two = write_xlsx(self.ws.root / "two.xlsx", self.ROWS, extra_sheets=(("Notes", None),))
        with self.assertRaises(BomError) as ctx:
            load_bom(two, "BASE")
        self.assertIn("expected one visible worksheet, found 2", str(ctx.exception))
        hidden = write_xlsx(self.ws.root / "hidden.xlsx", self.ROWS, extra_sheets=(("Lookup", "hidden"),))
        self.assertEqual(len(load_bom(hidden, "BASE").lines), 3)  # a hidden sheet is not a candidate
        fake = self.ws.root / "fake.xlsx"
        fake.write_text("Designator,Quantity\nU1,1\n", encoding="utf-8")
        with self.assertRaises(BomError) as ctx:
            load_bom(fake, "BASE")
        self.assertIn("not a valid .xlsx file", str(ctx.exception))

    def test_csv_with_a_second_header_row_and_extension_dispatch(self):
        path = self.ws.write_csv("two_headers.csv", ["MPN", "Designator", "Quantity"],
                                 [["Name", "Designator", "Quantity"], ["LM317", "U1", "1"]])
        bom = load_bom(path, "BASE")
        self.assertEqual([(l.row, l.refdes) for l in bom.lines], [(3, ("U1",))])
        self.assertEqual(bom.issues, ())


def protel2_text(extra_nodes: tuple[str, ...] = (), u7_block: tuple[str, ...] | None = None) -> str:
    """A hand-written Protel netlist 2.0, shaped like the first real export (CRLF, padded type column)."""
    u7 = u7_block or ("DESIGNATOR", "U7", "FOOTPRINT", "TSSOP24", "PARTTYPE", "PCA9535APW,118",
                      "DESCRIPTION", "16-bit I2C expander", "Component Kind", "Standard", "", "*")
    lines = [
        "PROTEL NETLIST 2.0",
        "[", *u7, "]",
        "[", "DESIGNATOR", "U6", "FOOTPRINT", "SOT23-6", "PARTTYPE", "LM5050Q0MK-1/NOPB", "DESCRIPTION",
        "Ideal diode controller", "Ibis Model", "", "", "*", "", "*", "]",
        "[", "DESIGNATOR", "R1", "FOOTPRINT", "RESC1608", "PARTTYPE", "Resistor 10 k 0603", "DESCRIPTION", "", "", "*", "]",
        "[", "DESIGNATOR", "MH1", "FOOTPRINT", "HOLE_M3", "PARTTYPE", "Mounting Hole", "DESCRIPTION", "", "", "*", "]",
        "(", "3V3", "U7-24 PCA9535APW,118-VDD Power        ", "R1-1 Resistor 10 k 0603-1 Passive      ", ")",
        "(", "WIND_ACT", "U7-7 PCA9535APW,118-P0 3 IO           ", "U6-4 LM5050Q0MK-1/NOPB-IN Input        ", ")",
        "(", "I2C_INT", "U7-1 PCA9535APW,118-I\\N\\T\\ OpenCollector", "R1-2 Resistor 10 k 0603-2 Passive      ",
        *extra_nodes, ")",
    ]
    return "\r\n".join(lines) + "\r\n"


class AltiumProtel2(Base):
    """Protel netlist 2.0: the format of the first real export (2026-11-30)."""

    def test_names_and_types_every_connected_pin(self):
        netlist = parse_protel(protel2_text())
        self.assertEqual(netlist.version, 2)
        doc = build_design(netlist, "P2", "A", "0" * 64)
        design = design_from_dict(doc)
        self.assertEqual({p.number: (p.name, p.type) for p in design.components["U7"].pins},
                         {"1": ("I\\N\\T\\", "open_collector"), "7": ("P0 3", "bidirectional"), "24": ("VDD", "power")})
        self.assertEqual({p.number: (p.name, p.type) for p in design.components["U6"].pins}, {"4": ("IN", "input")})
        self.assertEqual({p.number: (p.name, p.type) for p in design.components["R1"].pins},
                         {"1": ("1", "passive"), "2": ("2", "passive")})
        self.assertEqual(design.components["MH1"].pins, ())  # a part on no net is kept, with no pins
        self.assertEqual(design.components["U6"].value, "LM5050Q0MK-1/NOPB")
        self.assertEqual(design.components["U6"].footprint, "SOT23-6")
        self.assertEqual(design.net_of_pin[("U7", "7")], "WIND_ACT")
        self.assertEqual(doc["design"]["source_format"], "Protel netlist 2.0")
        self.assertIn(Capability.PIN_ELECTRICAL_TYPES, design.capabilities.present)
        # Still only connected pins, and no no-connect markers: those capabilities stay absent.
        self.assertNotIn(Capability.COMPLETE_PIN_LISTS, design.capabilities.present)
        self.assertNotIn(Capability.NO_CONNECT_MARKERS, design.capabilities.present)

    def test_original_format_still_reports_no_pin_types(self):
        design = design_from_dict(build_design(parse_protel(protel_text(pilot_design())), "P1", "A", "0" * 64))
        self.assertNotIn(Capability.PIN_ELECTRICAL_TYPES, design.capabilities.present)

    def test_lines_that_do_not_fit_the_format_are_reported(self):
        text = protel2_text(extra_nodes=(
            "U6-5 LM5050Q0MK-1/NOPB-GATE Analog       ",  # unknown electrical type
            "U6-6 SOMETHING_ELSE-OUT Passive      ",      # pin field does not start with the part's comment
            "U6-3",                                        # no pin name or type at all
        ))
        with self.assertRaises(AltiumParseError) as ctx:
            parse_protel(text)
        problems = ctx.exception.problems
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(any("U6.5 has unknown electrical type 'Analog'" in p for p in problems))
        self.assertTrue(any("U6.6" in p and "does not start with the part's comment" in p for p in problems))
        self.assertTrue(any("U6.3 has no pin name and electrical type" in p for p in problems))

    def test_malformed_component_blocks_are_reported(self):
        odd = ("DESIGNATOR", "U7", "FOOTPRINT", "TSSOP24", "PARTTYPE", "PCA9535APW,118", "DESCRIPTION",
               "first line of a description", "that runs over two lines", "", "*")
        with self.assertRaises(AltiumParseError) as ctx:
            parse_protel(protel2_text(u7_block=odd))
        self.assertTrue(any("odd number of lines" in p for p in ctx.exception.problems))
        shuffled = ("FOOTPRINT", "TSSOP24", "DESIGNATOR", "U7", "PARTTYPE", "PCA9535APW,118", "DESCRIPTION", "", "", "*")
        with self.assertRaises(AltiumParseError) as ctx:
            parse_protel(protel2_text(u7_block=shuffled))
        self.assertTrue(any("does not start with the fields DESIGNATOR, FOOTPRINT, PARTTYPE, DESCRIPTION" in p
                            for p in ctx.exception.problems))

    def test_pin_file_may_add_to_the_netlist_but_not_contradict_it(self):
        netlist = parse_protel(protel2_text())
        adds = [["U7", "9", "P0 5", "I/O", "False", "False", "io.SchDoc"]]  # an unconnected pin the netlist cannot list
        attrs, cols = load_pin_attributes(self.ws.write_csv("adds.csv", PIN_HEADER, adds))
        design = design_from_dict(build_design(netlist, "P2", "A", "0" * 64, attrs, cols, "1" * 64))
        self.assertEqual([p.number for p in design.components["U7"].pins], ["1", "7", "9", "24"])
        self.assertIn(Capability.PIN_ELECTRICAL_TYPES, design.capabilities.present)
        clash = [["U7", "24", "VDD", "Input", "False", "False", "io.SchDoc"]]
        attrs, cols = load_pin_attributes(self.ws.write_csv("clash.csv", PIN_HEADER, clash))
        with self.assertRaises(AltiumParseError) as ctx:
            build_design(netlist, "P2", "A", "0" * 64, attrs, cols, "1" * 64)
        self.assertIn("pin U7.24: the pin-attribute file says input, the netlist says power", str(ctx.exception))


ALTIUM_TYPE = {"input": "Input", "bidirectional": "I/O", "output": "Output", "passive": "Passive",
               "power_in": "Power", "power_out": "Power", "open_collector": "Open Collector", "tri_state": "HiZ"}
PIN_HEADER = ["Owner", "Pin Designator", "Name", "Electrical Type", "Hidden", "No ERC", "Document"]


def protel_text(design: dict) -> str:
    """Write the fixture as Altium writes a Protel netlist (CRLF, six-line component blocks)."""
    lines: list[str] = []
    for c in design["components"]:
        lines += ["[", c["refdes"], c.get("footprint") or "", c.get("value") or "", "", "", "", "]"]
    for net in design["nets"]:
        lines += ["(", net["name"], *[f'{n["refdes"]}-{n["pin"]}' for n in net["nodes"]], ")"]
    return "\r\n".join(lines) + "\r\n"


def pin_rows(design: dict) -> list[list[str]]:
    rows = []
    for c in design["components"]:
        for p in c["pins"]:
            rows.append([c["refdes"], p["number"], p.get("name") or "", ALTIUM_TYPE[p["type"]],
                         "False", "True" if p.get("no_connect") else "False", c["sheet"]])
    return rows


class AltiumParser(Base):
    def _parse(self, design: dict, pins: list[list[str]] | None = None, asserted_by: str | None = None,
               no_erc_nc: bool = False) -> dict:
        netlist = parse_protel(protel_text(design))
        attrs, cols = ({}, set())
        if pins is not None:
            attrs, cols = load_pin_attributes(self.ws.write_csv("pins.csv", PIN_HEADER, pins))
        return build_design(netlist, "PILOT-1", "B", "0" * 64, attrs, cols, "1" * 64 if pins else None,
                            asserted_by, no_erc_nc)

    def _inputs(self, doc: dict, config=None) -> ReviewInputs:
        cfg = config_from_dict(config or PILOT_CONFIG)
        bom = load_bom_csv(self.ws.write_csv("bom.csv", BOM_HEADER, pilot_bom_rows()), "BASE")
        rep = load_connectivity_csv(self.ws.write_csv("conn.csv", ["RefDes", "Pin", "Net"], connectivity_rows(pilot_design())),
                                    cfg.report_ignore_net_regex)
        return ReviewInputs(design_from_dict(doc), (bom,), rep, cfg)

    def test_connectivity_survives_the_round_trip(self):
        fixture = pilot_design()
        parsed = design_from_dict(self._parse(fixture))
        self.assertEqual(parsed.net_of_pin, design_from_dict(fixture).net_of_pin)
        self.assertEqual(set(parsed.components), {c["refdes"] for c in fixture["components"]})
        self.assertEqual(parsed.components["R2"].value, "4k7")
        self.assertEqual(parsed.components["R2"].footprint, "Resistor_SMD:R_0402")

    def test_netlist_alone_declares_what_it_lacks(self):
        runs = {r.rule_id: r for r in run_rules(self._inputs(self._parse(pilot_design())), RULES_1A)}
        unsupported = {k for k, r in runs.items() if r.outcome is Outcome.UNSUPPORTED}
        self.assertEqual(unsupported, {"R-CONN-002", "R-CONN-003", "R-PORT-001", "R-BOM-005", "R-VAR-002"})
        self.assertTrue(all(r.outcome is Outcome.PASS for k, r in runs.items() if k not in unsupported),
                        {k: r.outcome.value for k, r in runs.items()})

    def test_asserted_pin_file_and_declared_conventions_enable_the_pin_rules(self):
        doc = self._parse(pilot_design(), pin_rows(pilot_design()), "A. Engineer", no_erc_nc=True)
        self.assertIn("asserted complete by A. Engineer", doc["capabilities"]["complete_pin_lists"]["note"])
        runs = {r.rule_id: r for r in run_rules(self._inputs(doc, ALTIUM_CONFIG), RULES_1A)}
        self.assertEqual({k for k, r in runs.items() if r.outcome is Outcome.UNSUPPORTED}, {"R-PORT-001"})
        self.assertEqual(runs["R-BOM-005"].outcome, Outcome.NOT_APPLICABLE)
        self.assertTrue(all(r.outcome is Outcome.PASS for k, r in runs.items() if k not in ("R-PORT-001", "R-BOM-005")),
                        {k: (r.outcome.value, [x.message for x in r.results]) for k, r in runs.items()})

    def test_altium_power_pins_are_ambiguous_not_sources(self):
        doc = self._parse(pilot_design(), pin_rows(pilot_design()), "A. Engineer", no_erc_nc=True)
        self.assertEqual(design_from_dict(doc).components["U1"].pin_map["3"].type, "power")
        cfg = {**ALTIUM_CONFIG, "supply_nets": []}
        run = run_one("R-CONN-002", self._inputs(doc, cfg))
        self.assertIn("net:GND", indeterminate_subjects(run))

    def test_no_erc_is_not_a_no_connect_without_the_declared_convention(self):
        doc = self._parse(pilot_design(), pin_rows(pilot_design()), "A. Engineer")
        self.assertFalse(doc["capabilities"]["no_connect_markers"]["present"])
        self.assertNotIn("no_connect", json.dumps([c["pins"] for c in doc["components"]]))
        rows = pin_rows(pilot_design())
        for r in rows:
            if r[:2] == ["U2", "3"]:
                r[5] = "True"  # No ERC on a connected pin
        doc = self._parse(pilot_design(), rows, "A. Engineer", no_erc_nc=True)
        self.assertFalse(design_from_dict(doc).components["U2"].pin_map["3"].no_connect)
        self.assertTrue(design_from_dict(doc).components["U2"].pin_map["7"].no_connect)

    def test_seeded_error_found_through_the_parser(self):
        d = pilot_design()
        component(d, "U2")["pins"].append({"number": "11", "name": "PA0", "type": "bidirectional"})
        doc = self._parse(d, pin_rows(d), "A. Engineer", no_erc_nc=True)
        self.assertEqual(failed_subjects(run_one("R-CONN-003", self._inputs(doc))), {"pin:U2.11"})

    def test_completeness_assertion_is_checked_against_netlist_pins(self):
        rows = [r for r in pin_rows(pilot_design()) if r[:2] != ["U2", "3"]]
        with self.assertRaises(AltiumParseError) as ctx:
            self._parse(pilot_design(), rows, "A. Engineer")
        self.assertIn("U2.3", str(ctx.exception))

    def test_unknown_altium_type_is_refused(self):
        rows = pin_rows(pilot_design())
        rows[0][3] = "Analog"
        with self.assertRaises(AltiumParseError):
            self._parse(pilot_design(), rows)

    def test_malformed_netlist_reports_every_problem(self):
        text = "[\r\nU1\r\nSOIC8\r\nLM317\r\n]\r\n(\r\nVIN\r\nU1-1\r\nU9-2\r\n)\r\n(\r\nVOUT\r\nU1-1\r\n)\r\n(\r\nOPEN\r\nU1-3\r\n"
        with self.assertRaises(AltiumParseError) as ctx:
            parse_protel(text)
        problems = ctx.exception.problems
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(any("never closed" in p for p in problems))
        self.assertTrue(any("'U9-2'" in p and "known designator" in p for p in problems))
        self.assertTrue(any("U1.1 is on nets 'VIN' and 'VOUT'" in p for p in problems))

    def test_pin_on_two_nets_and_node_splitting(self):
        with self.assertRaises(AltiumParseError) as ctx:
            parse_protel("[\nU1\n\n\n]\n(\nA\nU1-1\n)\n(\nB\nU1-1\n)\n")
        self.assertIn("U1.1", str(ctx.exception))
        self.assertEqual(split_node("U1-A1", {"U1": 1}), (("U1", "A1"), ""))
        self.assertEqual(split_node("U1-A-1", {"U1": 1}), (("U1", "A-1"), ""))
        node, problem = split_node("U1-A-1", {"U1": 1, "U1-A": 1})
        self.assertIsNone(node)
        self.assertIn("ambiguous", problem)

    def test_part_without_a_footprint_does_not_block_the_board(self):
        text = "[\nU1\nSOIC8\nLM317\n\n\n\n]\n[\nTP1\n\nTestPoint\n\n\n\n]\n(\nN1\nU1-1\nTP1-1\n)\n"
        design = design_from_dict(build_design(parse_protel(text), "X", "A", "0" * 64))
        self.assertIsNone(design.components["TP1"].footprint)
        bom = load_bom_csv(self.ws.write_csv("tp.csv", ["Designator", "Footprint"], [["U1", "SOIC8"], ["TP1", "TP_1mm"]]),
                           "BASE")
        run = run_one("R-BOM-004", ReviewInputs(design, (bom,), None, config_from_dict({})))
        self.assertEqual(indeterminate_subjects(run), {"variant:BASE:refdes:TP1"})
        self.assertTrue(run.subject_passed("variant:BASE:refdes:U1"))

    def test_golden_netlist_written_by_hand(self):
        """A separately prepared netlist and expected mapping, not derived from the pilot fixture."""
        golden = (
            "[\r\nC7\r\nCAPC1608X90N\r\n100nF 50V X7R\r\n\r\n\r\n\r\n]\r\n"
            "[\r\nU4\r\nBGA64\r\nFPGA-X\r\n\r\n\r\n\r\n]\r\n"
            "[\r\nR11\r\nRESC1005X40N\r\n4k7\r\n\r\n\r\n\r\n]\r\n"
            "(\r\nNetC7_1\r\nC7-1\r\nU4-A1\r\n)\r\n"
            "(\r\nGND\r\nC7-2\r\nU4-B2\r\nR11-2\r\n)\r\n"
            "(\r\nCFG_DONE\r\nU4-H8\r\nR11-1\r\n)\r\n"
        )
        doc = build_design(parse_protel(golden), "GOLD", "A", "0" * 64)
        mapping = design_from_dict(doc).net_of_pin
        self.assertEqual(mapping, {("C7", "1"): "NetC7_1", ("U4", "A1"): "NetC7_1", ("C7", "2"): "GND",
                                   ("U4", "B2"): "GND", ("R11", "2"): "GND", ("U4", "H8"): "CFG_DONE",
                                   ("R11", "1"): "CFG_DONE"})
        self.assertEqual(design_from_dict(doc).components["C7"].value, "100nF 50V X7R")
        self.assertEqual([p.number for p in design_from_dict(doc).components["U4"].pins], ["A1", "B2", "H8"])


# --------------------------------------------------------------------------- command line, end to end


class CommandLine(Base):
    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(argv)
        return code, out.getvalue(), err.getvalue()

    def _report_dir(self, out: str) -> Path:
        match = re.search(r"^report: (.+)$", out, re.M)
        self.assertIsNotNone(match, out)
        return Path(match.group(1).strip())

    def _altium(self, design=None, bom_rows=None, config=None, report_design=None):
        """Raw Altium exports, a parsed design, records and run arguments."""
        ws = self.ws
        d = design or pilot_design()
        netlist = ws.root / "PILOT.NET"
        netlist.write_bytes(protel_text(d).encode("utf-8"))
        pins = ws.write_csv("pins.csv", PIN_HEADER, pin_rows(d))
        design_path = ws.root / "design.json"
        code, out, err = self._run(["parse-altium", "--netlist", str(netlist), "--name", "PILOT-1", "--revision", "B",
                                    "--pins", str(pins), "--pins-complete-asserted-by", "A. Engineer", "--no-erc-means-nc",
                                    "--out", str(design_path)])
        self.assertEqual(code, 0, err)
        bom = ws.write_csv("bom.csv", BOM_HEADER, bom_rows or pilot_bom_rows())
        conn = ws.write_csv("conn.csv", ["RefDes", "Pin", "Net"], connectivity_rows(report_design or d))
        cfg = ws.write_json("config.json", config or ALTIUM_CONFIG)
        export = ws.write_json("export.json", {
            "snapshot_id": "SNAP-7", "design_revision": "B", "ecad_tool": "Altium Designer", "ecad_tool_version": "x",
            "exported_at": "2026-11-16T14:00:00+00:00",
            "files": {"netlist": sha256_file(netlist), "pin_attributes": sha256_file(pins), "bom:BASE": sha256_file(bom),
                      "connectivity_report": sha256_file(conn)},
        })
        base = ws.write_json("baseline.json", {"snapshot_id": "SNAP-7", "design_revision": "B",
                                                "released_at": "2026-11-16T13:00:00+00:00"})
        args = ["--design", str(design_path), "--netlist", str(netlist), "--pins", str(pins), "--bom", f"BASE={bom}",
                "--connectivity", str(conn), "--config", str(cfg), "--register", str(ws.root / "findings.json")]
        traced = ["--export-record", str(export), "--baseline", str(base)]
        return args, traced, design_path, pins

    def test_traced_altium_run_is_reproducible_and_honest_about_ports(self):
        args, traced, _, _ = self._altium()
        code, out, err = self._run(["run", *args, *traced, "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 2, out + err)  # INCOMPLETE: R-PORT-001 unsupported for Altium
        self.assertIn("R-PORT-001 (unsupported)", out)
        first = self._report_dir(out)
        code2, out2, _ = self._run(["run", *args, *traced, "--out", str(self.ws.root / "runs")])
        second = self._report_dir(out2)
        self.assertNotEqual(first, second)
        r1 = json.loads((first / "report.json").read_text(encoding="utf-8"))
        r2 = json.loads((second / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(r1["rules"], r2["rules"])
        self.assertEqual(r1["manifest"]["content_id"], r2["manifest"]["content_id"])
        self.assertTrue(r1["manifest"]["baseline"]["traced"])
        self.assertTrue(r1["not_checked_by_this_tool"])  # default coverage matrix applied
        markdown = (first / "report.md").read_text(encoding="utf-8")
        self.assertIn("Design capabilities", markdown)
        self.assertIn("## Exempted by configuration (0)", markdown)
        self.assertEqual(r1["manifest"]["tool_version"], "0.16.0")
        self.assertEqual(r1["manifest"]["code_sha256"], code_sha256())
        self.assertRegex(r1["manifest"]["code_sha256"], r"^[0-9a-f]{64}$")
        self.assertIn("## Declarations this result rests on", markdown)
        self.assertIn("| +3V3 | U1 | read from the source's supply pins | all | LDO U1 output |", markdown)
        self.assertIn("| pin J1.3 | nothing (unconditional) | UART RX driven by the host |", markdown)
        self.assertIn("variants only (approved by A. Engineer)", markdown)
        self.assertEqual([r["net"] for r in r1["declarations"]["supply_nets"]], ["+3V3", "GND", "VIN"])

    def test_edited_design_file_is_refused(self):
        args, traced, design_path, _ = self._altium()
        doc = json.loads(design_path.read_text(encoding="utf-8"))
        for comp in doc["components"]:
            if comp["refdes"] == "U2":
                comp["pins"][2]["type"] = "output"  # RESET_N input edited to an output
        design_path.write_text(json.dumps(doc, indent=1), encoding="utf-8")
        code, _, err = self._run(["run", *args, *traced, "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 3)
        self.assertIn("differs from re-derivation", err)

    def test_pin_file_changed_after_export_is_refused(self):
        args, traced, _, pins = self._altium()
        pins.write_text(pins.read_text(encoding="utf-8").replace(",Input,", ",I/O,", 1), encoding="utf-8")
        code, _, err = self._run(["run", *args, *traced, "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 3)
        self.assertIn("cannot run", err)

    def test_untraced_run_never_closes_findings_in_the_authoritative_register(self):
        bad_rows = pilot_bom_rows()
        bad_rows[5][2] = "1k"
        args, traced, _, _ = self._altium(bom_rows=bad_rows)
        code, _, _ = self._run(["run", *args, *traced, "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 1)
        register_path = self.ws.root / "findings.json"
        before = register_path.read_text(encoding="utf-8")
        fixed = self.ws.write_csv("bom.csv", BOM_HEADER, pilot_bom_rows())
        code, out, _ = self._run(["run", *args, "--allow-untraced", "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 2)
        self.assertEqual(register_path.read_text(encoding="utf-8"), before)  # authoritative register untouched
        run_dir = self._report_dir(out)
        exploratory = json.loads((run_dir / "register.exploratory.json").read_text(encoding="utf-8"))
        self.assertTrue(any(f["lifecycle"] == "verified_closed" for f in exploratory["findings"]))
        self.assertTrue(fixed.exists())

    def test_failed_invocation_writes_no_report(self):
        args, _, _, _ = self._altium()
        code, out, err = self._run(["run", *args, "--out", str(self.ws.root / "runs")])  # no records, no flag
        self.assertEqual(code, 3)
        self.assertIn("no report written", err)
        self.assertFalse((self.ws.root / "runs").exists())

    def test_malformed_register_and_coverage_are_input_errors(self):
        args, traced, _, _ = self._altium()
        (self.ws.root / "findings.json").write_text("{ broken", encoding="utf-8")
        code, _, err = self._run(["run", *args, *traced, "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 3)
        self.assertIn("findings register", err)
        (self.ws.root / "findings.json").unlink()
        empty = self.ws.root / "matrix.csv"
        empty.write_text((SKILL_ROOT / "references" / "coverage_matrix.csv").read_text(encoding="utf-8").splitlines()[0] + "\n",
                         encoding="utf-8")
        code, _, err = self._run(["run", *args, *traced, "--coverage", str(empty), "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 3)
        self.assertIn("no rows", err)

    def test_decision_commands(self):
        d = pilot_design()
        move_node(d, "R1.2", "RST_N")
        args, traced, _, _ = self._altium(design=d)
        code, out, _ = self._run(["run", *args, *traced, "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 1)
        self.assertIn("AUTOMATED CHECKS FAILED", out)
        register = str(self.ws.root / "findings.json")
        code, _, err = self._run(["decide", "--register", register, "--design-name", "PILOT-1", "F-001",
                                  "--disposition", "accept", "--by", "A. Engineer"])
        self.assertEqual(code, 3)
        self.assertIn("rationale", err)
        code, out, _ = self._run(["decide", "--register", register, "--design-name", "PILOT-1", "F-001",
                                  "--disposition", "fix", "--by", "A. Engineer", "--reference", "ECO-12"])
        self.assertEqual(code, 0, out)

    def test_hand_written_design_cannot_be_traced(self):
        ws = self.ws
        design = ws.write_json("hand.json", pilot_design())
        code, _, err = self._run(["run", "--design", str(design), "--out", str(ws.root / "runs")])
        self.assertEqual(code, 3)
        self.assertIn("no derivation record", err)
        bom = ws.write_csv("bom.csv", BOM_HEADER, pilot_bom_rows())
        code, out, _ = self._run(["run", "--design", str(design), "--bom", f"BASE={bom}", "--allow-untraced",
                                  "--out", str(ws.root / "runs")])
        self.assertEqual(code, 2)
        self.assertIn("INCOMPLETE", out)

    def test_list_rules_and_check_coverage(self):
        code, out, _ = self._run(["list-rules"])
        self.assertEqual(code, 0)
        self.assertEqual(sum(1 for line in out.splitlines() if line.startswith("R-")), 20)
        code, out, _ = self._run(["check-coverage"])
        self.assertEqual(code, 0, out)


# --------------------------------------------------------------------------- EDIF as the independent report (first real export)


def _edif_name(name: str) -> str:
    """Write a name the way Altium's EDIF export does: a bare identifier, or a rename when it is not one."""
    ident = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if ident[:1].isdigit() or ident[:1] == "_":
        ident = "&" + ident
    return ident if ident == name else f'(rename {ident} "{name}")'


def _edif_id(name: str) -> str:
    written = _edif_name(name)
    return written.split()[1] if written.startswith("(rename") else written


def edif_text(design: dict, extra_pins: dict[str, tuple[str, ...]] | None = None, repeat_cells: tuple[str, ...] = (),
              tail: tuple[str, ...] | None = None, properties: dict[str, dict[str, str]] | None = None) -> str:
    """An Altium-style EDIF-for-PCB netlist of a design: one library cell per part, one flattened sheet."""
    extra_pins = extra_pins or {}
    lines = ["(edif PILOT_PrjPcb", "  (edifVersion 2 0 0)", "  (edifLevel 0)", "  (keywordMap", "     (keywordLevel 0)",
             "  )", "  (status", "    (written", "      (timeStamp 2026 11 30 11 3 40)",
             '      (program "Altium Designer - EDIF For PCB"', '        (version "1.0.0")', "      )",
             '      (author "EDIF For PCB")', "    )", "  )", "", "  (library COMPONENT_LIB", "    (edifLevel 0)",
             "    (technology", "      (numberDefinition", "        (scale  1  1  (unit  distance))", "      )", "    )"]

    def cell(comp: dict) -> list[str]:
        out = [f"    (cell {_edif_name('CELL-' + comp['refdes'])}", "      (cellType GENERIC)", "      (view netListView",
               "        (viewType NETLIST)", "        (interface"]
        for pin in [p["number"] for p in comp["pins"]] + list(extra_pins.get(comp["refdes"], ())):
            out.append(f"          (port {_edif_name(pin)} (direction INOUT))")
        return out + ["        )", "      )", "    )"]

    for comp in design["components"]:
        lines += cell(comp)
        if comp["refdes"] in repeat_cells:
            lines += cell(comp)  # Altium writes the same cell more than once
    lines += ["  )", "  (library SHEET_LIB", "    (edifLevel 0)", "    (technology", "      (numberDefinition",
              "        (scale  1  1  (unit  distance))", "      )", "    )", "    (cell Top_SchDoc",
              "      (cellType generic)", "      (view netListView", "        (viewType netlist)", "        (interface",
              "        )", "        (contents"]
    for comp in design["components"]:
        lines += [f"          (Instance {_edif_name(comp['refdes'])}", "            (viewRef NetlistView",
                  f"              (cellRef {_edif_id('CELL-' + comp['refdes'])}", "                (LibraryRef COMPONENT_LIB)",
                  "              )", "            )",
                  f'            (Property Comment (String "{comp.get("value") or ""}" ))']
        # Altium does not escape the inch mark; the file is not valid EDIF.
        props = {"Component Kind": "Standard", "Lead Spacing": '0.394" (10.00mm)',
                 "Description": 'Header 2 position 0.098" (2.50mm)', "UniqueId": "\\ABCDEFGH",
                 **((properties or {}).get(comp["refdes"], {}))}
        for prop, value in props.items():
            ident = re.sub(r"[^A-Za-z0-9_]", "_", prop)
            name = prop if ident == prop else f'(rename {ident} "{prop}")'
            lines.append(f'            (Property {name} (String "{value}" ))')
        lines += ["          )"]
    for net in design["nets"]:
        lines += [f"          (Net {_edif_name(net['name'])}", "            (Joined "]
        lines += [f"                (PortRef {_edif_id(node['pin'])} (InstanceRef {_edif_id(node['refdes'])}))"
                  for node in net["nodes"]]
        lines += ["            )", "          )"]
    lines += list(tail if tail is not None else (
        "       )", "     )", "   )", "  )", "  (design PILOT_PrjPcb", "    (cellRef Top_SchDoc",
        "      (libraryRef SHEET_LIB)", "    )", "  )", ")"))
    return "\n".join(lines) + "\n"


class EdifReport(Base):
    REGEX = config_from_dict(PILOT_CONFIG).report_ignore_net_regex

    def _write(self, text: str, name: str = "PILOT.EDF") -> Path:
        path = self.ws.root / name
        path.write_bytes(text.encode("cp1252"))
        return path

    def _inputs(self, design: dict, report) -> ReviewInputs:
        inputs = build_inputs(self.ws, design, report_rows=None)
        return ReviewInputs(inputs.design, inputs.boms, report, inputs.config)

    def test_edif_netlist_reconciles_with_the_parsed_design(self):
        d = pilot_design()
        path = self._write(edif_text(d, repeat_cells=("R1", "U2")))
        report = load_connectivity(path, self.REGEX)
        self.assertEqual(len(report.entries), sum(len(n["nodes"]) for n in d["nets"]))
        self.assertEqual(report.issues, ())
        # Names that are not EDIF identifiers come back as written in the schematic.
        self.assertEqual(set(report.nets), {n["name"] for n in d["nets"]})
        self.assertIn(("U2", "10"), report.nets["USB_DN"])
        run = run_one("R-VAL-001", self._inputs(d, report))
        self.assertEqual(run.outcome, Outcome.PASS)
        self.assertEqual((failed_subjects(run), indeterminate_subjects(run)), (set(), set()))

    def test_edif_netlist_that_disagrees_fails(self):
        d = pilot_design()
        moved = pilot_design()
        move_node(moved, "U3.3", "I2C_SCL")  # the second export has SDA and SCL shorted at U3
        run = run_one("R-VAL-001", self._inputs(d, load_connectivity(self._write(edif_text(moved)), self.REGEX)))
        self.assertEqual(run.outcome, Outcome.FAIL)
        self.assertIn("net:I2C_SDA", failed_subjects(run))
        self.assertIn("reportnet:I2C_SCL", failed_subjects(run))
        # A pin the second export leaves off every net is a failure too, and its net is not judged.
        dropped = pilot_design()
        dropped["nets"][7]["nodes"] = [n for n in dropped["nets"][7]["nodes"] if n["refdes"] != "U2"]
        run = run_one("R-VAL-001", self._inputs(d, load_connectivity(self._write(edif_text(dropped), "b.edf"), self.REGEX)))
        self.assertEqual(failed_subjects(run), {"pin:U2.6"})
        self.assertIn("net:UART_RX", indeterminate_subjects(run))

    def test_identifiers_match_without_regard_to_case_and_designators_are_upper_case(self):
        text = edif_text(pilot_design()).replace("(PortRef &1 (InstanceRef U1))", "(PortRef &1 (InstanceRef u1))")
        text = text.replace("(Instance MH1", "(Instance mh1")
        netlist = parse_altium_edif(text)
        self.assertIn("MH1", netlist.instances)
        self.assertIn(("U1", "1"), dict((name, nodes) for name, nodes, _ in netlist.nets)["VIN"])
        self.assertEqual(netlist.instances["U1"].first("Comment"), "LDO3V3")
        self.assertEqual(netlist.instances["U1"].first("Lead Spacing"), '0.394" (10.00mm)')
        self.assertEqual(netlist.instances["U1"].first("Description"), 'Header 2 position 0.098" (2.50mm)')
        self.assertIsNone(netlist.instances["FID1"].first("Comment"))

    def test_pins_no_net_joins_are_listed(self):
        netlist = parse_altium_edif(edif_text(pilot_design(), extra_pins={"U1": ("5", "EP")}))
        self.assertEqual(netlist.pins["U1"], ("1", "2", "3", "4", "5", "EP"))
        # U2.7 and MH1.1 are unconnected in the fixture itself.
        self.assertEqual(sorted(netlist.unconnected_pins()), [("MH1", "1"), ("U1", "5"), ("U1", "EP"), ("U2", "7")])

    def test_anything_not_understood_stops_the_read(self):
        good = edif_text(pilot_design())
        cases = {
            "not a line this reader knows": good.replace("            (Joined \n", "            (Joined \n(criticality 3)\n", 1),
            "never closed": edif_text(pilot_design(), tail=("       )", "     )")),
            "no design block": edif_text(pilot_design(), tail=("       )", "     )", "   )", "  )", ")")),
            "which its cell 'CELL-U1' does not list": good.replace("(PortRef &4 (InstanceRef U1))", "(PortRef &9 (InstanceRef U1))"),
            "an instance that is not defined": good.replace("(PortRef &4 (InstanceRef U1))", "(PortRef &4 (InstanceRef U9))"),
            "designator R1 appears twice": good.replace("(Instance R2", "(Instance (rename R2 \"R1\")"),
            "property outside a component instance": good.replace("          (Net VIN", '          (Property X (String "y" ))\n          (Net VIN'),
            "net identifier 'vin' is used twice": good.replace("(Net GND", "(Net VIN"),
            "net 'VIN' appears twice": good.replace("(Net GND", '(Net (rename VIN_AGAIN "VIN")'),
            "refers to a cell that is not defined": good.replace("(cellRef CELL_U3", "(cellRef CELL_U99"),
            "property line not in the expected form": good.replace('(Property Comment (String "MCU" ))', '(Property Comment (String "MCU'),
        }
        for expected, text in cases.items():
            with self.assertRaises(EdifError, msg=expected) as caught:
                parse_altium_edif(text)
            self.assertIn(expected, str(caught.exception), expected)
        # Through the report loader the refusal is a bad-input error, never a partial report.
        with self.assertRaises(ConnectivityReportError):
            load_connectivity(self._write(cases["never closed"]), self.REGEX)

    def test_repeated_cell_is_accepted_only_when_identical(self):
        d = pilot_design()
        same = edif_text(d, repeat_cells=("U1",))
        self.assertEqual(parse_altium_edif(same).pins["U1"], ("1", "2", "3", "4"))
        first = same.index("(cell (rename CELL_U1")
        second = same.index("(cell (rename CELL_U1", first + 1)
        different = same[:second] + same[second:].replace('(port (rename &4 "4") (direction INOUT))',
                                                          '(port (rename &5 "5") (direction INOUT))', 1)
        with self.assertRaises(EdifError) as caught:
            parse_altium_edif(different)
        self.assertIn("defined again with different pins", str(caught.exception))

    def test_hierarchical_netlist_is_refused(self):
        text = edif_text(pilot_design())
        sheet = ("    (cell Second_SchDoc\n      (cellType generic)\n      (view netListView\n        (viewType netlist)\n"
                 "        (interface\n        )\n        (contents\n        )\n      )\n    )\n")
        marker = "    (cell Top_SchDoc\n"
        with self.assertRaises(EdifError) as caught:
            parse_altium_edif(text.replace(marker, sheet + marker))
        self.assertIn("hierarchical EDIF netlist is not supported", str(caught.exception))

    def test_pin_on_two_edif_nets_is_indeterminate(self):
        d = pilot_design()
        text = edif_text(d).replace("(PortRef &2 (InstanceRef R1))",
                                    "(PortRef &2 (InstanceRef R1))\n                (PortRef &6 (InstanceRef U2))")
        report = load_connectivity(self._write(text), self.REGEX)
        self.assertEqual(report.conflicted, frozenset({("U2", "6")}))
        run = run_one("R-VAL-001", self._inputs(d, report))
        self.assertIn("pin:U2.6", indeterminate_subjects(run))
        self.assertNotEqual(run.outcome, Outcome.PASS)

    def test_reader_shares_no_code_with_the_netlist_parser(self):
        def imported(module: str) -> set[str]:
            tree = ast.parse((SCRIPTS / "hwreview" / module).read_text(encoding="utf-8"))
            names: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    names.add("." * node.level + (node.module or ""))
            return names

        # The EDIF reader uses the standard library only; the report loader adds the reader, never the parser.
        # One thing is shared: the grammar of a layout rule's text, which carries no connectivity (round 14, A-94).
        self.assertEqual(imported("edif.py"), {"__future__", "dataclasses", "pathlib", "re", ".layoutrules"})
        self.assertEqual(imported("layoutrules.py"), {"__future__", "dataclasses", "re"})
        self.assertEqual({name for name in imported("independent.py") if name.startswith(".")}, {".edif"})

    def test_command_line_takes_an_edif_report(self):
        cli = CommandLine("test_list_rules_and_check_coverage")
        cli.ws = self.ws
        args, _traced, design_path, _ = cli._altium()
        parsed = json.loads(design_path.read_text(encoding="utf-8"))
        edf = self._write(edif_text(parsed))
        args[args.index("--connectivity") + 1] = str(edf)
        code, out, err = cli._run(["run", *args, "--allow-untraced", "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 2, out + err)
        report = json.loads((cli._report_dir(out) / "report.json").read_text(encoding="utf-8"))
        val = next(r for r in report["rules"] if r["rule_id"] == "R-VAL-001")
        self.assertEqual(val["outcome"], "pass")
        self.assertIn("connectivity_report", {i["role"] for i in report["manifest"]["inputs"]})


class BareNumbers(Base):
    """Numbers written without a unit: values or all-digit part numbers (F-11, F-12)."""

    def test_all_digit_part_numbers_compare_exactly(self):
        # Reproductions from a real BOM: ten-digit part numbers within the 1e-6 value tolerance of each other.
        for a, b in (("2002411732", "2002411733"), ("2002411732", "2002411123"), ("10", "10.5")):
            self.assertFalse(values_match(a, b), (a, b))
            self.assertEqual(compare_values(a, b).reason, "numbers differ")
        # Positive controls: the same number, and a value written two ways.
        for a, b in (("1053101110", "1053101110"), ("10", "10.0"), ("0.1", "0.10"), ("0", "0R"), ("100", "100R"),
                     ("4700", "4.7k"), ("10000", "10k")):
            self.assertTrue(values_match(a, b), (a, b))

    def test_leading_zero_makes_digits_text(self):
        for a, b in (("0430450227", "430450227"), ("0603", "603"), ("00", "0")):
            self.assertFalse(values_match(a, b), (a, b))
            self.assertIsNone(parse_value(a).number, a)
        self.assertTrue(values_match("0430450227", "0430450227"))
        self.assertTrue(values_match("0.47", "0.470"))  # a zero before the decimal point is a value
        # A number a spreadsheet turned into scientific notation never agrees with the original.
        self.assertFalse(values_match("8853522130151", "8.85352E+12"))

    def test_value_rule_fails_on_a_part_number_that_lost_its_leading_zero(self):
        d = pilot_design()
        component(d, "J1")["value"] = "0430450227"
        rows = [r if r[0] != "J1" else ["J1", "1", "430450227", *r[3:]] for r in pilot_bom_rows()]
        run = run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows))
        self.assertEqual(len(failed_subjects(run)), 1)
        self.assertIn("J1", next(iter(failed_subjects(run))))
        self.assertIn("'0430450227' but BOM BASE row 2 says '430450227'", run.failures[0].message)
        # Positive control: the zero kept.
        rows = [r if r[0] != "J1" else ["J1", "1", "0430450227", *r[3:]] for r in pilot_bom_rows()]
        self.assertEqual(failed_subjects(run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, tag="b"))), set())
        # A neighbouring part number one digit away is a difference as well.
        component(d, "J1")["value"] = "2002411732"
        rows = [r if r[0] != "J1" else ["J1", "1", "2002411733", *r[3:]] for r in pilot_bom_rows()]
        self.assertEqual(len(failed_subjects(run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, tag="c")))), 1)


# --------------------------------------------------------------------------- fitting read from BOMs that list fitted parts only

ALTIUM_BOM_HEADER = ["Designator", "Quantity", "Value", "Footprint", "Manufacturer", "MPN"]  # no DNP or Fitted column
FITTING = {"full_bom": "FULL", "declared_by": "A. Engineer", "reason": "Altium variant BOMs list fitted parts only"}


def fitted_only_rows(*left_out: str) -> list[list[str]]:
    """The pilot BOM as Altium writes a variant BOM: no DNP column, and the named parts simply absent.

    R5, which the fixture's schematic marks not fitted, is never listed.
    """
    rows = []
    for row in pilot_bom_rows():
        refs = [r for r in re.split(r"[,\s]+", row[0].replace("C1-C2", "C1,C2")) if r and r not in ("R5", *left_out)]
        if refs:
            rows.append([", ".join(refs), str(len(refs)), *row[2:6]])
    return rows


class FittingFromBomPair(Base):
    """Two BOMs with no DNP column: the design with no variation, and a variant listing fitted parts only."""

    def _inputs(self, boms: dict[str, list[list[str]]], declared: bool = True, design: dict | None = None,
                extra_config: dict | None = None) -> ReviewInputs:
        config = dict(PILOT_CONFIG, **(extra_config or {}))
        if declared:
            config["fitting_from_boms"] = FITTING
        config_obj = config_from_dict(config)
        loaded = []
        for name, rows in boms.items():
            header = BOM_HEADER if rows and len(rows[0]) == len(BOM_HEADER) else ALTIUM_BOM_HEADER
            path = self.ws.write_csv(f"bom_{name}_{len(list(self.ws.root.iterdir()))}.csv", header, rows)
            loaded.append(load_bom_csv(path, name, config_obj.bom_columns, config_obj.dnp_in_value))
        return ReviewInputs(design_from_dict(design or pilot_design()), tuple(loaded), None, config_obj)

    def _pair(self, **kwargs) -> ReviewInputs:
        return self._inputs({"FULL": fitted_only_rows(), "LITE": fitted_only_rows("R1")}, **kwargs)

    def test_fitting_is_read_from_which_bom_lists_a_part(self):
        full, lite = resolve_fitting(self._pair()).boms
        self.assertTrue(full.dnp_known and lite.dnp_known)
        self.assertEqual(dict(full.absent_not_fitted), {"R5": "marked not fitted in the schematic and listed on no BOM"})
        self.assertEqual(dict(lite.absent_not_fitted), {"R1": "listed on full BOM FULL",
                                                        "R5": "marked not fitted in the schematic and listed on no BOM"})
        self.assertEqual((full.absent_unknown, lite.absent_unknown), (frozenset(), frozenset()))
        self.assertIs(lite.dnp_state()["R1"], True)
        self.assertIs(lite.dnp_state()["R6"], False)
        self.assertNotIn("MH1", lite.dnp_state())  # a non-BOM prefix: its fitting is not read from the BOMs
        # Without the declaration nothing is read from absence.
        full, lite = resolve_fitting(self._pair(declared=False)).boms
        self.assertFalse(full.dnp_known or lite.dnp_known)
        self.assertIsNone(lite.dnp_state()["R6"])

    def test_explained_absence_passes_with_a_note_and_only_under_the_declaration(self):
        run = run_one("R-BOM-001", self._pair())
        self.assertEqual(run.outcome, Outcome.PASS)
        notes = {n.subject: n.message for n in run.notes}
        self.assertEqual(set(notes), {"variant:FULL:refdes:R5", "variant:LITE:refdes:R1", "variant:LITE:refdes:R5"})
        self.assertIn("inferred not fitted under the fitting_from_boms declaration (listed on full BOM FULL); not "
                      "independently verified", notes["variant:LITE:refdes:R1"])
        # Control: the same files without the declaration fail on exactly those three absences.
        run = run_one("R-BOM-001", self._pair(declared=False))
        self.assertEqual(failed_subjects(run), set(notes))

    def test_unexplained_absence_still_fails_and_its_fitting_is_unknown(self):
        # C3 is in the netlist, the schematic does not mark it, and no BOM lists it.
        inputs = self._inputs({"FULL": fitted_only_rows("C3"), "LITE": fitted_only_rows("C3", "R1")})
        self.assertEqual(failed_subjects(run_one("R-BOM-001", inputs)),
                         {"variant:FULL:refdes:C3", "variant:LITE:refdes:C3"})
        full, lite = resolve_fitting(inputs).boms
        self.assertEqual((full.absent_unknown, lite.absent_unknown), (frozenset({"C3"}), frozenset({"C3"})))
        self.assertIsNone(lite.dnp_state()["C3"])
        run = run_one("R-VAR-001", inputs)
        self.assertIn("variant:FULL:net:+3V3", indeterminate_subjects(run))  # never assumed fitted
        self.assertNotEqual(run.outcome, Outcome.PASS)

    def test_part_on_a_variant_bom_that_the_full_bom_lacks_fails(self):
        inputs = self._inputs({"FULL": fitted_only_rows("C4"), "LITE": fitted_only_rows()})
        run = run_one("R-BOM-001", inputs)
        self.assertEqual(failed_subjects(run), {"variant:FULL:refdes:C4", "variant:LITE:refdes:C4"})
        by_subject = {r.subject: r for r in run.failures}
        self.assertIn("but not on the full BOM FULL", by_subject["variant:LITE:refdes:C4"].message)
        self.assertEqual(by_subject["variant:LITE:refdes:C4"].context["problem"], "missing_from_full_bom")

    def test_schematic_not_fitted_part_listed_on_the_full_bom_fails(self):
        rows = fitted_only_rows() + [["R5", "1", "0R", "R_0402", "Yageo", "RC0402-0R"]]
        inputs = self._inputs({"FULL": rows, "LITE": fitted_only_rows("R1")})
        run = run_one("R-BOM-005", inputs)  # two BOMs: the declared full BOM is the one compared
        self.assertEqual(failed_subjects(run), {"variant:FULL:refdes:R5"})
        self.assertIn("schematic says DNP, BOM FULL", run.failures[0].message)
        # Positive control: the pair as Altium writes it agrees with the schematic.
        self.assertEqual(run_one("R-BOM-005", self._pair()).outcome, Outcome.PASS)
        # Without the declaration two BOMs still need schematic_dnp_variant.
        self.assertEqual(run_one("R-BOM-005", self._pair(declared=False)).outcome, Outcome.INDETERMINATE)

    def test_variant_rules_run_on_the_fitting_read_from_the_pair(self):
        inputs = self._pair()
        single = run_one("R-VAR-001", inputs)
        self.assertEqual(failed_subjects(single), {"variant:LITE:net:RESET_N"})
        failure = single.failures[0]
        self.assertIn("left with only U2.3 once R1 is not fitted", failure.message)
        self.assertIn("R1 not listed: listed on full BOM FULL", [e.claim for e in failure.evidence])
        self.assertEqual(failure.context["dnp_rows"], ["R1: not on BOM LITE; listed on full BOM FULL"])
        driver = run_one("R-VAR-002", inputs)
        self.assertEqual(failed_subjects(driver), {"variant:LITE:net:RESET_N"})
        self.assertIn(EvidenceKind.BOM, {e.kind for e in driver.failures[0].evidence})
        # Control: without the declaration the variant rules cannot run, and say what is missing.
        undeclared = run_one("R-VAR-001", self._pair(declared=False))
        self.assertEqual(undeclared.outcome, Outcome.INDETERMINATE)
        self.assertIn("no fitting_from_boms declaration", undeclared.indeterminates[0].message)

    def test_option_group_is_judged_from_the_pair(self):
        # EN_SOURCE is exactly one of R5, R6. R5 is never fitted, so a variant without R6 has none.
        inputs = self._inputs({"FULL": fitted_only_rows(), "NO_EN": fitted_only_rows("R6")})
        run = run_one("R-VAR-003", inputs)
        self.assertEqual(failed_subjects(run), {"variant:NO_EN:group:EN_SOURCE"})
        failure = run.failures[0]
        self.assertIn("0 fitted (none)", failure.message)
        self.assertEqual(sorted(e.claim for e in failure.evidence if e.kind is EvidenceKind.BOM),
                         ["R5 not listed: marked not fitted in the schematic and listed on no BOM",
                          "R6 not listed: listed on full BOM FULL"])

    def test_bom_that_states_fitting_itself_is_left_as_loaded(self):
        inputs = self._inputs({"FULL": fitted_only_rows(), "BASE": pilot_bom_rows()})
        before = inputs.boms[1]
        full, base = resolve_fitting(inputs).boms
        self.assertIs(base, before)  # it has a DNP column: nothing is derived for it
        self.assertEqual(base.fitting_basis, "")
        self.assertIs(base.dnp_state()["R5"], True)
        self.assertTrue(full.fitting_basis.endswith("it is the full BOM"))
        again = resolve_fitting(resolve_fitting(inputs))  # applying twice changes nothing
        self.assertEqual(again.boms[0], full)

    def test_declaration_is_validated(self):
        for bad in ({"full_bom": "FULL"}, {"full_bom": "FULL", "declared_by": " ", "reason": "x"},
                    {"full_bom": "FULL", "declared_by": "A", "reason": "x", "extra": 1}, "FULL"):
            with self.assertRaises(ConfigError, msg=bad):
                config_from_dict({"fitting_from_boms": bad})
        config = config_from_dict({"fitting_from_boms": FITTING})
        problems = validate_against_design(config, design_from_dict(pilot_design()), ["BASE", "LITE"])
        self.assertEqual(problems, ["fitting_from_boms names full BOM 'FULL', which is not one of the BOMs supplied: BASE, LITE"])
        self.assertEqual(validate_against_design(config, design_from_dict(pilot_design()), ["FULL", "LITE"]), [])

    def test_declaration_is_part_of_what_a_waiver_rests_on(self):
        declared, undeclared = self._pair(), self._pair(declared=False)
        for rule_id in ("R-BOM-001", "R-BOM-005", "R-VAR-001", "R-VAR-002", "R-VAR-003"):
            self.assertNotEqual(run_one(rule_id, declared).config_digest, run_one(rule_id, undeclared).config_digest, rule_id)
        self.assertEqual(run_one("R-BOM-002", declared).config_digest, run_one("R-BOM-002", undeclared).config_digest)


def protel2_kinds_text() -> str:
    """A Protel netlist 2.0 in which every part carries Altium's Component Kind."""
    def part(ref: str, footprint: str, comment: str, kind: str) -> list[str]:
        return ["[", "DESIGNATOR", ref, "FOOTPRINT", footprint, "PARTTYPE", comment, "DESCRIPTION", "",
                "Component Kind", kind, "", "*", "]"]
    lines = ["PROTEL NETLIST 2.0",
             *part("U7", "SOT23-5", "BUF", "Standard"), *part("R1", "RESC1608", "10k", "Standard"),
             *part("R2", "RESC1608", "10k", "Standard"), *part("R9", "RESC1608", "0R", "Standard (No BOM)"),
             *part("NT1", "NETTIE", "NetTie", "Net Tie (In BOM)"),
             "(", "VCC", "U7-5 BUF-VCC Power", "R1-1 10k-1 Passive", "R2-1 10k-1 Passive", "NT1-1 NetTie-1 Passive", ")",
             "(", "EN", "U7-1 BUF-EN Input", "R1-2 10k-2 Passive", "R9-1 0R-1 Passive", ")",
             "(", "SEL", "U7-2 BUF-SEL Input", "R2-2 10k-2 Passive", "R9-2 0R-2 Passive", "NT1-2 NetTie-2 Passive", ")"]
    return "\r\n".join(lines) + "\r\n"


class AltiumNoBomKind(Base):
    """Altium's component kind 'Standard (No BOM)', read as not fitted only under a declared convention."""

    def _netlist(self, text: str | None = None) -> Path:
        path = self.ws.root / "KINDS.NET"
        path.write_bytes((text or protel2_kinds_text()).encode("cp1252"))
        return path

    def test_kind_is_read_as_fitting_only_when_the_convention_is_declared(self):
        path = self._netlist()
        plain = derive(path, "K", "A")
        self.assertFalse(plain["capabilities"]["schematic_dnp"]["present"])
        self.assertTrue(all("dnp" not in c for c in plain["components"]))
        declared = derive(path, "K", "A", no_bom_means_not_fitted=True)
        self.assertTrue(declared["capabilities"]["schematic_dnp"]["present"])
        self.assertIn("by declared project convention", declared["capabilities"]["schematic_dnp"]["note"])
        dnp = {c["refdes"]: c.get("dnp") for c in declared["components"]}
        # A kind other than the two named is not interpreted: its fitting is not stated.
        self.assertEqual(dnp, {"NT1": None, "R1": False, "R2": False, "R9": True, "U7": False})
        self.assertIs(declared["derivation"]["options"]["no_bom_means_not_fitted"], True)
        design_from_dict(declared)  # still a valid typed design
        self.assertEqual(verify_derivation(declared, path, None), [])
        self.assertNotEqual(verify_derivation(plain | {"components": declared["components"]}, path, None), [])

    def test_convention_leaves_fitting_unstated_where_the_kind_is_not_known(self):
        # The general Protel 2.0 fixture names a kind on U7 only: the others are unstated, and the note says so.
        doc = build_design(parse_protel(protel2_text()), "K", "A", "0" * 64, no_bom_means_not_fitted=True)
        self.assertEqual({c["refdes"]: c.get("dnp") for c in doc["components"]}, {"MH1": None, "R1": None, "U6": None, "U7": False})
        self.assertIn("Fitting is not stated for 3 part(s)", doc["capabilities"]["schematic_dnp"]["note"])
        no_kinds = protel2_text(u7_block=("DESIGNATOR", "U7", "FOOTPRINT", "TSSOP24", "PARTTYPE", "PCA9535APW,118",
                                          "DESCRIPTION", "16-bit I2C expander", "", "*"))
        with self.assertRaises(AltiumParseError) as caught:
            build_design(parse_protel(no_kinds), "K", "A", "0" * 64, no_bom_means_not_fitted=True)
        self.assertIn("no part in the netlist carries it", str(caught.exception))
        original = parse_protel(protel_text(pilot_design()))
        with self.assertRaises(AltiumParseError) as caught:
            build_design(original, "K", "A", "0" * 64, no_bom_means_not_fitted=True)
        self.assertIn("needs a Protel 2.0 netlist", str(caught.exception))

    def test_command_line_run_with_a_bom_pair(self):
        cli = CommandLine("test_list_rules_and_check_coverage")
        cli.ws = self.ws
        netlist, design_path = self._netlist(), self.ws.root / "design.json"
        code, out, err = cli._run(["parse-altium", "--netlist", str(netlist), "--name", "K", "--revision", "A",
                                   "--no-bom-means-not-fitted", "--out", str(design_path)])
        self.assertEqual(code, 0, err)
        self.assertIn("schematic_dnp", out.split("capabilities absent")[0])
        header = ["Designator", "Quantity", "Value", "Footprint", "Manufacturer", "MPN"]
        rows = [["U7", "1", "BUF", "SOT23-5", "TI", "BUF-1"], ["R1, R2", "2", "10k", "RESC1608", "Yageo", "RC-10K"],
                ["NT1", "1", "NetTie", "NETTIE", "n/a", "NT"]]
        full = self.ws.write_csv("full.csv", header, rows)
        lite = self.ws.write_csv("lite.csv", header, [rows[0], ["R2", "1", "10k", "RESC1608", "Yageo", "RC-10K"], rows[2]])
        cfg = self.ws.write_json("cfg.json", {"fitting_from_boms": FITTING, "option_groups": []})
        code, out, err = cli._run(["run", "--design", str(design_path), "--netlist", str(netlist), "--bom", f"FULL={full}",
                                   "--bom", f"LITE={lite}", "--config", str(cfg), "--allow-untraced",
                                   "--out", str(self.ws.root / "runs")])
        self.assertIn(code, (1, 2), out + err)
        run_dir = cli._report_dir(out)
        report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        outcome = {r["rule_id"]: r["outcome"] for r in report["rules"]}
        self.assertEqual(outcome["R-BOM-001"], "pass")
        # NT1 is of a kind the convention does not interpret, so the schematic does not state its fitting:
        # R-BOM-005 is indeterminate on it and on nothing else.
        self.assertEqual(outcome["R-BOM-005"], "indeterminate")
        dnp_rule = next(r for r in report["rules"] if r["rule_id"] == "R-BOM-005")
        self.assertEqual([r["subject"] for r in dnp_rule["results"]], ["variant:FULL:refdes:NT1"])
        self.assertEqual(outcome["R-VAR-001"], "fail")  # EN is left with only U7.1 in LITE: R1 and R9 are not fitted
        markdown = (run_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("**Fitting read from the BOMs:** the BOMs list fitted parts only, and FULL is the design", markdown)
        self.assertIn("Declared by A. Engineer", markdown)
        self.assertIn("BOM LITE lists fitted parts only (declared); compared with full BOM FULL. Inferred not fitted "
                      "under the declaration, not independently verified (2): R1, R9. Fitting unknown (0): none", markdown)
        self.assertIn("BOM FULL lists fitted parts only (declared); it is the full BOM. Inferred not fitted under the "
                      "declaration, not independently verified (1): R9.", markdown)
        # A declaration naming a BOM that was not supplied is refused before anything runs.
        bad = self.ws.write_json("bad.json", {"fitting_from_boms": dict(FITTING, full_bom="BASE")})
        code, _, err = cli._run(["run", "--design", str(design_path), "--netlist", str(netlist), "--bom", f"FULL={full}",
                                 "--config", str(bad), "--allow-untraced", "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 3)
        self.assertIn("fitting_from_boms names full BOM 'BASE'", err)


# --------------------------------------------------------------------------- 1B: ratings against declared operating conditions

RAILS = {"declared_by": "A. Engineer", "rails": [
    {"net": "VIN", "min_v": 9, "max_v": 36, "note": "vehicle supply"},
    {"net": "GND", "min_v": 0, "max_v": 0},
    {"net": "+3V3", "min_v": 3.2, "max_v": 3.4},
]}
POLICY = {"declared_by": "A. Engineer", "reference": "DER-001 rev A", "capacitor_voltage_ratio_max": 0.8}
I2C = {"name": "SENSOR", "scl": ["I2C_SCL"], "sda": ["I2C_SDA"], "mode": "fast"}


def buses(*entries) -> dict:
    return {"declared_by": "A. Engineer", "buses": list(entries)}


def rated_design(c1: str = "50V", r_pull: str = "4.7kR") -> dict:
    """The pilot design with library parameters on its capacitors and resistors."""
    d = pilot_design()
    for ref, volts in (("C1", c1), ("C2", "6.3V"), ("C3", "6.3V"), ("C4", "6.3V")):
        component(d, ref)["parameters"] = {"Voltage Rating": volts, "Capacitance": "10uF"}
    for ref, ohms in (("R1", "10kR"), ("R2", r_pull), ("R3", r_pull), ("R4", "10kO"), ("R5", "0R"), ("R6", "0mR")):
        component(d, ref)["parameters"] = {"Resistance": ohms}
    return d


def rated_config(**extra) -> dict:
    return dict(PILOT_CONFIG, rail_voltages=RAILS, derating_policy=POLICY, i2c_buses=buses(I2C), **extra)


class Ratings(Base):
    def test_library_text_is_read_strictly(self):
        for text, volts in (("100V", 100.0), ("100 V", 100.0), ("6.3V", 6.3), ("2 kV", 2000.0), ("450 V", 450.0), ("16VDC", 16.0)):
            self.assertEqual(parse_volts(text), volts, text)
        for text in ("100", "100VAC", "abc", "", "1e3V"):
            self.assertIsNone(parse_volts(text), text)
        for text, ohms in (("10kR", 1e4), ("10kO", 1e4), ("33R", 33.0), ("2.2Ohm", 2.2), ("0mR", 0.0), ("240KO", 240e3),
                           ("1mR", 1e-3), ("4.7 kΩ", 4700.0), ("1MR", 1e6)):
            self.assertAlmostEqual(parse_ohms(text), ohms, msg=text)
        for text in ("10k", "4k7", "10", "ten ohms", ""):  # no unit, or a letter as the decimal point: not read
            self.assertIsNone(parse_ohms(text), text)
        value, why = read_parameter({"Voltage Rating": "50V", "Voltage": "25V"}, VOLTAGE_PARAMETERS, parse_volts)
        self.assertIsNone(value)
        self.assertIn("parameters disagree", why)
        self.assertEqual(read_parameter({"Voltage Rating": "50V", "Voltage": "50 V"}, VOLTAGE_PARAMETERS, parse_volts)[0], 50.0)
        self.assertIn("no ", read_parameter({}, VOLTAGE_PARAMETERS, parse_volts)[1])

    def test_capacitor_above_its_rating_and_above_the_policy_limit(self):
        over = run_one("R-DER-001", build_inputs(self.ws, rated_design("25V"), config=rated_config()))
        self.assertEqual(failed_subjects(over), {"refdes:C1"})
        self.assertIs(over.failures[0].severity, Severity.HIGH)
        self.assertIn("up to 36 V across a 25 V capacitor, 144% of rating (above the rating)", over.failures[0].message)
        derated = run_one("R-DER-001", build_inputs(self.ws, rated_design("40V"), config=rated_config(), tag="b"))
        self.assertEqual(failed_subjects(derated), {"refdes:C1"})
        self.assertIs(derated.failures[0].severity, Severity.MEDIUM)
        self.assertIn("90% of rating (policy limit 80%)", derated.failures[0].message)
        self.assertEqual({e.kind for e in derated.failures[0].evidence}, {EvidenceKind.NETLIST, EvidenceKind.CONFIG})
        self.assertIn("Voltage Rating = '40V'", derated.failures[0].evidence[0].claim)
        # Positive control: 36 V on a 50 V part is 72%, inside the limit; the 3.4 V rail on 6.3 V parts is 54%.
        ok = run_one("R-DER-001", build_inputs(self.ws, rated_design("50V"), config=rated_config(), tag="c"))
        self.assertEqual(ok.outcome, Outcome.PASS)
        self.assertEqual(ok.evaluated, frozenset({"refdes:C1", "refdes:C2", "refdes:C3", "refdes:C4"}))

    def test_nothing_is_assumed_about_voltage_rating_or_policy(self):
        d = rated_design()
        for missing in ("rail_voltages", "derating_policy"):
            cfg = rated_config()
            del cfg[missing]
            run = run_one("R-DER-001", build_inputs(self.ws, d, config=cfg, tag=missing))
            self.assertEqual(run.outcome, Outcome.INDETERMINATE)
            self.assertIn(f"{missing} not declared", run.reason)
        # A capacitor on a net of undeclared voltage is not judged, and the net is named.
        d = rated_design()
        add_part(d, "C9", passive2())
        component(d, "C9")["parameters"] = {"Voltage Rating": "6.3V"}
        next(n for n in d["nets"] if n["name"] == "RESET_N")["nodes"].append({"refdes": "C9", "pin": "1"})
        next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": "C9", "pin": "2"})
        run = run_one("R-DER-001", build_inputs(self.ws, d, config=rated_config(), tag="n"))
        self.assertEqual(indeterminate_subjects(run), {"net:RESET_N"})
        self.assertIn("capacitors not judged: C9", run.indeterminates[0].message)
        self.assertNotIn("refdes:C9", run.evaluated)
        self.assertNotEqual(run.outcome, Outcome.PASS)
        # A rating that is missing, unreadable or stated twice differently is indeterminate, never passed.
        for parameters, expected in (({}, "no 'Voltage Rating (DC)'"), ({"Voltage Rating": "fifty"}, "cannot read"),
                                     ({"Voltage Rating": "50V", "Voltage Rating (DC)": "100V"}, "parameters disagree")):
            d = rated_design()
            component(d, "C1")["parameters"] = parameters
            run = run_one("R-DER-001", build_inputs(self.ws, d, config=rated_config(), tag="r"))
            self.assertEqual(indeterminate_subjects(run), {"refdes:C1"}, parameters)
            self.assertIn(expected, run.indeterminates[0].message)
        # Without the library parameters in the export the rule is refused, not run on nothing.
        d = rated_design()
        d["capabilities"]["component_parameters"] = {"present": False, "note": "not exported"}
        self.assertEqual(run_one("R-DER-001", build_inputs(self.ws, d, config=rated_config(), tag="u")).outcome, Outcome.UNSUPPORTED)

    def test_stress_uses_both_ends_of_both_ranges(self):
        d = rated_design()
        add_part(d, "C9", passive2())
        component(d, "C9")["parameters"] = {"Voltage Rating": "25V"}
        add_net(d, "POS", "C9.1", "J1.1")
        add_net(d, "NEG", "C9.2", "J1.2")
        d["nets"] = [n for n in d["nets"] if n["name"] not in ("VIN", "GND")] + [
            {"name": "VIN", "kind": "power", "nodes": [{"refdes": "U1", "pin": "1"}, {"refdes": "C1", "pin": "1"}, {"refdes": "R6", "pin": "1"}]},
            {"name": "GND", "kind": "ground", "nodes": [n for n in pilot_design()["nets"][1]["nodes"] if n != {"refdes": "J1", "pin": "2"}]}]
        cfg = rated_config()
        cfg["rail_voltages"] = dict(RAILS, rails=RAILS["rails"] + [{"net": "POS", "min_v": 11, "max_v": 13},
                                                                    {"net": "NEG", "min_v": -13, "max_v": -11}])
        run = run_one("R-DER-001", build_inputs(self.ws, d, config=cfg))
        self.assertIn("refdes:C9", failed_subjects(run))
        self.assertEqual(next(r for r in run.failures if r.subject == "refdes:C9").context["stress_v"], 26.0)

    def _bus(self, design=None, bom_rows=None, tag="", **bus) -> object:
        cfg = rated_config()
        cfg["i2c_buses"] = buses(dict(I2C, **bus))
        return run_one("R-I2C-001", build_inputs(self.ws, design or rated_design(), bom_rows, cfg, tag=tag))

    def test_pull_up_against_rise_time_and_sink_current(self):
        # 4.7 k to a 3.4 V rail in fast mode: strong enough to sink (minimum 1 k), and good for 75 pF.
        unknown = self._bus()
        self.assertEqual(unknown.outcome, Outcome.INDETERMINATE)
        self.assertEqual(indeterminate_subjects(unknown), {"variant:BASE:bus:SENSOR:SCL", "variant:BASE:bus:SENSOR:SDA"})
        self.assertIn("pull-up is 4.7 k (R3)", unknown.indeterminates[0].message)
        self.assertIn("up to 75 pF; the bus capacitance is not declared", unknown.indeterminates[0].message)
        self.assertEqual(self._bus(capacitance_pf=50, tag="a").outcome, Outcome.PASS)
        weak = self._bus(capacitance_pf=200, tag="b")
        self.assertEqual(failed_subjects(weak), {"variant:BASE:bus:SENSOR:SCL", "variant:BASE:bus:SENSOR:SDA"})
        self.assertIn("at 200 pF, fast mode needs 1.77 k or less to meet the 300 ns rise time", weak.failures[0].message)
        self.assertEqual(self._bus(capacitance_pf=200, mode="standard", tag="c").outcome, Outcome.PASS)  # 1000 ns allows 5.9 k
        strong = self._bus(rated_design(r_pull="470R"), capacitance_pf=50, tag="d")
        self.assertEqual(len(failed_subjects(strong)), 2)
        self.assertIn("pull-up is 470 ohm (R3); fast mode needs at least 1 k", strong.failures[0].message)
        self.assertEqual(self._bus(rated_design(r_pull="470R"), capacitance_pf=50, mode="fast_plus", tag="e").outcome,
                         Outcome.PASS)  # 20 mA sink allows 150 ohm

    def test_pull_ups_in_parallel_and_series_resistors_inside_the_line(self):
        d = rated_design()
        add_part(d, "R7", passive2())
        component(d, "R7")["parameters"] = {"Resistance": "10kR"}
        add_part(d, "R8", passive2())
        component(d, "R8")["parameters"] = {"Resistance": "33R"}
        next(n for n in d["nets"] if n["name"] == "+3V3")["nodes"].append({"refdes": "R7", "pin": "1"})
        add_net(d, "SDA_B", "R7.2", "R8.2")  # a second segment of SDA behind a 33 ohm series resistor
        next(n for n in d["nets"] if n["name"] == "I2C_SDA")["nodes"].append({"refdes": "R8", "pin": "1"})
        rows = pilot_bom_rows() + [["R7", "1", "10k", "R_0402", "Yageo", "RC-10K", ""], ["R8", "1", "33R", "R_0402", "Yageo", "RC-33R", ""]]
        run = self._bus(d, rows, sda=["I2C_SDA", "SDA_B"])
        sda = next(r for r in run.indeterminates if r.subject.endswith(":SDA"))
        self.assertEqual(sda.context["pullups"], ["R2", "R7"])  # R8 joins the two segments and is not a pull-up
        self.assertAlmostEqual(sda.context["r_effective_ohm"], 1 / (1 / 4700 + 1 / 10000), places=2)
        # Declared as one segment only, the series resistor's far side is not on the line, and R8 is not a rail pull-up.
        alone = self._bus(d, rows, tag="b")
        self.assertEqual(next(r for r in alone.indeterminates if r.subject.endswith(":SDA")).context["pullups"], ["R2"])

    def test_pull_up_not_fitted_in_a_variant(self):
        rows = [r for r in pilot_bom_rows() if not r[0].startswith("R2")]
        rows += [["R2", "1", "4.7k", "R_0402", "Yageo", "RC0402-4K7", ""], ["R3", "1", "4.7k", "R_0402", "Yageo", "RC0402-4K7", "DNP"]]
        run = self._bus(bom_rows=rows, capacitance_pf=50)
        self.assertEqual(failed_subjects(run), {"variant:BASE:bus:SENSOR:SCL"})
        failure = run.failures[0]
        self.assertIs(failure.severity, Severity.HIGH)
        self.assertIn("has no pull-up fitted (R3 not fitted)", failure.message)
        self.assertIn(EvidenceKind.BOM, {e.kind for e in failure.evidence})
        # A pull-up whose resistance the library does not state is indeterminate, never ignored.
        unread = self._bus(rated_design(r_pull="about 5k"), capacitance_pf=50, tag="u")
        self.assertEqual(len(indeterminate_subjects(unread)), 2)
        self.assertIn("resistance not established for R3 (cannot read Resistance = 'about 5k')", unread.indeterminates[0].message)

    def test_device_cut_off_by_an_unfitted_series_resistor(self):
        # U3's SDA pin sits behind a 33 ohm series resistor R8; the pull-up R2 is on the MCU side.
        d = rated_design()
        add_part(d, "R8", passive2())
        component(d, "R8")["parameters"] = {"Resistance": "0R"}
        sda = next(n for n in d["nets"] if n["name"] == "I2C_SDA")
        sda["nodes"] = [n for n in sda["nodes"] if n["refdes"] != "U3"] + [{"refdes": "R8", "pin": "1"}]
        add_net(d, "SDA_B", "R8.2", "U3.3")
        base = [r for r in pilot_bom_rows()]
        fitted = self._bus(d, base + [["R8", "1", "33R", "R_0402", "Yageo", "RC-33R", ""]], sda=["I2C_SDA", "SDA_B"],
                           capacitance_pf=50)
        self.assertEqual(fitted.outcome, Outcome.PASS)  # one segment: R2 pulls both nets up
        cut = self._bus(d, base + [["R8", "1", "33R", "R_0402", "Yageo", "RC-33R", "DNP"]], sda=["I2C_SDA", "SDA_B"],
                        capacitance_pf=50, tag="b")
        self.assertEqual(failed_subjects(cut), {"variant:BASE:bus:SENSOR:SDA:segment:SDA_B"})
        failure = cut.failures[0]
        self.assertIs(failure.severity, Severity.HIGH)
        self.assertIn("segment SDA_B (U3.3) has no pull-up fitted (cut off from the rest of the line: R8 not fitted)",
                      failure.message)
        self.assertIn("variant:BASE:bus:SENSOR:SDA", cut.evaluated)  # the MCU side still has its pull-up and passes
        # A test point alone behind an open link is not a device: nothing to fail.
        d2 = rated_design()
        add_part(d2, "R8", passive2())
        component(d2, "R8")["parameters"] = {"Resistance": "33R"}
        add_part(d2, "TP1", _pins(("1", None, "passive")))
        next(n for n in d2["nets"] if n["name"] == "I2C_SDA")["nodes"].append({"refdes": "R8", "pin": "1"})
        add_net(d2, "SDA_B", "R8.2", "TP1.1")
        rows = base + [["R8", "1", "33R", "R_0402", "Yageo", "RC-33R", "DNP"], ["TP1", "1", "TP", "TP", "x", "TP-1", ""]]
        self.assertEqual(self._bus(d2, rows, sda=["I2C_SDA", "SDA_B"], capacitance_pf=50, tag="c").outcome, Outcome.PASS)

    def test_bus_declarations(self):
        cfg = rated_config()
        del cfg["i2c_buses"]
        run = run_one("R-I2C-001", build_inputs(self.ws, rated_design(), config=cfg))
        self.assertEqual(run.outcome, Outcome.INDETERMINATE)
        cfg["i2c_buses"] = buses()
        self.assertEqual(run_one("R-I2C-001", build_inputs(self.ws, rated_design(), config=cfg, tag="b")).outcome,
                         Outcome.NOT_APPLICABLE)
        for bad in (buses(dict(I2C, mode="turbo")), buses(dict(I2C, scl=[])), buses(dict(I2C, sda=["I2C_SCL"])),
                    buses(I2C, I2C), buses(dict(I2C, capacitance_pf=0)), [I2C], {"buses": [I2C]}, "none"):
            with self.assertRaises(ConfigError, msg=bad):
                config_from_dict({"i2c_buses": bad})
        for bad in ({"rails": []}, {"declared_by": "A", "rails": [{"net": "X", "min_v": 5, "max_v": 3}]},
                    {"declared_by": "A", "rails": [{"net": "X", "min_v": 0, "max_v": 1}, {"net": "X", "min_v": 0, "max_v": 1}]},
                    {"declared_by": "A", "rails": [{"net": "X", "min_v": "0", "max_v": 1}]}):
            with self.assertRaises(ConfigError, msg=bad):
                config_from_dict({"rail_voltages": bad})
        for bad in ({"declared_by": "A", "reference": "r", "capacitor_voltage_ratio_max": 1.2},
                    {"declared_by": "A", "capacitor_voltage_ratio_max": 0.8}, {"reference": "r", "capacitor_voltage_ratio_max": 0.8}):
            with self.assertRaises(ConfigError, msg=bad):
                config_from_dict({"derating_policy": bad})
        config = config_from_dict({"rail_voltages": {"declared_by": "A", "rails": [{"net": "NOPE", "min_v": 0, "max_v": 1}]},
                                   "i2c_buses": buses(dict(I2C, scl=["MISSING"]))})
        self.assertEqual(validate_against_design(config, design_from_dict(pilot_design()), []),
                         ["rail_voltages names net 'NOPE', which is not in the design",
                          "i2c_buses 'SENSOR' names net 'MISSING', which is not in the design"])

    def test_rule_lists_and_run_identifier(self):
        self.assertEqual([(r.rule_id, r.version) for r in RULES_1B], [("R-DER-001", "1.0.0"), ("R-I2C-001", "1.3.0"),
                                                                 ("R-PIN-001", "0.3.0"), ("R-LIM-001", "0.3.0"), ("R-CONN-004", "0.4.0")])
        self.assertEqual(RULES, RULES_1A + RULES_1B)
        self.assertEqual(RULESET_RUN_ID, f"{RULESET_ID}+1B-2026-11-30-d7")

    def test_part_parameters_come_from_the_edif_export_and_are_cross_checked(self):
        netlist = self.ws.root / "KINDS.NET"
        netlist.write_bytes(protel2_kinds_text().encode("cp1252"))
        plain = derive(netlist, "K", "A")
        # The Protel 2.0 netlist does not list every parameter, so on its own it does not grant the capability.
        self.assertFalse(plain["capabilities"]["component_parameters"]["present"])
        self.assertIn("--edif", plain["capabilities"]["component_parameters"]["note"])
        kinds = {"R9": "Standard (No BOM)", "NT1": "Net Tie (In BOM)"}
        refs = [c["refdes"] for c in plain["components"]]

        def edf(name: str, properties) -> Path:
            path = self.ws.root / name
            path.write_bytes(edif_text(plain, properties=properties).encode("cp1252"))
            return path

        agreeing = edf("a.EDF", {r: {"Component Kind": kinds.get(r, "Standard"), "Voltage Rating": "50V"} for r in refs})
        doc = derive(netlist, "K", "A", edif_path=agreeing)
        self.assertTrue(doc["capabilities"]["component_parameters"]["present"])
        self.assertIn("Every parameter both exports state agrees", doc["capabilities"]["component_parameters"]["note"])
        r9 = next(c for c in doc["components"] if c["refdes"] == "R9")["parameters"]
        self.assertEqual(r9["Voltage Rating"], "50V")              # in the EDIF only
        self.assertEqual(r9["Component Kind"], "Standard (No BOM)")  # in both, the same
        self.assertEqual(r9["Lead Spacing"], '0.394" (10.00mm)')    # an unescaped quote survives
        self.assertNotIn("UniqueId", r9)                            # export bookkeeping, not a part attribute
        self.assertEqual(doc["derivation"]["inputs"]["edif_parameters"], sha256_file(agreeing))
        self.assertEqual(design_from_dict(doc).components["U7"].parameters["Component Kind"], "Standard")
        self.assertEqual(verify_derivation(doc, netlist, None, agreeing), [])
        self.assertIn("supply it", verify_derivation(doc, netlist, None)[0])
        # Connectivity is untouched by the EDIF: nets are the same with and without it.
        self.assertEqual(doc["nets"], plain["nets"])
        # A parameter the two exports state differently is dropped and listed, never chosen between.
        differing = edf("b.EDF", {})  # every kind "Standard": R9 and NT1 now disagree with the netlist
        doc = derive(netlist, "K", "A", no_bom_means_not_fitted=True, edif_path=differing)
        note = doc["capabilities"]["component_parameters"]["note"]
        self.assertIn("2 parameter(s) differ", note)
        self.assertIn("R9 'Component Kind' (netlist 'Standard (No BOM)', EDIF 'Standard')", note)
        r9 = next(c for c in doc["components"] if c["refdes"] == "R9")
        self.assertNotIn("Component Kind", r9["parameters"])
        self.assertNotIn("dnp", r9)  # so the convention states nothing about R9
        self.assertIn("Fitting is not stated for 2 part(s)", doc["capabilities"]["schematic_dnp"]["note"])
        # Exports of different designs are refused.
        fewer = copy.deepcopy(plain)
        fewer["components"] = [c for c in fewer["components"] if c["refdes"] != "R2"]
        fewer["nets"] = [{**n, "nodes": [x for x in n["nodes"] if x["refdes"] != "R2"]} for n in fewer["nets"]]
        other = self.ws.root / "c.EDF"
        other.write_bytes(edif_text(fewer).encode("cp1252"))
        with self.assertRaises(AltiumParseError) as caught:
            derive(netlist, "K", "A", edif_path=other)
        self.assertIn("do not hold the same parts (netlist only: R2", str(caught.exception))
        bad = copy.deepcopy(doc)
        bad["components"][0]["parameters"] = {"Voltage": 50}
        with self.assertRaises(DesignSchemaError):
            design_from_dict(bad)

    def test_pull_up_to_a_rail_that_can_be_off_still_counts(self):
        cfg = rated_config()
        cfg["rail_voltages"] = dict(RAILS, rails=[dict(r, min_v=0) for r in RAILS["rails"]])
        cfg["i2c_buses"] = buses(dict(I2C, capacitance_pf=50))
        self.assertEqual(run_one("R-I2C-001", build_inputs(self.ws, rated_design(), config=cfg)).outcome, Outcome.PASS)


# --------------------------------------------------------------------------- third layer (trial): buck design calculations

PARTS = SKILL_ROOT / "parts_library"
EXAMPLE_STAGE = SKILL_ROOT / "references" / "examples" / "buck_stage_example.json"
#: A reviewed statement that a gate-charge maximum is guaranteed over the stage's conditions (round 14, A-92).
#: It belongs to the stage and states what it covers in numbers (round 15, point 10).
QG_ENVELOPE = {"reviewed_by": "test engineer", "evidence": "datasheet rev B, figure 12", "vgs_v": 10.0, "vds_v": 80.0,
               "id_a": 30.0, "tj_min_c": -55.0, "tj_max_c": 150.0}


def reviewed_envelope(stage: dict) -> None:
    """Give a buck stage its junction temperature range and a reviewed gate-charge envelope that covers it."""
    stage["intent"]["junction_temperature_c"] = {"min": -40.0, "max": 125.0, "basis": "assumption", "source": "test"}
    stage["intent"]["gate_charge_envelope"] = dict(QG_ENVELOPE)
#: What a reviewed application limit says besides the name of its reviewer (round 14, point 6).
LIMIT_REVIEW = {"evidence": "thermal report TR-1", "conditions": "70 C ambient, still air"}


class BuckCalculation(Base):
    def _verdicts(self, change=None) -> dict[str, object]:
        stage = buck.load_stage(EXAMPLE_STAGE, PARTS)
        if change:
            change(stage)
        return {c.ident: c for c in buck.review(stage)}

    def test_formulas(self):
        self.assertAlmostEqual(buck.duty(12, 48), 0.25)
        self.assertAlmostEqual(buck.ripple_pp(12, 48, 3.3e-6, 500e3), 12 * 0.75 / (3.3e-6 * 500e3))
        self.assertAlmostEqual(buck.ripple_pp(5, 12, 10e-6, 400e3), 5 * (7 / 12) / 4.0)
        low, mid, high = buck.frequency_bracket([[9520.0, 2.2e6], [97600.0, 220e3], [220000.0, 100e3]], 41200.0, 0.01)
        self.assertAlmostEqual(low, 9520 * 2.2e6 / (41200 * 1.01))
        self.assertAlmostEqual(high, 220000 * 100e3 / (41200 * 0.99))
        self.assertTrue(low < mid < high)
        self.assertTrue(500e3 < mid < 540e3)

    def test_example_stage_numbers_are_reproduced_by_hand(self):
        checks = self._verdicts()
        by_verdict = {v: sorted(i for i, c in checks.items() if c.verdict == v) for v in (buck.FINDING, buck.VERIFY, buck.CANNOT)}
        self.assertEqual(by_verdict, {buck.FINDING: ["C-5"],
                                      buck.VERIFY: ["C-1", "D-1", "F-1", "I-1", "I-2", "I-3", "L-1", "L-2", "Q-2"],
                                      buck.CANNOT: ["C-3", "C-4", "N-3", "Q-3"]})
        # What is left as OK is static or nominal: set point, strap, enable divider, pin and part voltages.
        self.assertEqual(sorted(i for i, c in checks.items() if c.verdict == buck.OK),
                         ["C-2", "M-1", "N-2", "P-1", "P-2", "P-3", "Q-1", "V-1"])
        # Current limit: 49 / 60 / 73 mV across 3 mohm, 1% resistor.
        self.assertEqual(dict(checks["I-1"].numbers)["Peak current limit, min / typ / max"], "16.2 / 20.0 / 24.6 A")
        # Set point: 0.8 V x (1 + 140 k / 10 k).
        self.assertEqual(dict(checks["V-1"].numbers)["Set point, typical"], "12.000 V")
        # Ripple at 28 V in with 4.7 uH at the frequency 41.2 k gives.
        _, f_mid, _ = buck.frequency_bracket([[9520.0, 2.2e6], [97600.0, 220e3], [220000.0, 100e3]], 41200.0, 0.01)
        expected = 12 * (1 - 12 / 28) / (4.7e-6 * f_mid)
        self.assertIn(f"{expected:.2f} A peak to peak", dict(checks["L-1"].numbers)["Ripple at nominal input"])
        # The 63 V electrolytic on a 60 V input is 95% of rating: the one finding.
        self.assertIn("C10 is a 63 V aluminium electrolytic part at 95% of rating", checks["C-5"].summary)
        # EN divider 100 k over 10 k: turn-on at 11 V, below the 18 V minimum input.
        self.assertIn("turns the stage on at 11.0 V", checks["N-2"].summary)

    def test_each_limit_can_be_broken(self):
        def pullup(s):
            s["netlist"]["pg_pullup"]["rail_v"] = 12.0
        self.assertEqual(self._verdicts(pullup)["P-1"].verdict, buck.FINDING)

        def shunt(s):
            s["netlist"]["r_shunt_ohm"]["value"] = 0.005  # lowest limit 9.7 A, below the 10 A load
        self.assertEqual(self._verdicts(shunt)["I-1"].verdict, buck.FINDING)

        def small_shunt(s):
            s["netlist"]["r_shunt_ohm"]["value"] = 0.002  # highest limit 36.9 A against 26 A / 35 A saturation
        self.assertEqual(self._verdicts(small_shunt)["I-2"].verdict, buck.FINDING)

        def both(s):
            s["netlist"]["mode_straps"]["fitted_by_build"] = {"A": ["R6"], "B": ["R6", "R7"]}
        self.assertEqual(self._verdicts(both)["M-1"].verdict, buck.FINDING)
        self.assertIn("Both are fitted in B", self._verdicts(both)["M-1"].summary)

        def neither(s):
            s["netlist"]["mode_straps"]["fitted_by_build"] = {"A": []}
        self.assertEqual(self._verdicts(neither)["M-1"].verdict, buck.VERIFY)

        def late_enable(s):
            s["netlist"]["en_network"]["r_bottom_ohm"] = 4700.0  # turn-on at 22.3 V, above the 18 V minimum
        self.assertEqual(self._verdicts(late_enable)["N-2"].verdict, buck.FINDING)

        def vccx(s):
            s["netlist"]["vccx_rail_v"]["value"] = 12.0
        self.assertEqual(self._verdicts(vccx)["P-2"].verdict, buck.FINDING)

        def high_input(s):
            s["intent"]["vin_max_v"]["value"] = 90.0  # 90% of the 100 V MOSFETs
        self.assertEqual(self._verdicts(high_input)["Q-1"].verdict, buck.FINDING)

        def no_rating(s):
            for part in s["output_capacitors"]["parts"]:
                part["ripple_a_rms"] = None
        self.assertEqual(self._verdicts(no_rating)["C-1"].verdict, buck.CANNOT)

    def test_part_records_are_required_and_reported_as_unverified(self):
        stage = buck.load_stage(EXAMPLE_STAGE, PARTS)
        self.assertEqual(sorted(stage["_records"]), ["EEHZK1E471P", "IAUCN10S7L040", "IHLP6767GZER4R7M5A", "LM5148-Q1"])
        self.assertTrue(all(who is None for who in stage["_records"].values()))
        markdown = buck.to_markdown(stage, buck.review(stage))
        self.assertIn("| LM5148-Q1 | NOT VERIFIED: extracted by a model from the datasheet |", markdown)
        self.assertEqual(stage["inductor"]["part"], "L1 IHLP6767GZER4R7M5A")  # the stage's own label is kept
        self.assertEqual(stage["inductor"]["i_sat_20pct_a"]["value"], 26.0)   # the record's values are merged in
        with self.assertRaises(buck.StageError) as caught:
            buck.load_stage(EXAMPLE_STAGE, self.ws.root)  # an empty library
        self.assertIn("part record 'LM5148-Q1' not usable", str(caught.exception))
        bad = self.ws.write_json("bad_stage.json", {"schema": "something else"})
        with self.assertRaises(buck.StageError):
            buck.load_stage(bad, PARTS)
        for record in sorted(PARTS.glob("*.json")):  # every shipped record names its datasheet and a source per value
            doc = json.loads(record.read_text(encoding="utf-8"))
            self.assertEqual(doc["schema"], "hwreview.part/1", record.name)
            self.assertTrue(doc["datasheet"]["url"].startswith("https://"), record.name)
            self.assertIn("verified_by", doc)
            sources = [v for v in doc["values"].values() if isinstance(v, dict)] or [doc["values"]]
            self.assertTrue(all("source" in v for v in sources), record.name)

    def test_command_line(self):
        cli = CommandLine("test_list_rules_and_check_coverage")
        cli.ws = self.ws
        out_path = self.ws.root / "review.md"
        code, out, err = cli._run(["calc-buck", "--stage", str(EXAMPLE_STAGE), "--parts", str(PARTS), "--out", str(out_path)])
        self.assertEqual(code, 0, err)
        self.assertIn("**1 findings, 9 to verify, 4 could not be judged, 8 within limits.**", out_path.read_text(encoding="utf-8"))
        self.assertEqual(len(json.loads(out_path.with_suffix(".json").read_text(encoding="utf-8"))), 22)
        code, _, err = cli._run(["calc-buck", "--stage", str(EXAMPLE_STAGE), "--parts", str(self.ws.root), "--out", str(out_path)])
        self.assertEqual(code, 3)
        self.assertIn("cannot review the stage", err)


# --------------------------------------------------------------------------- review round 9 (A-53 to A-63)


class Round9Layer1(Base):
    """Astra's round 9 reproductions for the frozen rules, each with a positive control."""

    def test_a53_identifiers_are_compared_whole_and_values_exactly(self):
        # A part number is not a value, however it is spelled.
        for a, b in (("2002411732", "2002411733R"), ("1234/A", "1234/B"), ("100nF", "0.1uF"), ("4N25", "4.25nF")):
            self.assertFalse(values_match(a, b, identifier=True), (a, b))
        self.assertTrue(values_match("lm5148 QRGY", "LM5148  qrgy", identifier=True))  # case and spacing only
        # As values: exact decimals, so a suffix does not bring a tolerance back.
        self.assertFalse(values_match("2002411732", "2002411733R"))
        self.assertFalse(values_match("10000001", "10.000002M"))
        for a, b in (("4700", "4.7k"), ("0.1uF", "100nF"), ("10k 1/4W", "10k 0.25W"), ("2R2", "2.2")):
            self.assertTrue(values_match(a, b, letter_point=True), (a, b))
        # Text neither value explains, different on the two sides, is not shown to be the same thing.
        differing = compare_values("100n X", "100n Y", ("netlist", "BOM"))
        self.assertIsNone(differing.match)
        self.assertIn("text not interpreted differs ('X' in netlist, 'Y' in BOM)", differing.reason)
        # "1234/A" reads as 1234 A; against "1234/B" the unit on one side faces unread text on the other.
        lettered = compare_values("1234/A", "1234/B", ("netlist", "BOM"))
        self.assertIsNone(lettered.match)
        self.assertIn("one side states a unit (A) where BOM has text that was not interpreted ('B')", lettered.reason)
        self.assertTrue(values_match("4.7 kΩ", "4700"))  # a unit on one side only, and no stray text: still a match
        self.assertTrue(values_match("1234/A", "1234/a"))        # the same text: still a match, with a note
        self.assertTrue(values_match("100nF", "100nF AEC-Q200"))  # stated on one side only: a note, as before

    def test_a53_value_rule_treats_non_passive_parts_as_identifiers(self):
        d = pilot_design()
        component(d, "J1")["value"] = "2002411732"
        rows = [r if r[0] != "J1" else ["J1", "1", "2002411733R", *r[3:]] for r in pilot_bom_rows()]
        run = run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows))
        self.assertEqual(failed_subjects(run), {"variant:BASE:refdes:J1"})
        # Positive control: a resistor's value is still a value (4k7 against 4.7k in the fixture).
        clean = run_one("R-BOM-003", build_inputs(self.ws, tag="b"))
        self.assertIn("variant:BASE:refdes:R2", clean.evaluated)
        self.assertEqual(failed_subjects(clean), set())
        # A regulator "value" written two ways is two identifiers, not one voltage.
        component(d, "U1")["value"] = "3.3V"
        rows = [r if r[0] != "U1" else ["U1", "1", "3V3", *r[3:]] for r in pilot_bom_rows()]
        self.assertIn("variant:BASE:refdes:U1", failed_subjects(run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, tag="c"))))

    def test_a54_part_missing_from_a_bom_that_states_fitting_is_unknown(self):
        rows = [r if not r[0].startswith("R1") else ["R4", "1", *r[2:]] for r in pilot_bom_rows()]  # R1's row is gone
        for config in (dict(PILOT_CONFIG, fitting_from_boms={"full_bom": "BASE", "declared_by": "A", "reason": "x"}), PILOT_CONFIG):
            inputs = build_inputs(self.ws, bom_rows=rows, config=config, tag=str(len(config)))
            self.assertIsNone(resolve_fitting(inputs).boms[0].dnp_state()["R1"])
            driver = run_one("R-VAR-002", inputs)
            self.assertIn("variant:BASE:net:RESET_N", indeterminate_subjects(driver))  # was a pass
            self.assertIn("driven only if parts with unknown fitting are fitted: R1", driver.indeterminates[0].message)
            self.assertIn("variant:BASE:net:RESET_N", indeterminate_subjects(run_one("R-VAR-001", inputs)))
            self.assertEqual(failed_subjects(run_one("R-BOM-001", inputs)), {"variant:BASE:refdes:R1"})
        # Positive control: with R1 listed, RESET_N is judged and passes.
        clean = run_one("R-VAR-002", build_inputs(self.ws, tag="ok"))
        self.assertIn("variant:BASE:net:RESET_N", clean.evaluated)
        self.assertEqual(clean.outcome, Outcome.PASS)
        # A non-BOM prefix (fiducial, mounting hole) is not expected on a BOM and stays out of it.
        self.assertNotIn("MH1", resolve_fitting(build_inputs(self.ws, tag="mh")).boms[0].dnp_state())

    def test_a55_edif_design_root_must_be_the_cell_that_holds_the_design(self):
        good = edif_text(pilot_design())
        self.assertEqual(len(parse_altium_edif(good).nets), 11)
        root = "    (cellRef Top_SchDoc\n      (libraryRef SHEET_LIB)"
        self.assertEqual(good.count(root), 1)
        cases = {
            "which is not the cell holding the connectivity": good.replace(root, "    (cellRef CELL_U1\n      (libraryRef COMPONENT_LIB)"),
            "which is not defined": good.replace(root, "    (cellRef Nowhere\n      (libraryRef SHEET_LIB)"),
            "which is not defined'": good.replace(root, "    (cellRef Top_SchDoc\n      (libraryRef COMPONENT_LIB)"),
            "2 design blocks": good.rstrip("\n")[:-1] + "  (design Again\n    (cellRef Top_SchDoc\n      (libraryRef SHEET_LIB)\n    )\n  )\n)\n",
            "refers to view 'otherview'": good.replace("(Instance U1\n            (viewRef NetlistView", "(Instance U1\n            (viewRef OtherView"),
        }
        for expected, text in cases.items():
            self.assertNotEqual(text, good, expected)
            with self.assertRaises(EdifError, msg=expected) as caught:
                parse_altium_edif(text)
            self.assertIn(expected.rstrip("'"), str(caught.exception), expected)
        # Through the rule: the altered file is refused as bad input, so R-VAL-001 cannot pass on it.
        path = self.ws.root / "root.EDF"
        path.write_bytes(cases["which is not the cell holding the connectivity"].encode("cp1252"))
        with self.assertRaises(ConnectivityReportError):
            load_connectivity(path, EdifReport.REGEX)

    def _driver(self, vdd_type: str, vdd_net: str) -> dict:
        """The pilot design with RESET_N driven by U9's output instead of pulled up by R1."""
        d = pilot_design()
        add_part(d, "U9", _pins(("1", "OUT", "output"), ("2", "GND", "power_in"), ("3", "VDD", vdd_type)))
        reset = next(n for n in d["nets"] if n["name"] == "RESET_N")
        reset["nodes"] = [n for n in reset["nodes"] if n["refdes"] != "R1"] + [{"refdes": "U9", "pin": "1"}]
        next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": "U9", "pin": "2"})
        if vdd_net == "VX":
            add_net(d, "VX", "U9.3", "R1.2")
        else:
            next(n for n in d["nets"] if n["name"] == vdd_net)["nodes"].append({"refdes": "U9", "pin": "3"})
            next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": "R1", "pin": "2"})  # keep R1 connected
        return d

    def test_a56_one_recognised_supply_pin_does_not_complete_a_drivers_supply(self):
        rows = pilot_bom_rows() + [["U9", "1", "BUF", "SOT", "TI", "BUF-1", ""]]
        hidden = run_one("R-CONN-002", build_inputs(self.ws, self._driver("passive", "VX"), bom_rows=rows))
        self.assertIn("net:RESET_N", indeterminate_subjects(hidden))  # was a pass
        message = next(r.message for r in hidden.indeterminates if r.subject == "net:RESET_N")
        self.assertIn("passive pin U9.3 is on VX, which is not a declared supply net, and may be a supply input", message)
        # Positive controls: the same pin on a declared, available rail; and the pin typed as a supply.
        for vdd_type in ("passive", "power_in"):
            ok = run_one("R-CONN-002", build_inputs(self.ws, self._driver(vdd_type, "+3V3"), bom_rows=rows, tag=vdd_type))
            self.assertIn("net:RESET_N", ok.evaluated, vdd_type)
            self.assertNotIn("net:RESET_N", failed_subjects(ok) | indeterminate_subjects(ok), vdd_type)
        # The engineer's declaration of the pin stands, as it does for a part with no supply pin listed.
        cfg = dict(PILOT_CONFIG, declared_sources=PILOT_CONFIG.get("declared_sources", []) + [
            {"kind": "pin", "refdes": "U9", "pin": "1", "reason": "supervisor output; VDD is the passive pin"}])
        declared = run_one("R-CONN-002", build_inputs(self.ws, self._driver("passive", "VX"), bom_rows=rows, config=cfg, tag="d"))
        self.assertIn("net:RESET_N", declared.evaluated)

    def test_passive_pin_of_a_multi_pin_part_makes_a_net_unresolved_not_failed(self):
        # An IC status pin the library types as passive may well drive: "no source" is not proven.
        d = pilot_design()
        add_part(d, "U9", _pins(("1", "STAT", "passive"), ("2", "GND", "power_in"), ("3", "VDD", "power_in")))
        add_part(d, "U10", _pins(("1", "IN", "input"), ("2", "GND", "power_in"), ("3", "VDD", "power_in")))
        add_net(d, "STATUS", "U9.1", "U10.1")
        for ref in ("U9", "U10"):
            next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": ref, "pin": "2"})
            next(n for n in d["nets"] if n["name"] == "+3V3")["nodes"].append({"refdes": ref, "pin": "3"})
        run = run_one("R-CONN-002", build_inputs(self.ws, d, report_rows=None))
        self.assertIn("net:STATUS", indeterminate_subjects(run))
        self.assertIn("U9.1 (passive) may drive", next(r.message for r in run.indeterminates if r.subject == "net:STATUS"))
        # Negative control: an input with only a two-pin part on it has no possible source, and still fails.
        d2 = pilot_design()
        add_part(d2, "U10", _pins(("1", "IN", "input"), ("2", "GND", "power_in"), ("3", "VDD", "power_in")))
        add_part(d2, "C9", passive2())
        add_net(d2, "TIMER", "U10.1", "C9.1")
        next(n for n in d2["nets"] if n["name"] == "GND")["nodes"] += [{"refdes": "U10", "pin": "2"}, {"refdes": "C9", "pin": "2"}]
        next(n for n in d2["nets"] if n["name"] == "+3V3")["nodes"].append({"refdes": "U10", "pin": "3"})
        self.assertIn("net:TIMER", failed_subjects(run_one("R-CONN-002", build_inputs(self.ws, d2, report_rows=None, tag="b"))))

    def test_driver_lost_rule_does_not_pass_when_it_judged_no_net_with_inputs(self):
        cfg = {k: v for k, v in PILOT_CONFIG.items() if k not in ("supply_nets", "declared_sources")}
        run = run_one("R-VAR-002", build_inputs(self.ws, config=cfg))  # no rails declared: nothing is driven
        self.assertEqual(run.outcome, Outcome.INDETERMINATE)
        self.assertIn("no net with inputs could be judged", run.reason)
        self.assertTrue(run.skipped)
        # Positive control: with the rails declared the same rule judges the nets and passes.
        self.assertEqual(run_one("R-VAR-002", build_inputs(self.ws, tag="b")).outcome, Outcome.PASS)

    def test_a57_a_parameter_the_exports_dispute_blocks_every_name_for_that_quantity(self):
        merged, differing = merge_parameters({"Voltage Rating": "25V", "Voltage": "50V"}, {"Voltage Rating": "50V", "Voltage": "50V"})
        self.assertEqual((merged, [name for name, _a, _b in differing]), ({"Voltage": "50V"}, ["Voltage Rating"]))
        d = rated_design()
        component(d, "C1").update(parameters=merged, parameter_conflicts=["Voltage Rating"])
        run = run_one("R-DER-001", build_inputs(self.ws, d, config=rated_config()))
        self.assertEqual(indeterminate_subjects(run), {"refdes:C1"})  # was a pass at 36 V on a "50 V" part
        self.assertIn("the exports state 'Voltage Rating' differently", run.indeterminates[0].message)
        # Positive control: a dispute about an unrelated parameter does not touch the rating.
        component(d, "C1")["parameter_conflicts"] = ["Packaging"]
        self.assertEqual(run_one("R-DER-001", build_inputs(self.ws, d, config=rated_config(), tag="b")).outcome, Outcome.PASS)
        # The parser writes the conflict into the design file, and the schema keeps it.
        netlist = self.ws.root / "KINDS.NET"
        netlist.write_bytes(protel2_kinds_text().encode("cp1252"))
        plain = derive(netlist, "K", "A")
        edf = self.ws.root / "k.EDF"
        edf.write_bytes(edif_text(plain).encode("cp1252"))  # every kind "Standard": R9 and NT1 are disputed
        doc = derive(netlist, "K", "A", edif_path=edf)
        r9 = next(c for c in doc["components"] if c["refdes"] == "R9")
        self.assertEqual(r9["parameter_conflicts"], ["Component Kind"])
        self.assertEqual(design_from_dict(doc).components["R9"].parameter_conflicts, ("Component Kind",))
        bad = copy.deepcopy(doc)
        bad["components"][0]["parameter_conflicts"] = "Voltage"
        with self.assertRaises(DesignSchemaError):
            design_from_dict(bad)


class Round9Layer2(Base):
    def _run(self, design=None, bom_rows=None, tag="", header=None, **bus):
        cfg = rated_config()
        cfg["i2c_buses"] = buses(dict(I2C, **bus))
        if header is None:
            return run_one("R-I2C-001", build_inputs(self.ws, design or rated_design(), bom_rows, cfg, tag=tag))
        config = config_from_dict(cfg)
        bom = load_bom_csv(self.ws.write_csv(f"plain{tag}.csv", header, bom_rows), "BASE", config.bom_columns, False)
        return run_one("R-I2C-001", ReviewInputs(design_from_dict(design or rated_design()), (bom,), None, config))

    def test_a58_no_fitting_information_is_not_all_fitted(self):
        header = ["Designator", "Quantity", "Value", "Footprint", "Manufacturer", "MPN"]
        run = self._run(bom_rows=[r[:6] for r in pilot_bom_rows()], header=header, capacitance_pf=50)
        self.assertEqual(run.outcome, Outcome.INDETERMINATE)  # was a pass
        self.assertEqual(indeterminate_subjects(run), {"variant:BASE"})
        self.assertIn("carries no fitting information", run.indeterminates[0].message)
        # No BOM at all: the netlist as drawn is not a build.
        cfg = rated_config()
        cfg["i2c_buses"] = buses(dict(I2C, capacitance_pf=50))
        inputs = build_inputs(self.ws, rated_design(), config=cfg, tag="n")
        none = run_one("R-I2C-001", ReviewInputs(inputs.design, (), None, inputs.config))
        self.assertEqual(none.outcome, Outcome.INDETERMINATE)
        self.assertIn("no BOM supplied", none.reason)
        # Positive control: a BOM that states fitting is judged.
        self.assertEqual(self._run(capacitance_pf=50, tag="ok").outcome, Outcome.PASS)
        # A pull-up missing from that BOM has unknown fitting, so its line is not judged.
        rows = [r for r in pilot_bom_rows() if not r[0].startswith("R2")] + [["R2", "1", "4.7k", "R_0402", "Yageo", "RC", ""]]
        missing = self._run(bom_rows=rows, capacitance_pf=50, tag="m")
        self.assertIn("variant:BASE:bus:SENSOR:SCL", indeterminate_subjects(missing))
        self.assertIn("fitting unknown for pull-up R3", missing.indeterminates[0].message)

    def _series(self, ohms: str) -> tuple[dict, list]:
        d = rated_design()
        add_part(d, "R8", passive2())
        component(d, "R8")["parameters"] = {"Resistance": ohms}
        sda = next(n for n in d["nets"] if n["name"] == "I2C_SDA")
        sda["nodes"] = [n for n in sda["nodes"] if n["refdes"] != "U3"] + [{"refdes": "R8", "pin": "1"}]
        add_net(d, "SDA_B", "R8.2", "U3.3")
        return d, pilot_bom_rows() + [["R8", "1", ohms, "R_0402", "Yageo", "RC", ""]]

    def test_a59_a_large_series_resistor_is_not_a_wire(self):
        d, rows = self._series("100kR")
        run = self._run(d, rows, sda=["I2C_SDA", "SDA_B"], capacitance_pf=50)
        self.assertEqual(indeterminate_subjects(run), {"variant:BASE:bus:SENSOR:SDA"})  # was a pass
        self.assertIn("series resistor R8 (Resistance = '100kR') is not established as 100 ohm or less",
                      run.indeterminates[0].message)
        d, rows = self._series("unknown")
        self.assertEqual(indeterminate_subjects(self._run(d, rows, sda=["I2C_SDA", "SDA_B"], capacitance_pf=50, tag="u")),
                         {"variant:BASE:bus:SENSOR:SDA"})
        d, rows = self._series("0R")  # positive control: a zero-ohm link is a wire
        self.assertEqual(self._run(d, rows, sda=["I2C_SDA", "SDA_B"], capacitance_pf=50, tag="0R").outcome, Outcome.PASS)
        for ohms in ("33R", "100R"):  # reachable, so a missing pull-up would be seen, but no electrical verdict (A-67)
            d, rows = self._series(ohms)
            run = self._run(d, rows, sda=["I2C_SDA", "SDA_B"], capacitance_pf=50, tag=ohms)
            self.assertIn("are not calculated", run.indeterminates[0].message, ohms)

    def test_a60_numbers_that_are_not_finite_are_refused_everywhere(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ConfigError, msg=bad):
                config_from_dict({"i2c_buses": buses(dict(I2C, capacitance_pf=bad))})
            with self.assertRaises(ConfigError, msg=bad):
                config_from_dict({"rail_voltages": {"declared_by": "A", "rails": [{"net": "X", "min_v": 0, "max_v": bad}]}})
            with self.assertRaises(ConfigError, msg=bad):
                config_from_dict({"derating_policy": {"declared_by": "A", "reference": "r", "capacitor_voltage_ratio_max": bad}})
        for text in ('{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}', '{"a": 1e999}'):
            with self.assertRaises(ValueError, msg=text):
                strict_loads(text)
        self.assertEqual(strict_loads('{"a": 1e3, "b": [0.5, 2]}'), {"a": 1000.0, "b": [0.5, 2]})
        # Through each file the tool reads: configuration, design file, stage description, part record.
        path = self.ws.root / "nan.json"
        path.write_text('{"i2c_buses": {"declared_by": "A", "buses": [{"name": "B", "mode": "fast", "scl": ["A"], '
                        '"sda": ["B"], "capacitance_pf": NaN}]}}', encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(path)
        stage = json.loads(EXAMPLE_STAGE.read_text(encoding="utf-8"))
        text = json.dumps(stage).replace('"value": 60.0', '"value": NaN', 1)
        self.assertIn("NaN", text)
        bad_stage = self.ws.root / "stage.json"
        bad_stage.write_text(text, encoding="utf-8")
        with self.assertRaises(buck.StageError):
            buck.load_stage(bad_stage, PARTS)
        library = self.ws.root / "lib"
        library.mkdir()
        for record in PARTS.glob("*.json"):
            (library / record.name).write_text(record.read_text(encoding="utf-8").replace("0.049", "Infinity", 1), encoding="utf-8")
        with self.assertRaises(buck.StageError):
            buck.load_stage(EXAMPLE_STAGE, library)

    def test_device_not_fitted_in_a_variant_needs_no_pull_up(self):
        # Both the pull-up R3 and the only devices on SCL... U3 stays; make U3 the lone device behind a link.
        d, rows = self._series("33R")
        rows = [r for r in rows if r[0] not in ("U3", "R8")] + [["U3", "1", "SENSOR", "DFN-6", "Bosch", "SENS-6", "DNP"],
                                                             ["R8", "1", "33R", "R_0402", "Yageo", "RC", "DNP"]]
        run = self._run(d, rows, sda=["I2C_SDA", "SDA_B"], capacitance_pf=50)
        self.assertEqual(failed_subjects(run), set())  # the cut-off segment holds no fitted device
        # Control: with U3 fitted and the link open, the segment fails as before.
        rows = [r for r in rows if r[0] != "U3"] + [["U3", "1", "SENSOR", "DFN-6", "Bosch", "SENS-6", ""]]
        self.assertEqual(failed_subjects(self._run(d, rows, sda=["I2C_SDA", "SDA_B"], capacitance_pf=50, tag="b")),
                         {"variant:BASE:bus:SENSOR:SDA:segment:SDA_B"})

    def test_bus_declaration_names_its_author(self):
        config = config_from_dict({"i2c_buses": buses(I2C)})
        self.assertEqual(config.to_canonical_dict()["i2c_buses"]["declared_by"], "A. Engineer")
        self.assertEqual(config_from_dict({"i2c_buses": buses()}).i2c_buses, ())
        with self.assertRaises(ConfigError):
            config_from_dict({"i2c_buses": {"buses": [I2C]}})


class Round9Layer3(Base):
    def _verdicts(self, change):
        stage = buck.load_stage(EXAMPLE_STAGE, PARTS)
        change(stage)
        return {c.ident: c for c in buck.review(stage)}

    def test_a61_a_pin_above_its_absolute_maximum_is_a_finding(self):
        def low_vout_pin(s):
            s["controller"] = copy.deepcopy(s["controller"])
            s["controller"]["vout_pin_abs_max_v"]["value"] = 10.0

        def high_vin(s):
            s["intent"]["vin_max_v"]["value"] = 100.0

        def near_vin(s):
            s["intent"]["vin_max_v"]["value"] = 80.0  # within a tenth of 85 V

        self.assertEqual(self._verdicts(low_vout_pin)["P-3"].verdict, buck.FINDING)  # was OK
        self.assertIn("Above the absolute maximum: VOUT and ISNS+", self._verdicts(low_vout_pin)["P-3"].summary)
        self.assertEqual(self._verdicts(high_vin)["P-3"].verdict, buck.FINDING)      # was VERIFY
        self.assertEqual(self._verdicts(near_vin)["P-3"].verdict, buck.VERIFY)
        self.assertEqual(self._verdicts(lambda s: None)["P-3"].verdict, buck.OK)

    def test_a62_ripple_is_judged_per_capacitor_not_against_a_sum_of_ratings(self):
        def uneven(s):
            s["output_capacitors"]["parts"] = [
                {"refdes": ["C1"], "part": "A", "kind": "polymer", "c_f": 100e-6, "v_rated": 25.0, "esr_ohm": 0.01, "ripple_a_rms": 0.1, "source": "t"},
                {"refdes": ["C2"], "part": "B", "kind": "polymer", "c_f": 100e-6, "v_rated": 25.0, "esr_ohm": 1.0, "ripple_a_rms": 10.0, "source": "t"}]

        check = self._verdicts(uneven)["C-1"]
        self.assertEqual(check.verdict, buck.VERIFY)  # was OK: 10.1 A of summed rating hid a 0.1 A part
        self.assertIn("above 80% of the smallest capacitor rating (0.1 A)", check.summary)
        # The example's two identical capacitors are nominally within their rating; that is not a bound (A-74).
        self.assertIn("is within 80%", self._verdicts(lambda s: None)["C-1"].summary)

    def test_a63_output_capacitors_use_the_limit_for_their_own_technology(self):
        def polymer(s):
            s["policy"]["polymer_voltage_ratio_max"]["value"] = 0.5
            s["output_capacitors"]["parts"] = [
                {"refdes": ["C1", "C2"], "part": "P", "kind": "polymer aluminium", "c_f": 100e-6, "v_rated": 20.0, "esr_ohm": 0.02, "ripple_a_rms": 3.0, "source": "t"}]

        check = self._verdicts(polymer)["C-2"]
        self.assertEqual(check.verdict, buck.FINDING)  # was OK under the ceramic limit
        self.assertIn("(limit 50%)", check.summary)
        self.assertIn("12.35 V", check.summary)  # the highest set point (0.808 V x (1 + 141.4 k / 9.9 k)), not a fixed 1%

        def polymer_ok(s):
            polymer(s)
            s["policy"]["polymer_voltage_ratio_max"]["value"] = 0.7
        self.assertEqual(self._verdicts(polymer_ok)["C-2"].verdict, buck.OK)

    def test_verdicts_are_conditional_on_unverified_inputs(self):
        stage = buck.load_stage(EXAMPLE_STAGE, PARTS)
        markdown = buck.to_markdown(stage, buck.review(stage))
        self.assertIn("**Conditional.** These results are arithmetic on inputs that have not all been verified: unverified "
                      "part records (EEHZK1E471P, IAUCN10S7L040, IHLP6767GZER4R7M5A, LM5148-Q1)", markdown)
        # A value the stage states over a part record is listed as an override.
        raw = json.loads(EXAMPLE_STAGE.read_text(encoding="utf-8"))
        raw["inductor"]["i_sat_20pct_a"] = {"value": 99.0, "basis": "assumption", "source": "override"}
        path = self.ws.write_json("override.json", raw)
        stage = buck.load_stage(path, PARTS)
        self.assertEqual(stage["_overrides"], ["IHLP6767GZER4R7M5A: i_sat_20pct_a"])
        self.assertIn("values the stage states over a part record (IHLP6767GZER4R7M5A: i_sat_20pct_a)",
                      buck.to_markdown(stage, buck.review(stage)))

    def test_shunt_heating_enable_bounds_and_frequency_caveat(self):
        checks = self._verdicts(lambda s: None)
        # F-1 is an estimate until the datasheet equation is in the record: never "within limits".
        self.assertEqual(checks["F-1"].verdict, buck.VERIFY)
        # N-2 with 1% resistors: latest turn-on 1.05 V x (1 + 101 k / 9.9 k) = 11.76 V, below 18 V.
        self.assertIn("11.8 V at the latest", checks["N-2"].summary)
        self.assertEqual(checks["N-2"].verdict, buck.OK)

        def no_tolerance(s):
            del s["netlist"]["en_network"]["tol"]
        self.assertEqual(self._verdicts(no_tolerance)["N-2"].verdict, buck.VERIFY)

        def tight(s):
            s["netlist"]["en_network"]["r_bottom_ohm"] = 6200.0  # typical 17.1 V, latest 18.3 V against 18 V
        self.assertEqual(self._verdicts(tight)["N-2"].verdict, buck.VERIFY)
        # I-3 uses RMS current: more than Iout^2 x R.
        load_w = float(dict(checks["I-3"].numbers)["Dissipation at full load"].split()[0])
        self.assertGreater(load_w, 10.0 ** 2 * 0.003)


# --------------------------------------------------------------------------- review round 10 (A-64 to A-70)


class Round10(Base):
    """Astra's round 10 reproductions, each with a positive control."""

    def _r1(self, bom_value: str, tag: str, config: dict | None = None):
        rows = [r if not r[0].startswith("R1") else ["R1, R4", "2", bom_value, *r[3:]] for r in pilot_bom_rows()]
        return run_one("R-BOM-003", build_inputs(self.ws, pilot_design(), bom_rows=rows, config=config, tag=tag))

    def test_a64_a_unit_of_another_dimension_is_a_mismatch(self):
        for wrong in ("10kH", "10kF", "10k V"):
            run = self._r1(wrong, wrong)
            self.assertEqual(failed_subjects(run), {"variant:BASE:refdes:R1", "variant:BASE:refdes:R4"}, wrong)  # was a pass
            self.assertIn("units differ", run.failures[0].message)
        for right in ("10k", "10kΩ", "10 kOhm", "10000", "10000R"):  # positive controls
            self.assertEqual(failed_subjects(self._r1(right, "ok" + right)), set(), right)
        # Both sides agreeing on the wrong dimension is still wrong for the part.
        both = compare_values("10uF", "10uF", ("netlist", "BOM"), expected_unit="ohm", unit_required=True)
        self.assertIs(both.match, False)
        self.assertIn("conflicts with the quantity declared for this part class in value_units (ohm)", both.reason)
        self.assertTrue(values_match("100nF", "0.1u", expected_unit="F", unit_required=True))
        self.assertFalse(values_match("100nF", "100nH", expected_unit="F", unit_required=True))
        # A numeric class with no declared quantity: an omitted unit cannot be resolved.
        undecided = compare_values("25M", "25MHz", ("netlist", "BOM"), unit_required=True)
        self.assertIsNone(undecided.match)
        self.assertIn("no quantity is declared for this part class", undecided.reason)
        self.assertTrue(values_match("25MHz", "25000kHz", unit_required=True))  # both state it: decidable
        self.assertTrue(values_match("25M", "25MHz", expected_unit="Hz", unit_required=True))

    def test_a64_quantity_comes_from_the_declared_part_class(self):
        d = pilot_design()
        add_part(d, "Y1", passive2(), value="25M")
        rows = pilot_bom_rows() + [["Y1", "1", "25MHz", "XTAL", "Abracon", "ABM-25", ""]]
        base = dict(PILOT_CONFIG, passive_value_prefixes=["R", "C", "L", "Y"])
        run = run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, config=base))
        self.assertIn("variant:BASE:refdes:Y1", indeterminate_subjects(run))
        declared = dict(base, value_units={"R": "ohm", "C": "F", "L": "H", "Y": "Hz"})
        run = run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, config=declared, tag="b"))
        self.assertIn("variant:BASE:refdes:Y1", run.evaluated)
        self.assertEqual(failed_subjects(run) | indeterminate_subjects(run), set())
        self.assertEqual(config_from_dict({}).value_units, {"R": "ohm", "RN": "ohm", "RA": "ohm", "RP": "ohm", "C": "F", "L": "H"})
        for bad in ({"R": "furlong"}, ["R"], {"": "ohm"}):
            with self.assertRaises(ConfigError, msg=bad):
                config_from_dict({"value_units": bad})
        self.assertNotEqual(run_one("R-BOM-003", build_inputs(self.ws, tag="c")).config_digest,
                            run_one("R-BOM-003", build_inputs(self.ws, config=declared, tag="d")).config_digest)

    def _driver(self, vdd_connected_to: str | None) -> tuple[dict, list]:
        d = pilot_design()
        add_part(d, "U9", _pins(("1", "OUT", "output"), ("2", "GND", "power_in"), ("3", "VDD", "passive")))
        reset = next(n for n in d["nets"] if n["name"] == "RESET_N")
        reset["nodes"] = [n for n in reset["nodes"] if n["refdes"] != "R1"] + [{"refdes": "U9", "pin": "1"}]
        next(n for n in d["nets"] if n["name"] == "GND")["nodes"] += [{"refdes": "U9", "pin": "2"}, {"refdes": "R1", "pin": "2"}]
        if vdd_connected_to:
            next(n for n in d["nets"] if n["name"] == vdd_connected_to)["nodes"].append({"refdes": "U9", "pin": "3"})
        return d, pilot_bom_rows() + [["U9", "1", "BUF", "SOT", "TI", "BUF-1", ""]]

    def test_a65_an_unconnected_passive_pin_may_be_the_supply_input(self):
        d, rows = self._driver(None)
        run = run_one("R-CONN-002", build_inputs(self.ws, d, bom_rows=rows))
        self.assertIn("net:RESET_N", indeterminate_subjects(run))  # was a pass
        self.assertIn("passive pin U9.3 is unconnected and may be a supply input",
                      next(r.message for r in run.indeterminates if r.subject == "net:RESET_N"))
        d, rows = self._driver("+3V3")  # positive control: the pin on an available declared rail
        ok = run_one("R-CONN-002", build_inputs(self.ws, d, bom_rows=rows, tag="b"))
        self.assertIn("net:RESET_N", ok.evaluated)
        # The same rule for a rail's source part: a cell with one terminal left open.
        d = pilot_design()
        add_part(d, "BT1", _pins(("1", "+", "passive"), ("2", "-", "passive")))
        add_part(d, "R9", passive2())
        component(d, "U2")["pins"].append({"number": "11", "type": "input"})
        move_node(d, "BT1.1", "VBAT")
        move_node(d, "R9.1", "VBAT")
        add_net(d, "SIG", "U2.11", "R9.2")
        rows = pilot_bom_rows() + [["BT1", "1", "X", "FP", "Y", "P", ""], ["R9", "1", "X", "FP", "Y", "P", ""]]
        cfg = {**PILOT_CONFIG, "supply_nets": [*PILOT_CONFIG["supply_nets"], {"net": "VBAT", "sources": ["BT1"], "reason": "cell"}]}
        run = run_one("R-CONN-002", build_inputs(self.ws, d, rows, config=cfg, tag="c"))
        self.assertIn("passive pin BT1.2 is unconnected and may be a supply input; state supplied_from",
                      next(r.message for r in run.results if r.subject == "net:SIG"))

    def test_a66_the_cell_that_holds_the_design_is_defined_once(self):
        good = edif_text(pilot_design())
        marker = "    (cell Top_SchDoc\n"
        empty = ("    (cell Top_SchDoc\n      (cellType generic)\n      (view netListView\n        (viewType netlist)\n"
                 "        (interface\n        )\n        (contents\n        )\n      )\n    )\n")
        end_of_library = "       )\n     )\n   )\n  )\n  (design"
        self.assertEqual((good.count(marker), good.count(end_of_library)), (1, 1))
        for text in (good.replace(marker, empty + marker),                                  # the empty one first: was accepted
                     good.replace(end_of_library, "       )\n     )\n   )\n" + empty + "  )\n  (design")):  # the empty one last
            with self.assertRaises(EdifError) as caught:
                parse_altium_edif(text)
            self.assertIn("which holds connectivity, is defined more than once", str(caught.exception))
        # A repeated library cell must match in view as well as in pins.
        same = edif_text(pilot_design(), repeat_cells=("U1",))
        self.assertEqual(len(parse_altium_edif(same).nets), 11)  # positive control: an identical repeat
        first = same.index("(cell (rename CELL_U1")
        second = same.index("(cell (rename CELL_U1", first + 1)
        other_view = same[:second] + same[second:].replace("(view netListView", "(view otherView", 1)
        with self.assertRaises(EdifError) as caught:
            parse_altium_edif(other_view)
        self.assertIn("different pins or a different view", str(caught.exception))

    def _series(self, ohms: str, capacitance: float, tag: str):
        d = rated_design()
        add_part(d, "R8", passive2())
        component(d, "R8")["parameters"] = {"Resistance": ohms}
        sda = next(n for n in d["nets"] if n["name"] == "I2C_SDA")
        sda["nodes"] = [n for n in sda["nodes"] if n["refdes"] != "U3"] + [{"refdes": "R8", "pin": "1"}]
        add_net(d, "SDA_B", "R8.2", "U3.3")
        cfg = rated_config()
        cfg["i2c_buses"] = buses(dict(I2C, sda=["I2C_SDA", "SDA_B"], capacitance_pf=capacitance))
        rows = pilot_bom_rows() + [["R8", "1", ohms, "R_0402", "Yageo", "RC", ""]]
        return run_one("R-I2C-001", build_inputs(self.ws, d, rows, cfg, tag=tag))

    def test_a67_series_resistance_gets_no_electrical_verdict(self):
        run = self._series("100R", 75, "a")  # 4.7 k + 100 ohm with 75 pF beyond it: 305 ns against 300 ns
        self.assertEqual(indeterminate_subjects(run), {"variant:BASE:bus:SENSOR:SDA"})  # was a pass
        message = run.indeterminates[0].message
        self.assertIn("100 ohm in series (R8)", message)
        self.assertIn("depend on where the capacitance sits and are not calculated", message)
        self.assertIn("up to 74 pF", message)  # 300 ns / (0.8473 x 4800 ohm), an estimate
        self.assertIn("variant:BASE:bus:SENSOR:SCL", run.evaluated)  # the line with no series resistor is still judged
        self.assertEqual(indeterminate_subjects(self._series("33R", 50, "b")), {"variant:BASE:bus:SENSOR:SDA"})
        self.assertEqual(self._series("0R", 75, "c").outcome, Outcome.PASS)   # a link, not a resistance
        self.assertEqual(failed_subjects(self._series("0R", 80, "d")), {"variant:BASE:bus:SENSOR:SCL", "variant:BASE:bus:SENSOR:SDA"})

    def _buck(self, change):
        stage = buck.load_stage(EXAMPLE_STAGE, PARTS)
        change(stage)
        return {c.ident: c for c in buck.review(stage)}

    def test_a68_ripple_is_not_judged_on_a_sharing_model(self):
        def unequal_c(s):
            s["output_capacitors"]["parts"] = [
                {"refdes": ["C1"], "part": "A", "kind": "polymer", "c_f": 100e-6, "v_rated": 25.0, "esr_ohm": 0.01, "ripple_a_rms": 1.0, "source": "t"},
                {"refdes": ["C2"], "part": "B", "kind": "polymer", "c_f": 0.1e-6, "v_rated": 25.0, "esr_ohm": 0.01, "ripple_a_rms": 1.0, "source": "t"}]

        check = self._buck(unequal_c)["C-1"]
        self.assertEqual(check.verdict, buck.VERIFY)  # was OK at "0.73 A each"
        self.assertIn("how the capacitors share it is not established", check.summary)
        estimate = buck.ripple_estimate([{"refdes": ["C1"], "c_f": 100e-6, "esr_ohm": 0.01, "ripple_a_rms": 1.0},
                                         {"refdes": ["C2"], "c_f": 0.1e-6, "esr_ohm": 0.01, "ripple_a_rms": 1.0}], 1.0, 500e3)
        self.assertGreater(estimate[0][1], 0.99)  # the 100 uF part takes nearly all of the fundamental
        self.assertLess(estimate[1][1], 0.01)
        self.assertNotIn("can only lower", buck.to_markdown(buck.load_stage(EXAMPLE_STAGE, PARTS), list(self._buck(lambda s: None).values())))

        def uneven_rating(s):  # the round 9 case: 0.1 A beside 10 A
            unequal_c(s)
            s["output_capacitors"]["parts"][0]["ripple_a_rms"] = 0.1
            s["output_capacitors"]["parts"][1]["ripple_a_rms"] = 10.0
        self.assertEqual(self._buck(uneven_rating)["C-1"].verdict, buck.VERIFY)

    def test_a69_shunt_heating_at_the_limit_uses_the_peak_not_the_largest_ripple(self):
        def small_rating(s):
            s["netlist"]["r_shunt_ohm"]["power_rating_w"] = 2.6

        check = self._buck(small_rating)["I-3"]
        self.assertEqual(check.verdict, buck.VERIFY)  # was OK on 1.46 W
        shown = float(dict(check.numbers)["Dissipation held at the current limit, estimate"].split()[0])
        self.assertGreater(shown, 1.673)  # at least the corner Astra computed; round 11 adds the delay overshoot

    def test_a70_a_rating_that_overflows_is_unreadable(self):
        self.assertIsNone(parse_volts("9" * 400 + "V"))
        self.assertIsNone(parse_ohms("9" * 400 + "R"))
        self.assertIsNone(parse_ohms("9" * 305 + "GR"))  # finite digits, overflow after scaling
        run = run_one("R-DER-001", build_inputs(self.ws, rated_design("9" * 400 + "V"), config=rated_config()))
        self.assertEqual(indeterminate_subjects(run), {"refdes:C1"})  # was a pass
        self.assertIn("cannot read Voltage Rating", run.indeterminates[0].message)
        self.assertEqual(parse_volts("999V"), 999.0)

    def test_only_declared_non_driving_parts_support_a_definite_no_source(self):
        def with_part(ref: str, pins: list) -> dict:
            d = pilot_design()
            add_part(d, "U10", _pins(("1", "IN", "input"), ("2", "GND", "power_in"), ("3", "VDD", "power_in")))
            add_part(d, ref, pins)
            add_net(d, "SENSE", "U10.1", f"{ref}.1")
            next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": "U10", "pin": "2"})
            next(n for n in d["nets"] if n["name"] == "+3V3")["nodes"].append({"refdes": "U10", "pin": "3"})
            if len(pins) == 2:
                next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": ref, "pin": "2"})
            return d

        # A two-pin part of unknown class (a diode, a sensor element) may drive: not a definite failure.
        diode = run_one("R-CONN-002", build_inputs(self.ws, with_part("D9", passive2()), report_rows=None))
        self.assertIn("net:SENSE", indeterminate_subjects(diode))
        self.assertIn("D9.1 (passive) may drive", next(r.message for r in diode.indeterminates if r.subject == "net:SENSE"))
        # A capacitor or a test point is declared as never driving: the input has no source, and fails.
        for ref, pins in (("C9", passive2()), ("TP9", _pins(("1", None, "passive")))):
            run = run_one("R-CONN-002", build_inputs(self.ws, with_part(ref, pins), report_rows=None, tag=ref))
            self.assertIn("net:SENSE", failed_subjects(run), ref)
        # The class list is a declaration, and part of what a finding rests on.
        cfg = dict(PILOT_CONFIG, non_driving_prefixes=["C", "TP", "D"])
        declared = run_one("R-CONN-002", build_inputs(self.ws, with_part("D9", passive2()), config=cfg, report_rows=None, tag="d"))
        self.assertIn("net:SENSE", failed_subjects(declared))
        self.assertNotEqual(declared.config_digest, diode.config_digest)

    def test_driver_lost_rule_states_partial_coverage(self):
        d = pilot_design()
        add_part(d, "U10", _pins(("1", "IN", "input"), ("2", "GND", "power_in"), ("3", "VDD", "power_in")))
        add_part(d, "C9", passive2())
        add_net(d, "ORPHAN", "U10.1", "C9.1")  # an input with no source in any build
        next(n for n in d["nets"] if n["name"] == "GND")["nodes"] += [{"refdes": "U10", "pin": "2"}, {"refdes": "C9", "pin": "2"}]
        next(n for n in d["nets"] if n["name"] == "+3V3")["nodes"].append({"refdes": "U10", "pin": "3"})
        rows = pilot_bom_rows() + [["U10", "1", "X", "FP", "Y", "P", ""], ["C9", "1", "1n", "FP", "Y", "P", ""]]
        run = run_one("R-VAR-002", build_inputs(self.ws, d, bom_rows=rows))
        self.assertEqual(run.outcome, Outcome.PASS)
        self.assertIn("partial coverage:", run.reason)
        self.assertIn("1 left unjudged", run.reason)
        self.assertEqual(run_one("R-VAR-002", build_inputs(self.ws, tag="b")).reason, "")  # full coverage: nothing to add

    def test_report_gives_each_layer_its_own_outcome(self):
        cli = CommandLine("test_list_rules_and_check_coverage")
        cli.ws = self.ws
        args, traced, _design, _pins_file = cli._altium()
        code, out, err = cli._run(["run", *args, *traced, "--out", str(self.ws.root / "runs")])
        self.assertEqual(code, 2, out + err)
        run_dir = cli._report_dir(out)
        report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        layer1, layer2 = report["layers"]
        self.assertTrue(layer1["layer"].startswith("Layer 1") and layer2["layer"].startswith("Layer 2"))
        self.assertEqual((layer1["rules"], layer2["rules"]), (15, 5))
        self.assertEqual(layer1["label"], "INCOMPLETE")   # R-PORT-001 is unsupported for Altium
        self.assertEqual(layer1["not_run"], ["R-BOM-005", "R-PORT-001"])
        self.assertEqual(layer2["not_run"],  # the draft layer never colours layer 1's row
                         ["R-CONN-004", "R-DER-001", "R-I2C-001", "R-LIM-001", "R-PIN-001"])
        self.assertGreater(layer1["subjects_judged"], 0)
        self.assertEqual(layer2["subjects_judged"], 0)
        markdown = (run_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("## Outcome by layer", markdown)
        self.assertIn("| Layer 1: consistency (frozen 1A rules) | **INCOMPLETE** | 15 |", markdown)
        self.assertIn("a draft layer's results are exploratory", markdown)

    def test_buck_verdicts_do_not_claim_bounds_they_do_not_have(self):
        checks = self._buck(lambda s: None)
        self.assertEqual(checks["I-2"].verdict, buck.VERIFY)  # typical saturation at 25 C and a single delay figure

        def guaranteed(s):
            s["inductor"]["i_sat_min_over_temperature_a"] = {"value": 30.0, "at_drop_pct": 30, "basis": "datasheet", "source": "test"}
            s["controller"] = dict(s["controller"], t_delay_isns_max_s={"value": 100e-9, "basis": "datasheet", "source": "test"})
        self.assertEqual(self._buck(guaranteed)["I-2"].verdict, buck.VERIFY)  # still no inductance bound over current

        def with_inductance(s):
            guaranteed(s)
            s["inductor"]["l_min_over_current_h"] = {"value": 3.0e-6, "basis": "datasheet", "source": "test"}
        self.assertEqual(self._buck(with_inductance)["I-2"].verdict, buck.OK)

        def off_frequency(s):
            s["intent"]["fsw_hz"]["value"] = 1000000.0
        f1 = self._buck(off_frequency)["F-1"]
        self.assertEqual(f1.verdict, buck.VERIFY)  # an estimate cannot prove a violation either
        self.assertIn("suggests a mismatch but does not prove one", f1.summary)


# --------------------------------------------------------------------------- review round 11 (A-71 to A-76)


class Round11(Base):
    """Astra's round 11 reproductions, each with a positive control."""

    def _r1(self, design_value: str, bom_value: str, tag: str):
        d = pilot_design()
        component(d, "R1")["value"] = design_value
        rows = [r for r in pilot_bom_rows() if not r[0].startswith("R1")]
        rows += [["R1", "1", bom_value, "R_0402", "Yageo", "RC", ""], ["R4", "1", "10k", "R_0402", "Yageo", "RC0402-10K", ""]]
        return run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, tag=tag))

    def test_a71_numeric_parts_keep_case_and_refuse_what_is_not_read(self):
        subject = "variant:BASE:refdes:R1"
        milli_mega = self._r1("4m7Ohm", "4M7Ohm", "a")          # was a pass on case-folded text
        self.assertEqual(failed_subjects(milli_mega), {subject})
        self.assertIn("nominal values differ", milli_mega.failures[0].message)
        detached = self._r1("10m", "10 m H", "b")               # was a pass with the H dropped as stray text
        self.assertEqual(failed_subjects(detached), {subject})
        self.assertIn("units differ (ohm vs H)", detached.failures[0].message)
        contradictory = self._r1("10.5", "10R5F", "c")          # was a pass: R says ohms, F says farads
        self.assertEqual(indeterminate_subjects(contradictory), {subject})
        self.assertIn("BOM is not read as a number", contradictory.indeterminates[0].message)
        for design_value, bom_value in (("4m7Ohm", "4.7 mOhm"), ("4m7", "0.0047"), ("10m", "10 m Ohm"), ("10R5", "10.5")):
            run = self._r1(design_value, bom_value, "ok" + design_value + bom_value)
            self.assertIn(subject, run.evaluated, (design_value, bom_value))
            self.assertEqual(failed_subjects(run) | indeterminate_subjects(run), set(), (design_value, bom_value))
        # A text that is not a number at all (a part number in the value field of a resistor). Round 12,
        # point 1: textual agreement is evidence, not an established nominal value, so it is indeterminate.
        same = self._r1("CRCW060310K0FKEA", "CRCW060310K0FKEA", "p")
        self.assertEqual(indeterminate_subjects(same), {subject})
        self.assertIn("the texts agree ('CRCW060310K0FKEA') but neither is read as a value in the declared quantity (ohm)",
                      same.indeterminates[0].message)
        case_only = compare_values("crcw0603-4m7", "CRCW0603-4M7", ("netlist", "BOM"), expected_unit="ohm", unit_required=True)
        self.assertIsNone(case_only.match)
        self.assertIn("differ only in case", case_only.reason)
        self.assertIs(compare_values("CRCW0603A", "CRCW0603B", expected_unit="ohm", unit_required=True).match, False)
        # A number a spreadsheet rewrote in exponent notation is read as a number, so the damage is a failure.
        damaged = compare_values("8853522130151", "8.85352E+12", ("netlist", "BOM"), expected_unit="F", unit_required=True)
        self.assertIs(damaged.match, False)
        self.assertEqual(damaged.reason, "nominal values differ")
        self.assertTrue(values_match("1000", "1.0E+3", expected_unit="ohm", unit_required=True))
        self.assertFalse(values_match("8853522130151", "8.85352E+12", identifier=True))
        # Outside a numeric class, an identifier still ignores case.
        self.assertTrue(values_match("lm5148", "LM5148", identifier=True))

    def test_a71_a_unit_written_apart_is_never_dropped(self):
        subject = "variant:BASE:refdes:R1"
        henries = self._r1("4k7 H", "4k7", "a")                 # was a pass with the note "text 'H' not interpreted"
        self.assertEqual(failed_subjects(henries), {subject})
        self.assertIn("units differ (H vs ohm)", henries.failures[0].message)
        both = self._r1("4k7 H", "4k7 H", "b")                  # both sides agree on a unit the class does not have
        self.assertEqual(failed_subjects(both), {subject})
        self.assertIn("conflicts with the quantity declared for this part class", both.failures[0].message)
        left_over = self._r1("10kOhm H", "10k", "c")            # the value has its unit; a second one is left over
        self.assertEqual(indeterminate_subjects(left_over), {subject})
        self.assertIn("text after its value that was not interpreted ('H')", left_over.indeterminates[0].message)
        # Undecided before the nominal comparison: a partial parse gives neither a pass nor a mismatch (round 12 point 4).
        self.assertEqual(indeterminate_subjects(self._r1("10kOhm H", "22k", "d")), {subject})
        for design_value, bom_value in (("4k7 Ohm", "4.7k"), ("4R7 Ohm", "4.7"), ("10k 1%", "10 k Ohm")):
            run = self._r1(design_value, bom_value, "ok" + design_value + bom_value)
            self.assertIn(subject, run.evaluated, (design_value, bom_value))
            self.assertEqual(failed_subjects(run) | indeterminate_subjects(run), set(), (design_value, bom_value))
        # Outside a numeric class the text is compared whole, so nothing is joined or dropped.
        self.assertTrue(values_match("4N25 A", "4n25 a", identifier=True))
        self.assertFalse(values_match("4N25 A", "4N25", identifier=True))

    def test_a72_a_part_is_not_powered_from_its_own_output(self):
        d = pilot_design()
        move_node(d, "U1.1", "+3V3")  # the regulator's VIN, typed power_in, on its own output
        run = run_one("R-CONN-002", build_inputs(self.ws, d))
        self.assertIn("net:RESET_N", indeterminate_subjects(run))  # was a pass: "+3V3 from U1, fed from GND"
        self.assertIn("supply input pin U1.1 is on +3V3, a rail this part supplies",
                      next(r.message for r in run.indeterminates if r.subject == "net:RESET_N"))
        self.assertFalse(run_one("R-VAR-002", build_inputs(self.ws, d, tag="v")).subject_passed("variant:BASE:net:RESET_N"))
        # Positive control: the regulator as drawn.
        self.assertIn("net:RESET_N", run_one("R-CONN-002", build_inputs(self.ws, tag="ok")).evaluated)
        # A second, untyped pin of the source on its own rail (a sense pin) is not assumed to be an output.
        d = pilot_design()
        component(d, "U1")["pins"].append({"number": "5", "name": "SENSE", "type": "passive"})
        next(n for n in d["nets"] if n["name"] == "+3V3")["nodes"].append({"refdes": "U1", "pin": "5"})
        sense = run_one("R-CONN-002", build_inputs(self.ws, d, tag="s"))
        self.assertIn("passive pin U1.5 is on +3V3, a rail this part supplies, and may be an input",
                      next(r.message for r in sense.indeterminates if r.subject == "net:RESET_N"))
        # The engineer's statement of what the source needs settles it.
        rails = [dict(s, supplied_from=["VIN", "GND"]) if s["net"] == "+3V3" else s for s in PILOT_CONFIG["supply_nets"]]
        stated = run_one("R-CONN-002", build_inputs(self.ws, d, config=dict(PILOT_CONFIG, supply_nets=rails), tag="t"))
        self.assertIn("net:RESET_N", stated.evaluated)

    def test_a73_one_net_per_identifier(self):
        good = edif_text(pilot_design())
        self.assertEqual(good.count("(Net I2C_SCL"), 1)
        with self.assertRaises(EdifError) as caught:  # two nets under the identifier I2C_SDA, with different names
            parse_altium_edif(good.replace("(Net I2C_SCL", '(Net (rename I2C_SDA "I2C_SCL")'))
        self.assertIn("net identifier 'i2c_sda' is used twice", str(caught.exception))
        with self.assertRaises(EdifError) as caught:  # identifiers differ only in case: the same identifier in EDIF
            parse_altium_edif(good.replace("(Net I2C_SCL", "(Net i2c_sda"))
        self.assertIn("net identifier 'i2c_sda' is used twice", str(caught.exception))
        with self.assertRaises(EdifError) as caught:  # two identifiers, one display name
            parse_altium_edif(good.replace("(Net I2C_SCL", '(Net (rename OTHER "I2C_SDA")'))
        self.assertIn("net 'I2C_SDA' appears twice", str(caught.exception))
        self.assertEqual(len(parse_altium_edif(good).nets), 11)  # positive control

    def _buck(self, change):
        stage = buck.load_stage(EXAMPLE_STAGE, PARTS)
        change(stage)
        return {c.ident: c for c in buck.review(stage)}

    def test_a74_ripple_is_never_called_within_limits(self):
        parts = [{"refdes": ["C1"], "ripple_a_rms": 2.0, "esr_ohm": 0.01, "c_f": 1e-4, "kind": "polymer"},
                 {"refdes": ["C2"], "ripple_a_rms": 2.0, "esr_ohm": 0.01, "c_f": 1e-4, "kind": "polymer"}]
        check = buck.ripple_check("C-1", "t", parts, 1.0, 500e3, 0.8, [], [])
        self.assertEqual(check.verdict, buck.VERIFY)  # was OK: 1 A total against two 2 A ratings
        self.assertIn("the current in one capacitor is not bounded by the total", check.summary)
        self.assertIn("is within 80% of the smallest capacitor rating", check.summary)
        self.assertNotIn("however they share it", check.summary)
        self.assertIn("above 80%", buck.ripple_check("C-1", "t", parts, 5.0, 500e3, 0.8, [], []).summary)
        missing = [dict(parts[0]), {"refdes": ["C2"], "ripple_a_rms": None, "kind": "mlcc", "c_f": 1e-5}]
        self.assertEqual(buck.ripple_check("C-1", "t", missing, 1.0, 500e3, 0.8, [], []).verdict, buck.CANNOT)
        # The estimate divides by complex admittance: equal parts take half each, and the shares of
        # a resistive and a reactive branch add to more than the total, as phasors do.
        self.assertAlmostEqual(buck.ripple_estimate(parts, 1.0, 500e3)[0][1], 0.5)
        mixed = buck.ripple_estimate([{"refdes": ["C1"], "ripple_a_rms": 2.0, "esr_ohm": 1.0, "c_f": 1.0},
                                      {"refdes": ["C2"], "ripple_a_rms": 2.0, "esr_ohm": 1e-6, "c_f": 1 / (2 * 3.141592653589793 * 500e3)}],
                                     1.0, 500e3)
        self.assertAlmostEqual(mixed[0][1], 2 ** -0.5, places=3)  # 1 ohm resistive beside 1 ohm capacitive
        self.assertAlmostEqual(mixed[1][1], 2 ** -0.5, places=3)
        self.assertEqual(self._buck(lambda s: None)["C-1"].verdict, buck.VERIFY)

    def test_a75_shunt_power_judges_full_load_and_does_not_bound_the_limit_without_a_maximum_delay(self):
        def heavy_load(s):
            s["intent"]["iout_max_a"]["value"] = 50.0

        heavy = self._buck(heavy_load)["I-3"]
        self.assertEqual(heavy.verdict, buck.FINDING)  # was OK beside "7.58 W at full load ... in a 3 W part"
        self.assertIn("so that operating point is not reachable (see I-1)", heavy.summary)
        normal = self._buck(lambda s: None)["I-3"]
        self.assertEqual(normal.verdict, buck.VERIFY)  # no maximum comparator delay on record
        self.assertIn("an estimate; not on record: a maximum comparator delay, a lower bound on inductance "
                      "over the current excursion", normal.summary)

        def established(s):
            s["controller"] = dict(s["controller"], t_delay_isns_max_s={"value": 100e-9, "basis": "datasheet", "source": "test"},
                                   fsw_bounds_hz={"min": 480e3, "typ": 520e3, "max": 560e3, "source": "test"})
            s["inductor"]["l_min_over_current_h"] = {"value": 4.7e-6 * 0.8, "basis": "datasheet", "source": "test"}
            s["netlist"]["r_shunt_ohm"]["power_rating_w"] = 5.0

        bounded = self._buck(established)["I-3"]
        self.assertEqual(bounded.verdict, buck.OK)

        # A maximum delay alone is not a bound: the inductance at the bottom of its tolerance band is a
        # zero-current figure, and the overshoot grows as the core saturates.
        def delay_only(s):
            established(s)
            del s["inductor"]["l_min_over_current_h"]

        unbounded = self._buck(delay_only)["I-3"]
        self.assertEqual(unbounded.verdict, buck.VERIFY)
        self.assertIn("an estimate; not on record: a lower bound on inductance over the current excursion", unbounded.summary)
        self.assertIn("Dissipation held at the current limit, estimate", dict(unbounded.numbers))
        # Ipeak = Vcs,max / R + (Vin,max / L,min) x tdelay,max, each term at the worse end of the 1% resistor.
        over = 60.0 / (4.7e-6 * 0.8) * 100e-9
        bound = 0.073 ** 2 / (0.003 * 0.99) + 2 * 0.073 * over + over ** 2 * (0.003 * 1.01)
        self.assertIn(f"{bound:.2f} W", dict(bounded.numbers)["Dissipation held at the current limit, upper bound"])

        def small_part(s):
            established(s)
            s["netlist"]["r_shunt_ohm"]["power_rating_w"] = 2.6
        self.assertEqual(self._buck(small_part)["I-3"].verdict, buck.VERIFY)  # the round 10 case: above 60% of 2.6 W

    def test_a76_a_verdict_carries_the_quality_of_what_it_rests_on(self):
        checks = self._buck(lambda s: None)
        for ident in ("D-1", "L-2", "I-1", "Q-2"):  # each was OK on the estimated frequency or typical figures
            self.assertEqual(checks[ident].verdict, buck.VERIFY, ident)
        self.assertIn("estimated switching frequency, which is not a guaranteed bound", checks["D-1"].summary)
        self.assertIn("typical values at 25 C", checks["L-2"].summary)
        self.assertIn("nominal design guidance", checks["L-1"].title)

        def established(s):
            # Round 12 (A-79 to A-81): every bound a check rests on, with a value the arithmetic passes
            # against. The gate charge is specified at 10 V, above the 5.3 V VCC maximum.
            s["controller"] = dict(s["controller"], fsw_bounds_hz={"min": 480e3, "typ": 520e3, "max": 560e3, "source": "test"},
                                   ton_min_max_s={"value": 110e-9, "basis": "datasheet", "source": "test"},
                                   toff_min_max_s={"value": 150e-9, "basis": "datasheet", "source": "test"})
            s["inductor"]["i_sat_min_over_temperature_a"] = {"value": 24.0, "at_drop_pct": 30, "basis": "datasheet", "source": "test"}
            s["inductor"]["i_rms_rated_a"] = {"value": 20.0, "at_ambient_c": 85, "rise_c": 40, "basis": "datasheet", "source": "test"}
            s["intent"]["inductor_rms_limit_a"] = {"value": 18.0, "basis": "thermal review", "source": "test", "reviewed_by": "test engineer", **LIMIT_REVIEW}
            s["inductor"]["l_min_over_current_h"] = {"value": 4.7e-6 * 0.8, "basis": "datasheet", "source": "test"}
            s["mosfet"] = dict(s["mosfet"], qg_c=dict(s["mosfet"]["qg_c"], at_vgs_v=10.0, at_vds_v=80.0, at_id_a=30.0))
            reviewed_envelope(s)

        sure = self._buck(established)
        for ident in ("D-1", "L-2", "I-1", "Q-2"):
            self.assertEqual(sure[ident].verdict, buck.OK, ident)
        # A finding is never softened by the cap: a limit that is broken on the estimate is still reported.
        def too_small(s):
            s["netlist"]["r_shunt_ohm"]["value"] = 0.005
        self.assertEqual(self._buck(too_small)["I-1"].verdict, buck.FINDING)
        markdown = buck.to_markdown(buck.load_stage(EXAMPLE_STAGE, PARTS), list(checks.values()))
        self.assertIn("An OK here is a static or nominal comparison on the stated inputs", markdown)


# --------------------------------------------------------------------------- review round 12 (A-77 to A-81, points 1 to 4)


class Round12(Base):
    """Astra's round 12 reproductions. Each bound is tested for its effect, not its presence."""

    def _r1(self, design_value: str, bom_value: str, tag: str):
        d = pilot_design()
        component(d, "R1")["value"] = design_value
        rows = [r for r in pilot_bom_rows() if not r[0].startswith("R1")]
        rows += [["R1", "1", bom_value, "R_0402", "Yageo", "RC", ""], ["R4", "1", "10k", "R_0402", "Yageo", "RC0402-10K", ""]]
        return run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, tag=tag))

    def _cmp(self, a: str, b: str):
        return compare_values(a, b, ("netlist", "BOM"), letter_point=True, expected_unit="ohm", unit_required=True)

    def test_a77_split_numbers_are_read_whole_or_left_undecided(self):
        subject = "variant:BASE:refdes:R1"
        # Was a pass on the leading number with "R 5" noted as text. The split marker form is now one value.
        self.assertEqual(failed_subjects(self._r1("10", "10 R 5", "a")), {subject})
        self.assertEqual(failed_subjects(self._r1("10", "10 k5", "b")), {subject})
        for a, b in (("10.5", "10 R 5"), ("10R5", "10 R 5"), ("4.7k", "4 k 7"), ("10.5k", "10 k5"), ("2.2", "2 R 2")):
            self.assertIs(self._cmp(a, b).match, True, (a, b))  # positive controls: the joined form agrees
        # A fraction is one token: a power rating when it ends in W, otherwise unread, never two numbers.
        half = self._cmp("1", "1/2 Ohm")
        self.assertIsNone(half.match)
        self.assertIn("BOM is not read as a number", half.reason)
        self.assertIs(self._cmp("10k 1/4W", "10k 0.25W").match, True)
        # Numeric text after the value is undecided before any nominal comparison (point 4): neither a pass
        # nor a definite mismatch is claimed on a partial parse.
        for a, b, text in (("10", "10 5", "'5'"), ("10.5", "10 5", "'5'"), ("10", "10 2Ohm", "'2Ohm'")):
            r = self._cmp(a, b)
            self.assertIsNone(r.match, (a, b))
            self.assertIn(f"text after its value that was not interpreted ({text})", r.reason, (a, b))
        self.assertIn(subject, indeterminate_subjects(self._r1("10", "10 5", "c")))
        # Package codes and marks are descriptive only when the engineer declares them (A-82).
        declared = frozenset({"0402", "1206", "aec-q200"})
        for a, b in (("10k 0402", "10k"), ("10k 1206", "10k"), ("10k AEC-Q200", "10k")):
            self.assertIsNone(self._cmp(a, b).match, (a, b))
            self.assertIs(compare_values(a, b, ("netlist", "BOM"), letter_point=True, expected_unit="ohm", unit_required=True,
                                         metadata_tokens=declared).match, True, (a, b))
        self.assertIs(self._cmp("10k", "22k 5").match, None)  # undecided wins over "differs": the text may change either side

    def test_round12_points_1_to_3_identical_text_exponent_and_grade_letters(self):
        subject = "variant:BASE:refdes:R1"
        # Point 1: identical texts that neither side reads as a value are evidence, not a nominal agreement.
        same = self._cmp("10R5F", "10R5F")
        self.assertIsNone(same.match)
        self.assertIn("the texts agree ('10R5F') but neither is read as a value in the declared quantity (ohm)", same.reason)
        self.assertEqual(indeterminate_subjects(self._r1("10R5F", "10R5F", "p1")), {subject})
        self.assertIs(self._cmp("10R5", "10R5").match, True)                       # a readable form still agrees
        self.assertTrue(values_match("CRCW0603", "crcw0603", identifier=True))     # identifiers are unchanged
        # Point 2: an unsigned exponent is a number on a numeric part class, and only there.
        self.assertIs(self._cmp("1000", "1E3").match, True)
        self.assertIs(self._cmp("1000", "1e3").match, True)
        self.assertIs(self._cmp("1200", "1E3").match, False)
        self.assertIsNone(compare_values("1000", "1E3", expected_unit="ohm", unit_required=True).match)  # no numeric class
        self.assertIs(parse_value("1E3", letter_point=False).number, None)
        # Point 3: a single letter written apart after the value may be a tolerance grade, not a unit.
        grade = self._cmp("10k", "10k F")
        self.assertIsNone(grade.match)
        self.assertIn("may be a tolerance grade rather than a unit", grade.reason)
        self.assertEqual(indeterminate_subjects(self._r1("10k", "10k F", "p3")), {subject})
        self.assertIs(self._cmp("10k", "10k J").match, True)  # J is no unit letter: it was never a false failure; a note only
        self.assertIs(self._cmp("10k", "10kF").match, False)                     # attached, it is a unit (A-64)
        self.assertIs(self._cmp("4k7 H", "4k7").match, False)                    # H is not a grade letter (A-71)
        self.assertIs(self._cmp("10k", "10 k Ohm").match, True)                   # a real unit written apart still joins

    def test_a78_one_reference_per_instance(self):
        good = edif_text(pilot_design())
        anchor = "(Instance U1\n            (viewRef NetlistView"
        self.assertEqual(good.count(anchor), 1)
        extra_view = good.replace(anchor, "(Instance U1\n            (viewRef OtherView\n              (cellRef DOES_NOT_EXIST\n"
                                          "                (libraryRef COMPONENT_LIB)\n              )\n            )\n"
                                          "            (viewRef NetlistView")
        with self.assertRaises(EdifError) as caught:  # was accepted: the later reference overwrote the earlier one
            parse_altium_edif(extra_view)
        self.assertIn("U1 has more than one view reference; one is supported", str(caught.exception))
        self.assertIn("U1 has more than one cell reference; one is supported", str(caught.exception))
        cell_anchor = "(viewRef NetlistView\n              (cellRef CELL_U1"
        self.assertEqual(good.count(cell_anchor), 1)
        extra_cell = good.replace(cell_anchor, "(viewRef NetlistView\n              (cellRef DOES_NOT_EXIST\n"
                                               "                (libraryRef COMPONENT_LIB)\n              )\n              (cellRef CELL_U1")
        with self.assertRaises(EdifError) as caught:
            parse_altium_edif(extra_cell)
        self.assertIn("U1 has more than one cell reference", str(caught.exception))
        self.assertEqual(len(parse_altium_edif(good).nets), 11)  # positive control
        # Through the rule: the altered file is refused as bad input, so R-VAL-001 cannot pass on it.
        path = self.ws.root / "double.EDF"
        path.write_bytes(extra_view.encode("cp1252"))
        with self.assertRaises(ConnectivityReportError):
            load_connectivity(path, EdifReport.REGEX)

    def _buck(self, change):
        stage = buck.load_stage(EXAMPLE_STAGE, PARTS)
        change(stage)
        return {c.ident: c for c in buck.review(stage)}

    @staticmethod
    def _fsw(s):
        s["controller"] = dict(s["controller"], fsw_bounds_hz={"min": 490e3, "typ": 500e3, "max": 510e3, "source": "test"})

    def test_a79_saturation_and_heat_bounds_are_used_not_only_present(self):
        def tiny_bound(s):
            self._fsw(s)
            s["inductor"]["i_sat_min_over_temperature_a"] = {"value": 1.0, "at_drop_pct": 30, "basis": "datasheet", "source": "test"}
        tiny = self._buck(tiny_bound)["L-2"]
        self.assertEqual(tiny.verdict, buck.FINDING)  # was OK at 12.6 A against a 1 A bound
        self.assertIn("of the guaranteed bound", dict(tiny.numbers)["Peak current at full load, worst ripple"])

        def sat_only(s):
            self._fsw(s)
            s["inductor"]["i_sat_min_over_temperature_a"] = {"value": 30.0, "at_drop_pct": 30, "basis": "datasheet", "source": "test"}
            s["inductor"]["l_min_over_current_h"] = {"value": 3.6e-6, "basis": "datasheet", "source": "test"}
        sat = self._buck(sat_only)["L-2"]
        self.assertEqual(sat.verdict, buck.VERIFY)  # a saturation bound does not establish a thermal bound
        self.assertIn("no RMS current limit reviewed for this application is on record", sat.summary)

        def both(s):
            sat_only(s)
            s["inductor"]["i_rms_rated_a"] = {"value": 20.0, "at_ambient_c": 85, "rise_c": 40, "basis": "datasheet", "source": "test"}
            s["intent"]["inductor_rms_limit_a"] = {"value": 18.0, "basis": "thermal review", "source": "test", "reviewed_by": "test engineer", **LIMIT_REVIEW}
        ok = self._buck(both)["L-2"]
        self.assertEqual(ok.verdict, buck.OK)
        self.assertIn("rated RMS 20 A at 85 C ambient, 40 K rise", ok.summary)

        def heat_too_small(s):
            both(s)
            s["inductor"]["i_rms_rated_a"]["value"] = 5.0
        self.assertEqual(self._buck(heat_too_small)["L-2"].verdict, buck.FINDING)  # changing the bound's value changes the result

        def no_ripple_bound(s):
            both(s)
            del s["inductor"]["l_min_over_current_h"]
        self.assertEqual(self._buck(no_ripple_bound)["L-2"].verdict, buck.VERIFY)  # the peak rests on an unbounded ripple

    def test_a80_ripple_uses_the_inductance_lower_bound(self):
        def low_inductance(s):
            self._fsw(s)
            s["inductor"]["l_min_over_current_h"] = {"value": 0.47e-6, "basis": "datasheet", "source": "test"}
        i1 = self._buck(low_inductance)["I-1"]
        self.assertEqual(i1.verdict, buck.FINDING)  # was OK on the zero-current inductance; 41.7 A ripple needs 38.6 A
        self.assertIn("at least 38.6 A", i1.summary)
        self.assertIn("0.47 uH lower bound over current", i1.summary)
        unbounded = self._buck(self._fsw)["I-1"]
        self.assertEqual(unbounded.verdict, buck.VERIFY)  # frequency bounds alone: the ripple is still an estimate
        self.assertIn("zero-current figure", unbounded.summary)

        def sane_bound(s):
            self._fsw(s)
            s["inductor"]["l_min_over_current_h"] = {"value": 3.6e-6, "basis": "datasheet", "source": "test"}
        self.assertEqual(self._buck(sane_bound)["I-1"].verdict, buck.OK)  # positive control
        # The same ripple figure feeds L-2 and I-3: the peak rises to 30.8 A (still under the typical 35 A
        # saturation figure, so VERIFY, not a finding, without a guaranteed bound to compare with).
        l2 = self._buck(low_inductance)["L-2"]
        self.assertEqual(l2.verdict, buck.VERIFY)
        self.assertIn("30.8 A", dict(l2.numbers)["Peak current at full load, worst ripple"])

    def test_a81_gate_charge_condition_must_cover_the_drive(self):
        def at(vgs):
            def change(s):
                self._fsw(s)
                # Round 14 (A-92): the current the charge must cover is bounded only with an inductance bound.
                s["inductor"]["l_min_over_current_h"] = {"value": 3.6e-6, "basis": "datasheet", "source": "test"}
                s["mosfet"] = dict(s["mosfet"], qg_c=dict(s["mosfet"]["qg_c"], at_vgs_v=vgs, at_vds_v=80.0, at_id_a=30.0))
                reviewed_envelope(s)
            return change
        low = self._buck(at(1.0))["Q-2"]
        self.assertEqual(low.verdict, buck.VERIFY)  # was OK: the field was only tested for presence
        self.assertIn("taken at a gate voltage of 1 V, below the 5.3 V of this stage", low.summary)
        self.assertEqual(self._buck(at(5.0))["Q-2"].verdict, buck.VERIFY)  # below the VCC maximum of 5.3 V
        self.assertEqual(self._buck(at(5.3))["Q-2"].verdict, buck.OK)
        self.assertEqual(self._buck(at(10.0))["Q-2"].verdict, buck.OK)      # positive control: the usual datasheet condition

        def bias_rail(s):
            at(5.3)(s)
            s["netlist"]["vccx_rail_v"]["value"] = 6.0  # with VCCX powered the drive is the bias rail
        self.assertEqual(self._buck(bias_rail)["Q-2"].verdict, buck.VERIFY)
        self.assertIn("below the 6 V of this stage", self._buck(bias_rail)["Q-2"].summary)

    def test_d1_needs_maximum_on_and_off_times(self):
        d1 = self._buck(self._fsw)["D-1"]
        self.assertEqual(d1.verdict, buck.VERIFY)
        self.assertIn("typical figures, not maxima", d1.summary)

        def timing(s):
            self._fsw(s)
            s["controller"] = dict(s["controller"], ton_min_max_s={"value": 110e-9, "basis": "datasheet", "source": "test"},
                                   toff_min_max_s={"value": 150e-9, "basis": "datasheet", "source": "test"})
        self.assertEqual(self._buck(timing)["D-1"].verdict, buck.OK)

        def slow(s):
            timing(s)
            s["controller"]["ton_min_max_s"]["value"] = 400e-9  # 2 x 400 ns exceeds the 392 ns on-time at 60 V in
        self.assertEqual(self._buck(slow)["D-1"].verdict, buck.FINDING)  # the maximum is used in the comparison

    def test_example_stage_is_unchanged(self):
        checks = self._buck(lambda s: None)
        self.assertEqual(sorted(i for i, c in checks.items() if c.verdict == buck.OK),
                         ["C-2", "M-1", "N-2", "P-1", "P-2", "P-3", "Q-1", "V-1"])

    # ------------------------------------------------------------------ our own probes after the round 12 fixes
    # The same three patterns Astra raised (A-77, A-78, A-79 to A-81), found on nearby inputs.

    def test_own_probe_text_that_may_change_a_value_is_never_passed_over(self):
        subject = "variant:BASE:refdes:R1"
        for a, b in (("1", "1,5k"), ("2.2", "2.2 4.7"), ("10", "10 E3"), ("10", "10 e3"), ("10", "10 0.5"), ("10", "10 .5"),
                     ("10", "10 5k"), ("10", "10 5R"), ("10", "10R//10R"), ("10", "10R x2"), ("10", "10 (5)")):
            r = self._cmp(a, b)
            self.assertIsNone(r.match, (a, b))  # each was a pass with the text only noted
            self.assertIn("which may change the nominal value", r.reason, (a, b))
        self.assertIsNone(self._cmp("1E3", "1 E3").match)  # was a definite mismatch on a partial parse
        self.assertIn(subject, indeterminate_subjects(self._r1("1", "1,5k", "a")))
        # Recognised attributes are part of the notation. Words and package codes are not: round 13 (A-82)
        # showed that no rule on their characters is safe, so they need the engineer's declaration.
        self.assertIs(self._cmp("10k 1% 0.1W", "10k").match, True)
        declared = frozenset({"aec-q200", "0402", "01005", "thick", "film", "rc0402fr-0710kl"})
        for a, b in (("10k AEC-Q200", "10k"), ("10k 0402", "10k"), ("10k 01005", "10k"),
                     ("10k thick film", "10k"), ("10k RC0402FR-0710KL", "10k")):
            self.assertIsNone(self._cmp(a, b).match, (a, b))
            self.assertIs(compare_values(a, b, ("netlist", "BOM"), letter_point=True, expected_unit="ohm", unit_required=True,
                                         metadata_tokens=declared).match, True, (a, b))
        self.assertIs(compare_values("10k AEC-Q200", "22k", ("netlist", "BOM"), letter_point=True, expected_unit="ohm",
                                     unit_required=True, metadata_tokens=declared).match, False)  # a real difference still fails
        self.assertIn(subject, indeterminate_subjects(self._r1("10k 0402", "10k", "b")))

    def test_own_probe_unread_identical_text_points_to_the_declaration(self):
        # A board whose value field holds part numbers: every resistor is undecided under point 1,
        # and the rule names the declaration that settles it.
        subject = "variant:BASE:refdes:R1"
        d = pilot_design()
        component(d, "R1")["value"] = "CRCW060310K0FKEA"
        rows = [r for r in pilot_bom_rows() if not r[0].startswith("R1")]
        rows += [["R1", "1", "CRCW060310K0FKEA", "R_0402", "Yageo", "RC", ""], ["R4", "1", "10k", "R_0402", "Yageo", "RC0402-10K", ""]]
        numeric = run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, tag="n"))
        self.assertIn(subject, indeterminate_subjects(numeric))
        self.assertIn("1 subject(s) carry the same text on both sides that is not read as a value", numeric.reason)
        self.assertIn("passive_value_prefixes", numeric.reason)
        declared = dict(PILOT_CONFIG, passive_value_prefixes=["C", "L"])  # the engineer: resistors carry part numbers here
        named = run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, config=declared, tag="d"))
        self.assertIn(subject, named.evaluated)
        self.assertNotIn(subject, failed_subjects(named) | indeterminate_subjects(named))
        self.assertNotEqual(named.config_digest, numeric.config_digest)  # the declaration is part of what the pass rests on
        rows[-2][2] = "CRCW060322K0FKEA"  # as part names, a different text is a failure
        self.assertIn(subject, failed_subjects(run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, config=declared, tag="f"))))
        self.assertEqual(self._r1("10k", "10k", "ok").reason,  # no hint when every value is read; coverage is always stated
                         "nominal value compared for 10 subject(s); part-name text compared for 4 subject(s), "
                         "whose nominal values are not compared")

    def test_own_probe_a_detached_grade_letter_is_read_both_ways(self):
        # K, M and G are multipliers and EIA tolerance grades; F is a unit and a grade.
        for a, b in (("10", "10 K"), ("10", "10 M"), ("10", "10 G"), ("10k", "10 K"), ("4M7", "4.7 M"), ("10k F", "10k F")):
            r = self._cmp(a, b)
            self.assertIsNone(r.match, (a, b))  # the first three were definite mismatches, the last a definite conflict
            self.assertIn("may be a tolerance grade or part of the value", r.reason, (a, b))
        self.assertIn("variant:BASE:refdes:R1", indeterminate_subjects(self._r1("10", "10 K", "a")))
        # Every pairing of readings agrees, or nothing is written apart: the result stands. The same letter
        # on both sides is not assumed to mean the same thing on both (round 13, point 4).
        for a, b, expected in (("10 K", "10 K", None), ("10k J", "10k", True), ("10K", "10k", True), ("10 k", "10k", True),
                               ("10K", "10", False), ("10 K", "22 K", False)):
            self.assertIs(self._cmp(a, b).match, expected, (a, b))
        # Outside a numeric class the text is compared whole.
        self.assertFalse(values_match("LM317 K", "LM317", identifier=True))

    def test_own_probe_edif_structure_is_stated_once(self):
        lines = edif_text(pilot_design()).splitlines()

        def find(prefix: str, start: int = 0) -> int:
            return next(k for k in range(start, len(lines)) if lines[k].strip().startswith(prefix))

        def indent(k: int) -> str:
            return lines[k][:len(lines[k]) - len(lines[k].lstrip())]

        def refused(changed: list, message: str) -> None:
            with self.assertRaises(EdifError) as caught:
                parse_altium_edif("\n".join(changed))
            self.assertIn(message, str(caught.exception))

        view = find("(view ", find("(cell (rename CELL_U1"))
        iface = find("(interface", view)
        iface_end = next(k for k in range(iface, len(lines)) if lines[k].strip() == ")")
        extra = [indent(iface) + "(interface", indent(iface) + '  (port (rename &9 "9") (direction INOUT))', indent(iface) + ")"]
        refused(lines[:iface_end + 1] + extra + lines[iface_end + 1:],  # was read as a part with one more pin
                "cell 'CELL-U1' has more than one interface block")
        joined = find("(Joined", find("(Net I2C_SCL"))
        joined_end = next(k for k in range(joined, len(lines)) if lines[k].strip() == ")")
        second = [indent(joined) + "(Joined", indent(joined) + "    (PortRef &6 (InstanceRef U2))", indent(joined) + ")"]
        refused(lines[:joined_end + 1] + second + lines[joined_end + 1:],  # was read as one net holding both lists
                "a net has more than one Joined block")
        refused(lines[:joined + 2] + [lines[joined + 1]] + lines[joined + 2:], "lists pin U2.5 more than once")
        design = find("(design ")
        refused(lines[:design + 2] + [lines[design + 2].replace("SHEET_LIB", "NO_SUCH_LIB")] + lines[design + 2:],
                "the design block has more than one library reference")  # the later, valid one used to win
        contents = find("(contents")
        refused(lines[:contents] + [lines[contents], indent(contents) + ")"] + lines[contents:],
                "has more than one contents block")
        self.assertEqual(len(parse_altium_edif("\n".join(lines)).nets), 11)  # positive control

    def test_own_probe_a_property_stated_twice_with_two_values_is_disputed(self):
        netlist = self.ws.root / "KINDS.NET"
        netlist.write_bytes(protel2_kinds_text().encode("cp1252"))
        plain = derive(netlist, "K", "A")
        kinds = {"R9": "Standard (No BOM)", "NT1": "Net Tie (In BOM)"}
        good = edif_text(plain, properties={c["refdes"]: {"Component Kind": kinds.get(c["refdes"], "Standard"), "Voltage Rating": "50V"}
                                            for c in plain["components"]})
        rows = good.splitlines()
        at = next(k for k, row in enumerate(rows) if '"Voltage Rating"' in row and '"50V"' in row)
        owner = next(rows[k].split()[1] for k in range(at, -1, -1) if rows[k].strip().startswith("(Instance "))

        def derived(name: str, repeat: str) -> dict:
            path = self.ws.root / name
            path.write_bytes("\n".join(rows[:at + 1] + [repeat] + rows[at + 1:]).encode("cp1252"))
            doc = derive(netlist, "K", "A", edif_path=path)
            return doc, next(c for c in doc["components"] if c["refdes"] == owner)

        doc, part = derived("same.EDF", rows[at])  # the export repeats properties; an identical repeat is one statement
        self.assertEqual(part["parameters"]["Voltage Rating"], "50V")
        self.assertNotIn("parameter_conflicts", part)
        doc, part = derived("two.EDF", rows[at].replace('"50V"', '"16V"'))  # was read as 50V: the first one won
        self.assertNotIn("Voltage Rating", part["parameters"])
        self.assertEqual(part["parameter_conflicts"], ["Voltage Rating"])
        self.assertIn(f"{owner} 'Voltage Rating' (stated more than once in the EDIF with different values)",
                      doc["capabilities"]["component_parameters"]["note"])

    def test_own_probe_a_bound_that_contradicts_the_record_is_not_used(self):
        def entry(value: float) -> dict:
            return {"value": value, "basis": "datasheet", "source": "test"}

        def full(s):  # every guaranteed figure present and consistent with the typical ones
            s["controller"] = dict(s["controller"], fsw_bounds_hz={"min": 490e3, "typ": 500e3, "max": 510e3, "source": "test"},
                                   t_delay_isns_max_s=entry(100e-9), ton_min_max_s=entry(60e-9), toff_min_max_s=entry(120e-9))
            s["inductor"]["l_min_over_current_h"] = entry(3.6e-6)
            s["inductor"]["i_sat_min_over_temperature_a"] = dict(entry(30.0), at_drop_pct=30)
            s["inductor"]["i_rms_rated_a"] = dict(entry(20.0), at_ambient_c=85, rise_c=40)
            s["intent"]["inductor_rms_limit_a"] = {"value": 18.0, "basis": "thermal review", "source": "test", "reviewed_by": "test engineer", **LIMIT_REVIEW}
            s["mosfet"] = dict(s["mosfet"], qg_c=dict(s["mosfet"]["qg_c"], at_vgs_v=10.0, at_vds_v=80.0, at_id_a=30.0))
            reviewed_envelope(s)
            s["netlist"]["r_shunt_ohm"]["power_rating_w"] = 5.0

        capped = ("D-1", "L-2", "I-1", "I-2", "I-3", "Q-2")
        sound = self._buck(full)
        self.assertNotIn("R-1", sound)
        self.assertEqual({k: sound[k].verdict for k in capped}, dict.fromkeys(capped, buck.OK))  # positive control

        def with_change(change):
            def apply(s):
                full(s)
                change(s)
            return self._buck(apply)

        cases = (  # (change, record.field, a check that was OK on the bad figure, why)
            (lambda s: s["inductor"].update(l_min_over_current_h=entry(1.0)), "inductor.l_min_over_current_h", "I-1",
             "above the bottom of the tolerance band at zero current"),
            (lambda s: s["inductor"].update(l_min_over_current_h=entry(-1e-6)), "inductor.l_min_over_current_h", "I-1",
             "is not a finite positive number"),
            (lambda s: s["inductor"].update(i_sat_min_over_temperature_a=dict(entry(500.0), at_drop_pct=30)), "inductor.i_sat_min_over_temperature_a", "I-2",
             "above the typical 25 C current for the same 30% drop"),
            (lambda s: s["inductor"].update(i_rms_rated_a=entry(20.0)), "inductor.i_rms_rated_a", None,  # no longer unlocks any OK
             "does not state the ambient temperature and temperature rise"),
            (lambda s: s["controller"].update(t_delay_isns_max_s=entry(1e-12)), "controller.t_delay_isns_max_s", "I-3",
             "a maximum cannot be below it"),
            (lambda s: s["controller"].update(ton_min_max_s=entry(1e-12)), "controller.ton_min_max_s", "D-1",
             "a maximum cannot be below it"),
            (lambda s: s["controller"].update(fsw_bounds_hz={"min": 510e3, "typ": 500e3, "max": 490e3, "source": "test"}),
             "controller.fsw_bounds_hz", "D-1", "not in order"),
            (lambda s: s["controller"].update(fsw_bounds_hz={"min": 1.0, "typ": 1.5, "max": 2.0, "source": "test"}),
             "controller.fsw_bounds_hz", "D-1", "does not overlap"),
        )
        for change, name, ident, why in cases:
            checks = with_change(change)
            if ident:
                self.assertEqual(checks[ident].verdict, buck.VERIFY, name)  # each was OK: the figure was used as given
            self.assertEqual(checks["R-1"].verdict, buck.CANNOT, name)
            self.assertIn(name, checks["R-1"].summary)
            self.assertIn(why, dict(checks["R-1"].numbers)[name], name)
        # The report shows what was set aside.
        stage = buck.load_stage(EXAMPLE_STAGE, PARTS)
        full(stage)
        stage["inductor"]["l_min_over_current_h"] = entry(1.0)
        self.assertIn("Guaranteed figures in the part records", buck.to_markdown(stage, buck.review(stage)))
        self.assertNotIn("R-1", self._buck(lambda s: None))  # the shipped example carries no such figure


# --------------------------------------------------------------------------- review round 13 (A-82 to A-85)


class Round13(Base):
    """Astra's round 13 reproductions, its rulings on points 1 to 9, and the three items it said to build now."""

    SUBJECT = "variant:BASE:refdes:R1"

    def _r1(self, design_value: str, bom_value: str, tag: str, config: dict | None = None):
        d = pilot_design()
        component(d, "R1")["value"] = design_value
        rows = [r for r in pilot_bom_rows() if not r[0].startswith("R1")]
        rows += [["R1", "1", bom_value, "R_0402", "Yageo", "RC", ""], ["R4", "1", "10k", "R_0402", "Yageo", "RC0402-10K", ""]]
        return run_one("R-BOM-003", build_inputs(self.ws, d, bom_rows=rows, config=config, tag=tag))

    def _cmp(self, a: str, b: str, **more):
        return compare_values(a, b, ("netlist", "BOM"), letter_point=True, expected_unit="ohm", unit_required=True, **more)

    # ------------------------------------------------------------------ layer 1

    def test_a82_text_after_a_value_is_unconsumed_unless_declared(self):
        # Each was a pass: a word that states another quantity, a multiplication sign the character list
        # did not hold, and four digits taken for a package code.
        for tag, (a, b) in enumerate((("10", "10 milliohm"), ("10", "10 ×2"), ("10", "10 1000"), ("10", "10 kilo"),
                                      ("10", "10 per cent"), ("10k", "10k 0402"), ("10k", "10k AEC-Q200"))):
            r = self._cmp(a, b)
            self.assertIsNone(r.match, (a, b))
            self.assertIn("text after its value that was not interpreted", r.reason, (a, b))
            self.assertIn("value_metadata_tokens", r.reason)
            self.assertEqual(indeterminate_subjects(self._r1(a, b, f"n{tag}")), {self.SUBJECT}, (a, b))
        # The notation itself still passes: value, unit, and the recognised attributes.
        for a, b in (("10k", "10 k Ohm"), ("10k 1%", "10k"), ("10k 1% 1/4W", "10k 0.25W"), ("4k7", "4.7k"), ("10k J", "10k")):
            self.assertIs(self._cmp(a, b).match, True, (a, b))
        # The engineer's declaration makes a text descriptive, and the pass rests on it.
        declared = dict(PILOT_CONFIG, value_metadata_tokens=["0402", "AEC-Q200"])
        passed = self._r1("10k 0402 AEC-Q200", "10k", "d", declared)
        self.assertIn(self.SUBJECT, passed.evaluated)
        self.assertEqual(failed_subjects(passed) | indeterminate_subjects(passed), set())
        self.assertNotEqual(passed.config_digest, self._r1("10k", "10k", "p").config_digest)
        self.assertEqual(failed_subjects(self._r1("10k 0402", "22k", "f", declared)), {self.SUBJECT})  # a difference still fails
        self.assertEqual(indeterminate_subjects(self._r1("10k 0603", "10k", "o", declared)), {self.SUBJECT})  # only what is declared
        with self.assertRaises(ConfigError):
            config_from_dict(dict(PILOT_CONFIG, value_metadata_tokens=["thick film"]))  # a value field is read word by word
        # Own probe: a declaration cannot hide what the notation itself means. Each of these was accepted, and
        # "10" then matched "10 5", "10 2Ohm" and "10 x2".
        for token in ("5", "k5", "5k", "k", "x2", "\u00d72", "2Ohm", "1/2", "E3", "Ohm", "mV"):
            with self.assertRaises(ConfigError, msg=token):
                config_from_dict(dict(PILOT_CONFIG, value_metadata_tokens=[token]))
        for token in ("0402", "1206", "01005", "AEC-Q200", "thick", "RC0402FR-0710KL"):
            config_from_dict(dict(PILOT_CONFIG, value_metadata_tokens=[token]))  # a digit group or a word may be declared
        # A part name is still compared whole, outside the grammar.
        self.assertTrue(values_match("LM317 AEC-Q100", "lm317 aec-q100", identifier=True))

    def test_point_4_a_grade_letter_is_read_independently_on_each_side(self):
        same = self._cmp("10 K", "10 K")
        self.assertIsNone(same.match)  # was a pass: both sides read as 10 k because that made them agree
        self.assertIn("the readings give different results", same.reason)
        self.assertIsNone(self._cmp("4.7 M", "4.7 M").match)
        # Attached, or a letter that cannot be a multiplier, or readings that all agree.
        for a, b, expected in (("10K", "10K", True), ("10k J", "10k J", True), ("10 K", "22 K", False), ("10 k", "10 k", True)):
            self.assertIs(self._cmp(a, b).match, expected, (a, b))
        # On a capacitor F is the unit either way, so both readings agree.
        self.assertIs(compare_values("10 F", "10F", letter_point=True, expected_unit="F", unit_required=True).match, True)

    def test_point_3_the_rule_says_what_it_compared(self):
        numeric = self._r1("10k", "10k", "n")
        self.assertIn("nominal value compared for 10 subject(s); part-name text compared for 4 subject(s)", numeric.reason)
        named = self._r1("CRCW060310K0FKEA", "CRCW060310K0FKEA", "t", dict(PILOT_CONFIG, passive_value_prefixes=[]))
        self.assertIn(self.SUBJECT, named.evaluated)
        self.assertIn("nominal value compared for 0 subject(s)", named.reason)  # a larger count is not a value check
        self.assertIn("whose nominal values are not compared", named.reason)

    def test_a83_one_property_identifier_per_display_name(self):
        netlist = self.ws.root / "KINDS.NET"
        netlist.write_bytes(protel2_kinds_text().encode("cp1252"))
        plain = derive(netlist, "K", "A")
        kinds = {"R9": "Standard (No BOM)", "NT1": "Net Tie (In BOM)"}
        rows = edif_text(plain, properties={c["refdes"]: {"Component Kind": kinds.get(c["refdes"], "Standard"), "Voltage Rating": "50V"}
                                            for c in plain["components"]}).splitlines()
        at = next(k for k, row in enumerate(rows) if '"Voltage Rating"' in row and '"50V"' in row)
        owner = next(rows[k].split()[1] for k in range(at, -1, -1) if rows[k].strip().startswith("(Instance "))
        other = rows[at].replace('"Voltage Rating"', '"Other"').replace('"50V"', '"25V"')  # same identifier, another name

        def derived(name: str, changed: list) -> tuple:
            path = self.ws.root / name
            path.write_bytes("\n".join(changed).encode("cp1252"))
            doc = derive(netlist, "K", "A", edif_path=path)
            return doc, next(c for c in doc["components"] if c["refdes"] == owner)

        for name, changed in (("after.EDF", rows[:at + 1] + [other] + rows[at + 1:]), ("before.EDF", rows[:at] + [other] + rows[at:])):
            doc, part = derived(name, changed)
            self.assertNotIn("Voltage Rating", part["parameters"], name)  # was kept as 50V, with no conflict recorded
            self.assertNotIn("Other", part["parameters"], name)
            self.assertEqual(part["parameter_conflicts"], ["Other", "Voltage Rating"], name)
            self.assertIn(f"{owner} 'Voltage Rating' (its EDIF identifier and display name do not pair one to one)",
                          doc["capabilities"]["component_parameters"]["note"])
        # One display name under two identifiers is the same doubt.
        two_ids = rows[at].replace("Voltage_Rating", "Voltage_Rating_2").replace('"50V"', '"25V"')
        self.assertIn('"Voltage Rating"', two_ids)
        doc, part = derived("ids.EDF", rows[:at + 1] + [two_ids] + rows[at + 1:])
        self.assertNotIn("Voltage Rating", part["parameters"])
        self.assertIn("Voltage Rating", part["parameter_conflicts"])
        # Positive controls: the file as written, and an identical repeat.
        for name, changed in (("plain.EDF", rows), ("repeat.EDF", rows[:at + 1] + [rows[at]] + rows[at + 1:])):
            doc, part = derived(name, changed)
            self.assertEqual(part["parameters"]["Voltage Rating"], "50V", name)
            self.assertNotIn("parameter_conflicts", part, name)

    def test_item_e_a_not_fitted_row_may_carry_quantity_zero(self):
        def run(rows, tag):
            return run_one("R-BOM-002", build_inputs(self.ws, bom_rows=[r for r in pilot_bom_rows() if not r[0].startswith("R5")] + rows, tag=tag))

        subject = "variant:BASE:bomline:R5"
        zero = run([["R5", "0", "0R", "R_0402", "Yageo", "RC0402-0R", "DNP"]], "a")  # how an ECAD tool writes a Not Fitted row
        self.assertIn(subject, zero.evaluated)  # was a failure: "quantity 0 but 1 designators"
        self.assertEqual(failed_subjects(zero) | indeterminate_subjects(zero), set())
        self.assertIn("quantity 0 on a row the BOM marks not fitted", next(n.message for n in zero.notes if n.subject == subject))
        counted = run([["R5", "1", "0R", "R_0402", "Yageo", "RC0402-0R", "DNP"]], "b")  # quantity as the count is fine too
        self.assertEqual(failed_subjects(counted), set())
        # Quantity 0 never establishes that a row is not fitted.
        fitted = run([["R5", "0", "0R", "R_0402", "Yageo", "RC0402-0R", ""]], "c")
        self.assertEqual(failed_subjects(fitted), {subject})
        wrong = run([["R5", "2", "0R", "R_0402", "Yageo", "RC0402-0R", "DNP"]], "d")  # a wrong count on a Not Fitted row still fails
        self.assertEqual(failed_subjects(wrong), {subject})
        # A BOM with no fitting column: the same row is a mismatch, as before.
        cfg = config_from_dict(PILOT_CONFIG)
        path = self.ws.write_csv("nofit.csv", BOM_HEADER[:-1], [r[:-1] for r in pilot_bom_rows() if not r[0].startswith("R5")]
                                 + [["R5", "0", "0R", "R_0402", "Yageo", "RC0402-0R"]])
        bom = load_bom_csv(path, "BASE", cfg.bom_columns, cfg.dnp_in_value)
        plain = run_one("R-BOM-002", ReviewInputs(design_from_dict(pilot_design()), (bom,), None, cfg))
        self.assertEqual(failed_subjects(plain), {subject})
        self.assertEqual(rule_by_id("R-BOM-002").version, "1.1.0")

    # ------------------------------------------------------------------ layer 2 and the report

    def test_item_f_a_resistance_without_a_unit_is_read_on_a_resistor(self):
        for text, ohms in (("4.7k", 4700.0), ("33", 33.0), ("4k7", 4700.0), ("10k", 10000.0), ("6.49kO", 6490.0), ("0", 0.0),
                           ("10 k Ohm", 10000.0), ("2.2k 1%", 2200.0)):
            self.assertEqual(parse_resistance(text), ohms, text)
        for text in ("10kH", "10k 0402", "about 5k", "RC0402-10K", "10kX", "1e999", ""):
            self.assertIsNone(parse_resistance(text), text)  # the shared value parser, not a second looser one
        cfg = rated_config()
        cfg["i2c_buses"] = buses(dict(I2C, capacitance_pf=50))
        bare = run_one("R-I2C-001", build_inputs(self.ws, rated_design(r_pull="4.7k"), None, cfg, tag="b"))
        self.assertEqual(bare.outcome, Outcome.PASS)  # was indeterminate on every line: "cannot read Resistance = '4.7k'"
        with_unit = run_one("R-I2C-001", build_inputs(self.ws, rated_design(r_pull="4.7kR"), None, cfg, tag="u"))
        self.assertEqual(with_unit.outcome, Outcome.PASS)
        henries = run_one("R-I2C-001", build_inputs(self.ws, rated_design(r_pull="4.7kH"), None, cfg, tag="h"))
        self.assertEqual(henries.outcome, Outcome.INDETERMINATE)  # another dimension is not a resistance
        self.assertEqual(rule_by_id("R-I2C-001").version, "1.3.0")

    def test_item_g_the_report_groups_findings_by_what_they_are_about(self):
        class F:  # the two attributes grouping reads
            def __init__(self, rule_id, finding_id):
                self.rule_id, self.finding_id = rule_id, finding_id

        findings = [F("R-BOM-006", f"F-{i:03}") for i in range(45)] + [F("R-CONN-002", "F-100"), F("R-BOM-001", "F-101"),
                                                                       F("R-I2C-001", "F-102"), F("R-NEW-001", "F-103")]
        groups = grouped_findings(findings)
        self.assertEqual([(title, len(items)) for title, items in groups],
                         [("Electrical and connectivity", 2), ("Assembly and variants", 1), ("Data quality", 45), ("Other", 1)])
        self.assertEqual(sum(len(items) for _t, items in groups), len(findings))  # nothing is left out
        named = [rule for _title, rules in FINDING_GROUPS for rule in rules]
        self.assertEqual(sorted(named), sorted(r.rule_id for r in RULES))  # every rule has a group, once
        # In a real report: the groups in order, each finding listed once.
        cli = CommandLine("test_list_rules_and_check_coverage")
        cli.ws = self.ws
        d = pilot_design()
        component(d, "R1")["value"] = "22k"  # one value mismatch, so that there is an open finding
        design_path = self.ws.write_json("grouped.json", d)
        rows = pilot_bom_rows()
        rows[0] = rows[0][:5] + ["", rows[0][6]]  # and one line with no part number
        bom_path = self.ws.write_csv("grouped.csv", BOM_HEADER, rows)
        code, out, err = cli._run(["run", "--design", str(design_path), "--bom", f"BASE={bom_path}", "--allow-untraced",
                                   "--config", str(self.ws.write_json("grouped_cfg.json", PILOT_CONFIG)),
                                   "--out", str(self.ws.root / "runs_g")])
        self.assertEqual(code, 1, out + err)  # automated checks failed: there are open findings to list
        markdown = (cli._report_dir(out) / "report.md").read_text(encoding="utf-8")
        self.assertIn("| About | Findings | High | By rule |", markdown)
        # Round 14 (point 9): High findings first, whatever they are about; then the groups in order.
        high, quality = markdown.index("### High severity ("), markdown.index("### Data quality: medium and low (")
        self.assertLess(high, quality)
        report = json.loads((cli._report_dir(out) / "report.json").read_text(encoding="utf-8"))
        for finding in report["findings"]:
            self.assertEqual(markdown.count(f"| {finding['finding_id']} |"), 1, finding["finding_id"])

    # ------------------------------------------------------------------ layer 3

    @staticmethod
    def _entry(value: float, **more) -> dict:
        return dict({"value": value, "basis": "datasheet", "source": "test"}, **more)

    def _full(self, s):
        """Every bound on record, each covering the stage; no limit reviewed for the application yet."""
        e = self._entry
        s["controller"] = dict(s["controller"], fsw_bounds_hz={"min": 490e3, "typ": 500e3, "max": 510e3, "source": "test"},
                               t_delay_isns_max_s=e(100e-9), ton_min_max_s=e(60e-9), toff_min_max_s=e(120e-9))
        s["inductor"]["l_min_over_current_h"] = e(3.6e-6)
        s["inductor"]["i_sat_min_over_temperature_a"] = e(30.0, at_drop_pct=30)
        s["inductor"]["i_rms_rated_a"] = e(20.0, at_ambient_c=25, rise_c=40)
        s["mosfet"] = dict(s["mosfet"], qg_c=dict(s["mosfet"]["qg_c"], at_vgs_v=10.0, at_vds_v=80.0, at_id_a=30.0))
        reviewed_envelope(s)
        s["netlist"]["r_shunt_ohm"]["power_rating_w"] = 5.0

    def _buck(self, *changes):
        stage = buck.load_stage(EXAMPLE_STAGE, PARTS)
        self._full(stage)
        for change in changes:
            change(stage)
        return {c.ident: c for c in buck.review(stage)}

    @staticmethod
    def _limit(value: float = 18.0, **more):
        def apply(s):
            s["intent"]["inductor_rms_limit_a"] = dict({"value": value, "basis": "thermal review", "source": "test",
                                                        "reviewed_by": "test engineer", **LIMIT_REVIEW}, **more)
        return apply

    def test_a84_a_datasheet_rms_rating_does_not_carry_a_thermal_conclusion(self):
        rated_only = self._buck()
        self.assertEqual(rated_only["L-2"].verdict, buck.VERIFY)  # was OK: a 20 A rating at 25 C, with no application ambient
        self.assertIn("no RMS current limit reviewed for this application is on record", rated_only["L-2"].summary)
        self.assertNotIn("R-1", rated_only)
        for field, bad in (("rise_c", -40), ("at_ambient_c", float("nan")), ("at_ambient_c", 1000), ("rise_c", 0)):
            checks = self._buck(lambda s, field=field, bad=bad: s["inductor"]["i_rms_rated_a"].update({field: bad}))
            self.assertEqual(checks["L-2"].verdict, buck.VERIFY, (field, bad))  # the first two were OK with no R-1
            self.assertIn("not physically meaningful", dict(checks["R-1"].numbers)["inductor.i_rms_rated_a"], (field, bad))
        # A limit an engineer reviewed for this application is what carries the conclusion, and its value is used.
        reviewed = self._buck(self._limit(18.0))
        self.assertEqual(reviewed["L-2"].verdict, buck.OK)
        self.assertIn("RMS limit for this application 18 A, reviewed by test engineer", reviewed["L-2"].summary)
        self.assertEqual(self._buck(self._limit(8.0))["L-2"].verdict, buck.FINDING)  # 10.1 A rms against 8 A
        # A limit that is not reviewed, not a number, or above the part's own rating is set aside.
        for change, why in ((self._limit(18.0, reviewed_by=""), "does not name the engineer who reviewed it"),
                            (self._limit(float("inf")), "is not a finite positive number"),
                            (self._limit(25.0), "is above the part's rated RMS current (20 A)")):
            checks = self._buck(change)
            self.assertEqual(checks["L-2"].verdict, buck.VERIFY, why)
            self.assertIn(why, dict(checks["R-1"].numbers)["intent.inductor_rms_limit_a"])
        # The datasheet rating can still show a finding.
        self.assertEqual(self._buck(lambda s: s["inductor"]["i_rms_rated_a"].update(value=5.0))["L-2"].verdict, buck.FINDING)
        # Own probe: with no rating on record, a limit above the typical heat figure (24 A) was accepted at 1000 A.
        no_rating = self._buck(lambda s: s["inductor"].pop("i_rms_rated_a"), self._limit(1000.0))
        self.assertEqual(no_rating["L-2"].verdict, buck.VERIFY)
        self.assertIn("above the typical heat-rating current (24 A)", dict(no_rating["R-1"].numbers)["intent.inductor_rms_limit_a"])
        self.assertEqual(self._buck(lambda s: s["inductor"].pop("i_rms_rated_a"), self._limit(18.0))["L-2"].verdict, buck.OK)

    def test_a85_a_gate_charge_bound_must_cover_gate_voltage_drain_voltage_and_drain_current(self):
        def qg(**conditions):
            def apply(s):
                base = {k: v for k, v in s["mosfet"]["qg_c"].items() if not k.startswith("at_")}
                s["mosfet"] = dict(s["mosfet"], qg_c=dict(base, **conditions))
            return apply

        covered = self._buck()
        self.assertEqual(covered["Q-2"].verdict, buck.OK)  # positive control: 10 V, 80 V, 30 A against 5.3 V, 60 V, 12.6 A
        gate_only = self._buck(qg(at_vgs_v=10.0))["Q-2"]
        self.assertEqual(gate_only.verdict, buck.VERIFY)  # was OK on the gate voltage alone
        self.assertIn("the drain voltage it was taken at is not on record", gate_only.summary)
        self.assertIn("the drain current it was taken at is not on record", gate_only.summary)
        ignored = self._buck(qg(at_vgs_v=10.0, at_vds_v=1.0, at_id_a=0.001))["Q-2"]
        self.assertEqual(ignored.verdict, buck.VERIFY)  # was OK: these two conditions were not read at all
        self.assertIn("taken at a drain voltage of 1 V, below the 60 V of this stage", ignored.summary)
        self.assertIn("taken at a drain current of 0.001 A, below the", ignored.summary)
        # Each condition decides on its own, with the gate-charge figure unchanged.
        for conditions in (dict(at_vgs_v=4.5, at_vds_v=80.0, at_id_a=30.0), dict(at_vgs_v=10.0, at_vds_v=48.0, at_id_a=30.0),
                           dict(at_vgs_v=10.0, at_vds_v=80.0, at_id_a=5.0), dict(at_vgs_v=10.0, at_vds_v=float("nan"), at_id_a=30.0)):
            self.assertEqual(self._buck(qg(**conditions))["Q-2"].verdict, buck.VERIFY, conditions)
        self.assertEqual(self._buck(qg(at_vgs_v=5.3, at_vds_v=60.0, at_id_a=30.0))["Q-2"].verdict, buck.OK)  # at the stage's own values
        # Own probe: a negative gate charge gave a negative drive current, which is below any limit.
        for bad in (-1e-9, 0.0, float("nan"), float("inf")):
            broken = self._buck(lambda s, bad=bad: s["mosfet"]["qg_c"].update(max=bad))["Q-2"]
            self.assertEqual(broken.verdict, buck.VERIFY, bad)
            self.assertIn("the maximum gate charge on record is not a finite positive number", broken.summary)

    def test_point_7_a_saturation_bound_states_the_drop_it_is_defined_at(self):
        undefined = self._buck(lambda s: s["inductor"].update(i_sat_min_over_temperature_a=self._entry(30.0)))
        self.assertIn("does not state the inductance drop it is defined at",
                      dict(undefined["R-1"].numbers)["inductor.i_sat_min_over_temperature_a"])
        self.assertEqual(undefined["I-2"].verdict, buck.VERIFY)
        # A bound at another drop is not rejected for exceeding the typical 30% figure (35 A): it is another
        # definition. But it is usable only at a drop the design's policy permits (own probe: a bound of
        # 1000 A defined at a 99% drop was accepted and gave OK).
        def at_40(s):
            s["inductor"].update(i_sat_min_over_temperature_a=self._entry(38.0, at_drop_pct=40))

        other_drop = self._buck(at_40)
        self.assertNotIn("R-1", other_drop)
        self.assertEqual(other_drop["I-2"].verdict, buck.VERIFY)
        self.assertIn("defined at a 40% drop in inductance, more than the 30% this design's policy permits", other_drop["I-2"].summary)
        self.assertEqual(other_drop["L-2"].verdict, buck.VERIFY)
        permitted = self._buck(at_40, lambda s: s["policy"]["inductance_drop_max_pct"].update(value=40), self._limit(18.0))
        self.assertEqual((permitted["I-2"].verdict, permitted["L-2"].verdict), (buck.OK, buck.OK))
        absurd = self._buck(lambda s: s["inductor"].update(i_sat_min_over_temperature_a=self._entry(1000.0, at_drop_pct=99)))
        self.assertEqual(absurd["I-2"].verdict, buck.VERIFY)
        no_policy = self._buck(lambda s: s["policy"].pop("inductance_drop_max_pct"))
        self.assertEqual(no_policy["I-2"].verdict, buck.VERIFY)
        self.assertIn("The policy states no permitted drop in inductance", no_policy["I-2"].summary)
        # At the same drop as a typical figure on record it cannot exceed that figure.
        same_drop = self._buck(lambda s: s["inductor"].update(i_sat_min_over_temperature_a=self._entry(38.0, at_drop_pct=30)))
        self.assertIn("above the typical 25 C current for the same 30% drop",
                      dict(same_drop["R-1"].numbers)["inductor.i_sat_min_over_temperature_a"])
        self.assertEqual(self._buck()["I-2"].verdict, buck.OK)  # positive control: 30 A at a 30% drop


# --------------------------------------------------------------------------- pin records and the rules that use them


class PinChecks(Base):
    """Reviewed pin records, R-PIN-001, R-LIM-001, R-CONN-004, and layout directives in raw exports."""

    LIB = {"Library Name": "Power.IntLib", "Library Reference": "LDO3V3"}

    @staticmethod
    def _evidence(**more) -> dict:
        return dict({"document": "LDO3V3 datasheet", "revision": "C", "sha256": "662b51ef59db27eddf6e550efbfda48599d0846b2a797198fd085ab522ef6f82", "page": "4", "section": "6.1",
                     "basis": "quoted"}, **more)

    def _pin(self, number, name, role, connection="must_connect", **more) -> dict:
        return dict({"number": number, "name": name, "role": role, "connection": connection, "evidence": self._evidence()}, **more)

    @staticmethod
    def _limit(kind, low, high, reference="2", when="always", duration="continuous") -> dict:
        return {"kind": kind, "min_v": low, "max_v": high, "reference": reference, "applies_when": when, "duration": duration}

    def _record(self, pins, library=LIB, footprint="SOT-23-5", mpn=("TI", "TLV1117", "SOT-23-5"), sign=True, change=None) -> dict:
        doc = {"schema": "hwreview.pinrecord/1",
               "identity": {"library_name": library["Library Name"], "library_reference": library["Library Reference"],
                            "footprint": footprint, "pin_numbers_digest": pin_numbers_digest(p["number"] for p in pins)},
               "applies_to": [{"manufacturer": mpn[0], "mpn": mpn[1], "package": mpn[2]}], "pins": pins}
        if change:
            change(doc)
        if sign:
            doc["sign_off"] = {"reviewed_by": "test engineer", "reviewed_on": "2026-12-07", "revision": 1,
                               "content_sha256": content_digest(doc)}
        return doc

    def _ldo(self, sign=True, change=None, vin_limits=None, en=None) -> dict:
        """The record of the test regulator U1: VIN, GND, VOUT, EN."""
        # A recommended range that applies always: what makes this a supply that needs a voltage (round 15, A-101).
        vin = vin_limits if vin_limits is not None else [self._limit("absolute_maximum", -0.3, 40),
                                                         self._limit("recommended", 2.5, 38)]
        return self._record([self._pin("1", "VIN", "supply_input", limits=vin), self._pin("2", "GND", "ground"),
                             self._pin("3", "VOUT", "supply_output"),
                             en or self._pin("4", "EN", "signal_input", limits=[self._limit("absolute_maximum", -0.3, 40)])],
                            sign=sign, change=change)

    def _design(self) -> dict:
        d = pilot_design()
        component(d, "U1")["parameters"] = dict(self.LIB)
        return d

    def _inputs(self, design=None, records=(), config=None, inventory="design", bom_rows=None, tag=""):
        d = design or self._design()
        inputs = build_inputs(self.ws, d, bom_rows=bom_rows, config=config or rated_config(), tag=tag)
        pins = ({c["refdes"]: tuple(p["number"] for p in c["pins"]) for c in d["components"]} if inventory == "design" else inventory)
        record_set = None if records is None else PinRecordSet(tuple(parse_record(doc, name) for name, doc in records))
        return replace(inputs, connectivity=replace(inputs.connectivity, pins=pins), pin_records=record_set)

    def _match(self, **kwargs):
        inputs = self._inputs(**kwargs)
        return inputs.pin_records.match(inputs.design, inputs.boms, inputs.connectivity.pins, inputs.config.passive_value_prefixes)

    # ------------------------------------------------------------------ the record

    def test_a_record_applies_only_on_a_full_match(self):
        ldo = [("ldo.json", self._ldo())]
        matched = self._match(records=ldo)
        self.assertEqual(matched["U1"].record.source, "ldo.json")
        self.assertTrue(matched["U1"].record.signed)
        self.assertIn("does not give the part's library name", matched["U2"].reason)  # no identity: no record
        # Each part of the identity decides on its own.
        d = self._design()
        component(d, "U1")["parameters"]["Library Reference"] = "LDO5V0"
        self.assertEqual(self._match(design=d, records=ldo, tag="a")["U1"].reason, "no record for this library part")
        d = self._design()
        component(d, "U1")["footprint"] = "SOT-89"
        self.assertIn("footprint is 'SOT-89', the record is for 'SOT-23-5'", self._match(design=d, records=ldo, tag="b")["U1"].reason)
        d = self._design()
        inventory = {c["refdes"]: tuple(p["number"] for p in c["pins"]) for c in d["components"]}
        five = self._match(records=ldo, inventory=dict(inventory, U1=("1", "2", "3", "4", "5")), tag="c")["U1"]
        self.assertIn("pin numbers are not the ones the record was written for", five.reason)
        self.assertIn("complete pin list is not established", self._match(records=ldo, inventory=None, tag="d")["U1"].reason)
        rows = [r for r in pilot_bom_rows() if r[0] != "U1"] + [["U1", "1", "LDO3V3", "SOT-23-5", "Other", "OTHER-LDO", ""]]
        other = self._match(records=ldo, bom_rows=rows, tag="e")["U1"]
        self.assertIn("BOM BASE gives Other OTHER-LDO, which the record does not apply to", other.reason)
        d = self._design()
        component(d, "U1")["parameter_conflicts"] = ["Library Reference"]
        self.assertIn("the exports dispute 'Library Reference'", self._match(design=d, records=ldo, tag="f")["U1"].reason)
        # A BOM that leaves the part number blank: the netlist's value names the part, on a class that is not numeric.
        blank = [r for r in pilot_bom_rows() if r[0] != "U1"] + [["U1", "1", "LDO3V3", "SOT-23-5", "", "", ""]]
        self.assertIn("the value field gives LDO3V3, which the record does not apply to",
                      self._match(records=ldo, bom_rows=blank, tag="h")["U1"].reason)
        by_value = [("ldo.json", self._ldo(change=lambda doc: doc["applies_to"].append({"manufacturer": "TI", "mpn": "LDO3V3", "package": "SOT-23-5"})))]
        self.assertIsNotNone(self._match(records=by_value, bom_rows=blank, tag="i")["U1"].record)
        twice = self._match(records=ldo + [("ldo_copy.json", self._ldo())], tag="g")["U1"]
        self.assertIn("2 records match this part", twice.reason)
        self.assertIsNone(twice.record)

    def test_a_record_is_complete_evidenced_and_signed_or_it_is_refused_or_a_draft(self):
        def refused(change, message):
            with self.assertRaises(PinRecordError) as caught:
                parse_record(self._ldo(change=change), "bad.json")
            self.assertIn(message, str(caught.exception))

        refused(lambda doc: doc["pins"].pop(), "a record must list every pin")  # three pins under the digest of four
        refused(lambda doc: doc["pins"][0].update(role="power"), "pins[0].role must be one of")
        refused(lambda doc: doc["pins"][0].update(connection="optional"), "pins[0].connection must be one of")
        refused(lambda doc: doc["pins"][0]["limits"][0].update(reference="9"), "a limit refers to pin 9, which the record does not list")
        refused(lambda doc: doc["pins"][0]["limits"][0].update(min_v=50), "min_v is above max_v")
        refused(lambda doc: doc["pins"][0]["limits"][0].update(max_v=float("inf")), "must be finite numbers or null")
        refused(lambda doc: doc["pins"][0].update(evidence={"document": "x", "basis": "quoted"}),
                "must name the document and its revision")
        refused(lambda doc: doc["pins"][0].update(evidence=self._evidence(basis="derived")), "a derived entry must give its reasoning")
        refused(lambda doc: doc["pins"][0].update(connection="state_dependent"), "needs its condition in words")
        refused(lambda doc: doc.update(applies_to=[]), "applies_to must list at least one manufacturer part number")
        refused(lambda doc: doc.update(extra=1), "unknown keys ['extra']")
        # A sign-off covers the content it was given for. Changed afterwards, the record is a draft.
        signed = self._ldo()
        self.assertTrue(parse_record(signed, "ok.json").signed)
        signed["pins"][3]["role"] = "analog"
        changed = parse_record(signed, "changed.json")
        self.assertFalse(changed.signed)
        self.assertEqual(changed.status, "DRAFT, changed after it was signed")
        self.assertFalse(parse_record(self._ldo(sign=False), "draft.json").signed)
        # From a directory: one bad file refuses the set, naming the file.
        folder = self.ws.root / "records"
        folder.mkdir()
        (folder / "ldo.json").write_text(json.dumps(self._ldo()), encoding="utf-8")
        self.assertEqual(len(load_pin_records(folder).records), 1)
        (folder / "broken.json").write_text(json.dumps(self._ldo(change=lambda doc: doc["pins"].pop())), encoding="utf-8")
        with self.assertRaises(PinRecordError) as caught:
            load_pin_records(folder)
        self.assertIn("broken.json", str(caught.exception))

    # ------------------------------------------------------------------ R-PIN-001

    def test_pin_function_checks_what_the_record_requires(self):
        ldo = [("ldo.json", self._ldo())]
        clean = run_one("R-PIN-001", self._inputs(records=ldo))
        self.assertEqual(clean.outcome, Outcome.PASS)
        self.assertEqual(clean.evaluated, {"refdes:U1:pin:1", "refdes:U1:pin:2"})
        self.assertIn("1 of 16 part(s) have a pin record (1 approved, 0 from a DRAFT record, 0 matched provisionally); "
                      "parts without a record are not checked against a record", clean.reason)
        # A supply input on the part's own ground contradicts the record: a failure.
        d = self._design()
        move_node(d, "U1.1", "GND")
        wrong_supply = run_one("R-PIN-001", self._inputs(design=d, records=ldo, tag="a"))
        self.assertEqual(failed_subjects(wrong_supply), {"refdes:U1:pin:1"})
        self.assertIn("U1.1 (VIN) is a supply input that needs at least 2.5 V against U1.2 (GND) at all times (the datasheet's "
                      "recommended 2.5 V to 38 V), and both are on net GND: there is no voltage across the supply",
                      wrong_supply.failures[0].message)
        self.assertIn(EvidenceKind.DATASHEET, {e.kind for e in wrong_supply.failures[0].evidence})
        self.assertIn("LDO3V3 datasheet, rev C, page 4, 6.1", wrong_supply.failures[0].evidence[2].claim)
        # On a net declared neither way it contradicts nothing: undecided, with the declaration that settles it.
        # (On the first real board this was a supply pin behind a filter, reported as a failure.)
        d = self._design()
        move_node(d, "U1.1", "RESET_N")
        unknown = run_one("R-PIN-001", self._inputs(design=d, records=ldo, tag="a2"))
        self.assertEqual(failed_subjects(unknown), set())
        self.assertIn("is a supply input on net RESET_N, which is not in supply_nets and has no declared voltage",
                      next(r.message for r in unknown.indeterminates if r.subject == "refdes:U1:pin:1"))
        # A ground pin on a rail: read, not failed. A ground pin is the part's local reference, and a part can
        # sit in a shifted domain (round 14).
        d = self._design()
        move_node(d, "U1.2", "+3V3")
        off_ground = run_one("R-PIN-001", self._inputs(design=d, records=ldo, tag="b"))
        self.assertEqual(failed_subjects(off_ground), set())
        self.assertIn("is a ground pin on net +3V3, declared at 3.2 to 3.4 V, not at 0 V. A part can work in a shifted "
                      "reference domain", next(r.message for r in off_ground.leads if r.subject == "refdes:U1:pin:2"))
        self.assertFalse(off_ground.subject_passed("refdes:U1:pin:2"))
        # A pin the datasheet says must not be connected.
        forbidden = [("ldo.json", self._ldo(en=self._pin("4", "NC", "no_internal_connection", "must_not_connect")))]
        connected = run_one("R-PIN-001", self._inputs(records=forbidden, tag="c"))
        self.assertEqual(failed_subjects(connected), {"refdes:U1:pin:4"})
        self.assertIn("U1.4 (NC) must not be connected, and it is on net /pwr/EN with R5.2, R6.2", connected.failures[0].message)
        # Where the library type and the record disagree, it is said, not silently overridden.
        timing = [("ldo.json", self._ldo(en=self._pin("4", "TIMER", "analog", needs_external_source=False)))]
        noted = run_one("R-PIN-001", self._inputs(records=timing, tag="d"))
        note = next(n.message for n in noted.notes if n.subject == "refdes:U1:pin:4")
        self.assertIn("the library types this pin as an input; the record says analog, and that it needs no external source", note)
        analog = [("ldo.json", self._ldo(en=self._pin("4", "UVLO", "analog")))]  # analog, but it does need its divider
        self.assertEqual([n for n in run_one("R-PIN-001", self._inputs(records=analog, tag="d2")).notes], [])
        # Nothing is concluded without the declarations or without records.
        undeclared = dict(PILOT_CONFIG, supply_nets=[])
        self.assertIn("refdes:U1:pin:1", indeterminate_subjects(run_one("R-PIN-001", self._inputs(records=ldo, config=undeclared, tag="e"))))
        none = run_one("R-PIN-001", self._inputs(records=None, tag="f"))
        self.assertEqual(none.outcome, Outcome.INDETERMINATE)
        self.assertIn("no pin records were given", none.reason)

    def test_a_draft_record_cannot_pass_and_can_still_find(self):
        draft = [("ldo.json", self._ldo(sign=False))]
        clean = run_one("R-PIN-001", self._inputs(records=draft))
        self.assertEqual(clean.outcome, Outcome.INDETERMINATE)  # the same record, signed, passes
        self.assertIn("Exploratory: ldo.json is a DRAFT, not signed. A result that rests on one of these can raise a "
                      "finding; it is not a pass and cannot close a finding", clean.reason)
        d = self._design()
        move_node(d, "U1.1", "GND")
        found = run_one("R-PIN-001", self._inputs(design=d, records=draft, tag="a"))
        self.assertEqual(found.outcome, Outcome.FAIL)
        self.assertIn("DRAFT, not signed", found.failures[0].evidence[2].claim)
        self.assertIn("also incomplete", found.reason)
        for rule in ("R-LIM-001", "R-CONN-004"):
            self.assertNotEqual(run_one(rule, self._inputs(records=draft, tag=rule)).outcome, Outcome.PASS, rule)

    def test_two_terminals_of_one_part_on_one_net_is_a_review_lead(self):
        fet = {"Library Name": "Discrete.IntLib", "Library Reference": "NFET"}

        def design(gate_net: str) -> dict:
            d = self._design()
            add_part(d, "Q1", _pins(("1", "G", "passive"), ("2", "D", "passive"), ("3", "S", "passive")), value="NFET", footprint="SOT-23")
            component(d, "Q1")["parameters"] = dict(fet)
            add_net(d, "SW", "Q1.3")
            next(n for n in d["nets"] if n["name"] == "VIN")["nodes"].append({"refdes": "Q1", "pin": "2"})
            move_node(d, "Q1.1", gate_net)
            return d

        record = [("nfet.json", self._record([self._pin("1", "G", "signal_input", terminal="gate"),
                                              self._pin("2", "D", "passive", terminal="drain"),
                                              self._pin("3", "S", "passive", terminal="source")],
                                             library=fet, footprint="SOT-23", mpn=("Onsemi", "NFET-1", "SOT-23")))]
        rows = pilot_bom_rows() + [["Q1", "1", "NFET", "SOT-23", "Onsemi", "NFET-1", ""]]
        tied = run_one("R-PIN-001", self._inputs(design=design("SW"), records=record, bom_rows=rows))
        self.assertEqual(failed_subjects(tied), set())  # never a wiring error, and since round 14 not a finding at all
        lead = next(r for r in tied.leads if r.subject == "refdes:Q1:terminals:SW")
        self.assertIn("review lead: Q1 has its gate and source on the same net (SW). This can be deliberate", lead.message)
        self.assertNotEqual(tied.outcome, Outcome.PASS)  # a rule with a lead has not passed
        apart = run_one("R-PIN-001", self._inputs(design=design("GATE"), records=record, bom_rows=rows, tag="a"))
        self.assertEqual((failed_subjects(apart), list(apart.leads)), (set(), []))

    # ------------------------------------------------------------------ R-LIM-001

    def test_pin_limits_against_declared_rails(self):
        def run(vin_limits, design=None, tag=""):
            return run_one("R-LIM-001", self._inputs(design=design, records=[("ldo.json", self._ldo(vin_limits=vin_limits))], tag=tag))

        subject = "refdes:U1:pin:1"
        within = run([self._limit("absolute_maximum", -0.3, 40)])  # VIN is declared at 9 to 36 V
        self.assertIn(subject, within.evaluated)
        self.assertEqual(failed_subjects(within), set())
        self.assertIn("net:/pwr/EN", indeterminate_subjects(within))  # the EN pin's net has no declared voltage
        self.assertIn("pins with a limit not judged: U1.4", next(r.message for r in within.indeterminates if r.subject == "net:/pwr/EN"))
        over = run([self._limit("absolute_maximum", -0.3, 30)], tag="a")
        self.assertEqual(failed_subjects(over), {subject})
        self.assertIs(over.failures[0].severity, Severity.HIGH)
        self.assertIn("U1.1 (VIN): net VIN is declared at 9 to 36 V; the datasheet's absolute maximum -0.3 V to 30 V is exceeded",
                      over.failures[0].message)
        recommended = run([self._limit("absolute_maximum", -0.3, 40), self._limit("recommended", 2.5, 30)], tag="b")
        self.assertEqual(failed_subjects(recommended), {subject})
        self.assertIs(recommended.failures[0].severity, Severity.MEDIUM)
        self.assertIn("(a recommended limit, inside the absolute maximum)", recommended.failures[0].message)
        # Found on the first real board: a rail that can be off does not violate a recommended minimum, and a
        # pin beyond its absolute maximum is reported once, not again against the recommended range.
        off_rail = run([self._limit("absolute_maximum", -0.3, 40), self._limit("recommended", 12, 38)], tag="b2")  # VIN from 9 V
        self.assertEqual(failed_subjects(off_rail), set())
        both = run([self._limit("recommended", 2.5, 28), self._limit("absolute_maximum", -0.3, 30)], tag="b3")
        self.assertEqual([f.severity for f in both.failures], [Severity.HIGH])
        under = run([self._limit("absolute_maximum", 10, 40)], tag="c")
        self.assertIn("is undercut", under.failures[0].message)
        # What is not judged is said: a limit for a state, a reference that is not at 0 V, a transient limit.
        state = run([self._limit("absolute_maximum", -0.3, 30, when="EN is high")], tag="d")
        # Said once per part and reason, naming the pins (round 15), not once per pin.
        self.assertIn("U1: 1 pin(s) on declared nets not judged (1 (VIN)): the absolute maximum -0.3 V to 30 V applies only "
                      "when EN is high", next(r.message for r in state.indeterminates if r.subject == "refdes:U1:limits"))
        self.assertFalse(state.subject_passed(subject))
        d = self._design()
        move_node(d, "U1.2", "+3V3")
        floating = run([self._limit("absolute_maximum", -0.3, 30)], design=d, tag="e")
        self.assertIn("is referred to pin 2, which is not on a net declared at 0 V",
                      next(r.message for r in floating.indeterminates if r.subject == "refdes:U1:limits"))
        transient = run([self._limit("absolute_maximum", -0.3, 30, duration="transient")], tag="f")
        self.assertNotIn(subject, transient.evaluated | failed_subjects(transient) | indeterminate_subjects(transient))
        cfg = rated_config()
        del cfg["rail_voltages"]
        undeclared = run_one("R-LIM-001", self._inputs(records=[("ldo.json", self._ldo())], config=cfg, tag="g"))
        self.assertEqual(undeclared.outcome, Outcome.INDETERMINATE)
        self.assertIn("rail_voltages not declared", undeclared.reason)

    def test_an_open_drain_output_pulled_up_above_its_limit_is_a_review_lead(self):
        sup = {"Library Name": "Power.IntLib", "Library Reference": "SUPERVISOR"}

        def design(rail: str) -> dict:
            d = self._design()
            add_part(d, "U9", _pins(("1", "PG", "open_collector"), ("2", "GND", "power_in"), ("3", "VDD", "power_in")),
                     value="SUP", footprint="SOT-23")
            component(d, "U9")["parameters"] = dict(sup)
            add_part(d, "R9", passive2(), value="10k", footprint="R_0402")
            add_net(d, "PG_N", "U9.1", "R9.1")
            for net, node in (("GND", ("U9", "2")), ("+3V3", ("U9", "3")), (rail, ("R9", "2"))):
                next(n for n in d["nets"] if n["name"] == net)["nodes"].append({"refdes": node[0], "pin": node[1]})
            return d

        record = [("sup.json", self._record([self._pin("1", "PG", "open_drain_output", limits=[self._limit("absolute_maximum", -0.3, 6.5)]),
                                             self._pin("2", "GND", "ground"), self._pin("3", "VDD", "supply_input")],
                                            library=sup, footprint="SOT-23", mpn=("TI", "SUP-1", "SOT-23")))]
        rows = pilot_bom_rows() + [["U9", "1", "SUP", "SOT-23", "TI", "SUP-1", ""], ["R9", "1", "10k", "R_0402", "Yageo", "RC0402-10K", ""]]
        high = run_one("R-LIM-001", self._inputs(design=design("VIN"), records=record, bom_rows=rows))
        self.assertEqual(failed_subjects(high), set())  # round 14 (A-89): a resistor to a rail is not the pin's voltage
        lead = next(r for r in high.leads if r.subject == "refdes:U9:pin:1")
        self.assertIn("is an open-drain output with an absolute maximum of 6.5 V, and net PG_N has a resistor (R9; fitted in "
                      "BASE) to VIN, declared up to 36 V. Whether the pin reaches that voltage is not established", lead.message)
        low = run_one("R-LIM-001", self._inputs(design=design("+3V3"), records=record, bom_rows=rows, tag="a"))
        self.assertEqual(list(low.leads), [])
        self.assertFalse(low.subject_passed("refdes:U9:pin:1"))  # and the resistor gives no pass either
        self.assertIn("net:PG_N", indeterminate_subjects(low))

    # ------------------------------------------------------------------ R-CONN-004

    def test_pins_on_no_net_are_listed_and_judged_against_the_record(self):
        mcu = {"Library Name": "MCU.IntLib", "Library Reference": "MCU"}

        def record(connection, **more):
            pins = [self._pin(str(n), f"P{n}", "bidirectional") for n in range(1, 11)]
            pins[6] = self._pin("7", "GPIO7", "bidirectional", connection, **more)
            return [("mcu.json", self._record(pins, library=mcu, footprint="QFN-32", mpn=("Microchip", "MCU-32", "QFN-32")))]

        def design() -> dict:
            d = self._design()
            component(d, "U2")["parameters"] = dict(mcu)
            return d

        # U2 pin 7 is on no net in the test design.
        bare = run_one("R-CONN-004", self._inputs(records=None))
        self.assertEqual(indeterminate_subjects(bare), {"refdes:U2"})
        self.assertIn("U2 (MCU): 1 pin(s) on no net and no pin record to say whether that is allowed", bare.indeterminates[0].message)
        self.assertTrue(bare.indeterminates[0].message.endswith(": 7"))
        self.assertIn("refdes:U1", bare.evaluated)
        self.assertNotIn("refdes:MH1", bare.evaluated)  # a mounting hole is in ignore_unconnected_prefixes
        allowed = run_one("R-CONN-004", self._inputs(design=design(), records=record("may_be_unused"), tag="a"))
        self.assertEqual(allowed.outcome, Outcome.PASS)
        self.assertIn("refdes:U2:pin:7", allowed.evaluated)
        required = run_one("R-CONN-004", self._inputs(design=design(), records=record("must_connect"), tag="b"))
        self.assertEqual(failed_subjects(required), {"refdes:U2:pin:7"})
        self.assertIn("U2.7 (GPIO7) is on no net, and the datasheet requires it to be connected", required.failures[0].message)
        depends = run_one("R-CONN-004", self._inputs(design=design(), records=record("state_dependent", condition="boot mode is serial"), tag="c"))
        self.assertIn("depends on: boot mode is serial", depends.indeterminates[0].message)
        # A part whose pin list is not the record's is not judged by it.
        d = design()
        inventory = {c["refdes"]: tuple(p["number"] for p in c["pins"]) for c in d["components"]}
        extra = run_one("R-CONN-004", self._inputs(design=d, records=record("may_be_unused"), inventory=dict(inventory, U2=inventory["U2"] + ("11",)), tag="d"))
        self.assertIn("pin numbers are not the ones the record was written for", extra.indeterminates[0].message)
        self.assertTrue(extra.indeterminates[0].message.endswith(": 7, 11"))
        # A report that does not list every pin cannot support the rule.
        csv_only = run_one("R-CONN-004", self._inputs(records=None, inventory=None, tag="e"))
        self.assertEqual(csv_only.outcome, Outcome.INDETERMINATE)
        self.assertIn("needs the EDIF export", csv_only.reason)

    def test_an_unwired_part_and_a_two_pin_part_with_one_pin_open_are_review_leads_without_a_record(self):
        # Asked for by the design owner after the second board: a capacitor with one pin on no net showed only
        # as a "not judged" line, and an LED was placed with neither pin wired.
        def design(*parts) -> dict:
            d = self._design()
            for ref, pins, net_pins in parts:
                add_part(d, ref, pins, value=ref + "-VALUE", footprint="FP")
                for pin in net_pins:
                    next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": ref, "pin": pin})
            return d

        three = _pins(("1", "A", "passive"), ("2", "B", "passive"), ("3", "C", "passive"))
        run = run_one("R-CONN-004", self._inputs(records=None, design=design(
            ("C9", passive2(), ("1",)),      # a capacitor with one terminal open
            ("D9", passive2(), ()),          # an LED with neither pin wired
            ("J9", passive2(), ("1",)),      # a two-pin connector with one contact unused
            ("Q9", three, ("1", "2")),       # a three-pin part with one pin open: needs its record
            ("C8", passive2(), ("1", "2")))))  # positive control
        self.assertEqual(failed_subjects(run), set())  # round 14 (A-93): true of the drawing, not a failure
        by_subject = {r.subject: r for r in run.leads}
        self.assertEqual(set(by_subject), {"refdes:C9", "refdes:D9"})
        self.assertIn("C9 (C9-VALUE) is a two-pin part with pin 2 on no net (fitting unknown in BASE). Where it is fitted it "
                      "does nothing with one terminal open", by_subject["refdes:C9"].message)
        self.assertIn("D9 (D9-VALUE) is not connected to anything: all 2 of its pins are on no net (fitting unknown in BASE)",
                      by_subject["refdes:D9"].message)
        self.assertLessEqual({"refdes:J9", "refdes:Q9", "refdes:U2"}, indeterminate_subjects(run))  # still need a record
        self.assertIn("refdes:C8", run.evaluated)
        self.assertNotIn("refdes:C8", failed_subjects(run) | indeterminate_subjects(run))
        # A declared class is left out, as before: a jumper shunt that is on no net by design.
        cfg = rated_config(ignore_unconnected_prefixes=["MH", "H", "FID", "D"])
        quiet = run_one("R-CONN-004", self._inputs(records=None, config=cfg, design=design(("D9", passive2(), ())), tag="a"))
        self.assertNotIn("refdes:D9", failed_subjects(quiet) | indeterminate_subjects(quiet))
        # Where a record exists it decides, pin by pin.
        cap = {"Library Name": "Passive.IntLib", "Library Reference": "CAP"}
        d = design(("C9", passive2(), ("1",)))
        component(d, "C9")["parameters"] = dict(cap)
        record = [("cap.json", self._record([self._pin("1", "1", "passive"), self._pin("2", "2", "passive", "may_be_unused")],
                                            library=cap, footprint="FP", mpn=("Any", "CAP-1", "0402")))]
        rows = pilot_bom_rows() + [["C9", "1", "100nF", "FP", "Any", "CAP-1", ""]]  # a capacitor's value does not name the part
        allowed = run_one("R-CONN-004", self._inputs(design=d, records=record, bom_rows=rows, tag="b"))
        self.assertEqual(failed_subjects(allowed), set())
        self.assertIn("refdes:C9:pin:2", allowed.evaluated)

    # ------------------------------------------------------------------ through the command line

    def test_a_run_with_pin_records_cites_them_and_says_what_is_a_draft(self):
        cli = CommandLine("test_list_rules_and_check_coverage")
        cli.ws = self.ws
        d = self._design()
        move_node(d, "U1.1", "GND")
        design_path = self.ws.write_json("pins_design.json", d)
        edf = self.ws.root / "pins.EDF"
        edf.write_bytes(edif_text(d).encode("cp1252"))
        records = self.ws.root / "pin_records"
        records.mkdir()
        (records / "ldo.json").write_text(json.dumps(self._ldo(sign=False)), encoding="utf-8")
        code, out, err = cli._run(["run", "--design", str(design_path), "--connectivity", str(edf),
                                   "--bom", f"BASE={self.ws.write_csv('pins_bom.csv', BOM_HEADER, pilot_bom_rows())}",
                                   "--config", str(self.ws.write_json("pins_cfg.json", rated_config())),
                                   "--pin-records", str(records), "--allow-untraced", "--out", str(self.ws.root / "runs_p")])
        self.assertEqual(code, 1, out + err)
        run_dir = cli._report_dir(out)
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("pin_record:ldo.json", [i["role"] for i in manifest["inputs"]])
        markdown = (run_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("pin records: 1 loaded", markdown)
        self.assertIn("Not approved evidence: ldo.json (DRAFT, not signed)", markdown)
        self.assertIn("U1.1 (VIN) is a supply input that needs at least 2.5 V against U1.2 (GND) at all times", markdown)
        (records / "broken.json").write_text("{}", encoding="utf-8")
        code, _out, err = cli._run(["run", "--design", str(design_path), "--pin-records", str(records), "--allow-untraced",
                                    "--out", str(self.ws.root / "runs_q")])
        self.assertNotEqual(code, 0)
        self.assertIn("broken.json", err)

    # ------------------------------------------------------------------ layout directives in raw exports

    RULE = "Length Constraint [Min Length = 0mm    Max Length = 50mm]"

    def test_layout_directives_in_a_protel_netlist_are_read_and_nothing_else_is(self):
        plain = parse_protel(protel2_text())
        block = "{\r\nWIND_ACT\r\n" + self.RULE + "\r\n}\r\n"
        read = parse_protel(protel2_text() + block + block.replace("Length Constraint", "Matched Net Lengths"))
        self.assertEqual([(net, rule) for net, rule, _line in read.directives],
                         [("WIND_ACT", self.RULE), ("WIND_ACT", self.RULE.replace("Length Constraint", "Matched Net Lengths"))])
        self.assertEqual(read.nets, plain.nets)  # no connectivity in a directive
        self.assertEqual(read.components, plain.components)

        def refused(text, message):
            with self.assertRaises(AltiumParseError) as caught:
                parse_protel(text)
            self.assertIn(message, str(caught.exception))

        refused(protel2_text() + block.replace("WIND_ACT", "NO_SUCH_NET"), "names net 'NO_SUCH_NET', which the file does not define")
        refused(protel2_text() + "{\r\nWIND_ACT\r\n" + self.RULE + "\r\nsecond line\r\n}\r\n", "must be exactly four lines")
        refused(protel2_text() + "{\r\nWIND_ACT\r\n" + self.RULE + "\r\n", "must be exactly four lines")  # never closed
        refused(protel2_text() + block + "(\r\nLATE\r\nR1-1 Resistor 10 k 0603-1 Passive      \r\n)\r\n",
                "a component or net block after a layout directive")
        refused(protel2_text() + "stray\r\n", "unexpected text outside a block")  # an unknown line is still refused

    def test_layout_directives_in_an_edif_net_are_read_and_nothing_else_is(self):
        lines = edif_text(pilot_design()).splitlines()
        net = next(k for k, l in enumerate(lines) if l.strip().startswith("(Net I2C_SCL"))
        joined_end = next(k for k in range(net, len(lines)) if lines[k].strip() == ")")
        pad = lines[net + 1][:len(lines[net + 1]) - len(lines[net + 1].lstrip())]
        directives = [pad + '(Property ClassName (String "BUS_A" ))', pad + f'(Property Rule (String "{self.RULE}" ))']
        read = parse_altium_edif("\n".join(lines[:joined_end + 1] + directives + lines[joined_end + 1:]))
        self.assertEqual([(n, kind, text) for n, kind, text, _line in read.net_directives],
                         [("I2C_SCL", "class", "BUS_A"), ("I2C_SCL", "rule", self.RULE)])
        plain = parse_altium_edif("\n".join(lines))
        self.assertEqual([(name, nodes) for name, nodes, _l in read.nets], [(name, nodes) for name, nodes, _l in plain.nets])
        self.assertEqual({k: v.properties for k, v in read.instances.items()}, {k: v.properties for k, v in plain.instances.items()})

        def refused(changed, message):
            with self.assertRaises(EdifError) as caught:
                parse_altium_edif("\n".join(changed))
            self.assertIn(message, str(caught.exception))

        refused(lines[:joined_end + 1] + [pad + '(Property Impedance (String "50" ))'] + lines[joined_end + 1:],
                "net property 'Impedance' is not one this reader knows")
        refused(lines[:net + 1] + [directives[0]] + lines[net + 1:], "net property 'ClassName' before the net's Joined block")
        refused(lines[:joined_end] + [directives[1]] + lines[joined_end:], "property outside a component instance")  # inside Joined

    def test_a_design_file_records_the_directives_and_whether_the_exports_agree(self):
        netlist = self.ws.root / "KINDS.NET"
        base_text = protel2_kinds_text()
        netlist.write_bytes(base_text.encode("cp1252"))
        plain = derive(netlist, "K", "A")
        self.assertNotIn("layout_directives", plain["derivation"])  # nothing to record: older design files still verify
        name = plain["nets"][0]["name"]
        netlist.write_bytes((base_text + "{\r\n" + name + "\r\n" + self.RULE + "\r\n}\r\n").encode("cp1252"))
        rows = edif_text(plain).splitlines()
        net = next(k for k, l in enumerate(rows) if l.strip().startswith("(Net ") and name in l)
        joined_end = next(k for k in range(net, len(rows)) if rows[k].strip() == ")")

        def edf(file_name: str, rule: str) -> Path:
            path = self.ws.root / file_name
            path.write_bytes("\n".join(rows[:joined_end + 1] + [f'(Property ClassName (String "BUS_A" ))', f'(Property Rule (String "{rule}" ))']
                                       + rows[joined_end + 1:]).encode("cp1252"))
            return path

        doc = derive(netlist, "K", "A", edif_path=edf("same.EDF", self.RULE))
        record = doc["derivation"]["layout_directives"]
        self.assertEqual((record["nets"], record["exports_agree"]), ([name], True))
        self.assertEqual(record["netlist"], [{"net": name, "rule": self.RULE}])
        self.assertEqual(doc["nets"], plain["nets"])
        self.assertEqual(verify_derivation(doc, netlist, None, self.ws.root / "same.EDF"), [])
        other = derive(netlist, "K", "A", edif_path=edf("other.EDF", "Matched Net Lengths [Tolerance = 5mm]"))
        self.assertFalse(other["derivation"]["layout_directives"]["exports_agree"])  # a baseline discrepancy to explain

    def test_a_pin_moved_in_an_export_that_carries_directives_is_still_detected(self):
        d = pilot_design()
        lines = edif_text(d).splitlines()
        net = next(k for k, l in enumerate(lines) if l.strip().startswith("(Net I2C_SCL"))
        joined_end = next(k for k in range(net, len(lines)) if lines[k].strip() == ")")
        with_directives = lines[:joined_end + 1] + [f'(Property Rule (String "{self.RULE}" ))'] + lines[joined_end + 1:]

        def validate(changed, tag):
            path = self.ws.root / f"dir{tag}.EDF"
            path.write_bytes("\n".join(changed).encode("cp1252"))
            inputs = build_inputs(self.ws, d, tag=tag)
            return run_one("R-VAL-001", replace(inputs, connectivity=load_connectivity(path, EdifReport.REGEX)))

        self.assertEqual(validate(with_directives, "a").outcome, Outcome.PASS)
        pin = next(k for k in range(net, joined_end) if "PortRef" in with_directives[k])
        self.assertEqual(validate(with_directives[:pin] + with_directives[pin + 1:], "b").outcome, Outcome.FAIL)


from hwreview.bom import read_quantity  # noqa: E402
from hwreview.findings import Finding  # noqa: E402
from hwreview.layoutrules import parse_layout_rule, unverified_families  # noqa: E402
from hwreview.parsers.altium import _layout_directives  # noqa: E402
from hwreview.report import is_review_lead  # noqa: E402


class Round14(Base):
    """Astra's round 14 reproductions (A-86 to A-95), its rulings, and the report changes that follow from them."""

    AT = "2026-12-07T00:00:00Z"
    MCU = {"Library Name": "MCU.IntLib", "Library Reference": "MCU"}
    SUP = {"Library Name": "Power.IntLib", "Library Reference": "SUPERVISOR"}

    def setUp(self):
        super().setUp()
        self.p = PinChecks("test_a_record_applies_only_on_a_full_match")  # its record and design helpers
        self.p.ws = self.ws
        self.r13 = Round13("test_point_3_the_rule_says_what_it_compared")  # its fully bounded buck stage

    # ------------------------------------------------------------------ helpers

    def _mcu_record(self, connection, sign=True, **more):
        pins = [self.p._pin(str(n), f"P{n}", "bidirectional") for n in range(1, 11)]
        pins[6] = self.p._pin("7", "GPIO7", "bidirectional", connection, **more)
        return [("mcu.json", self.p._record(pins, library=self.MCU, footprint="QFN-32", mpn=("Microchip", "MCU-32", "QFN-32"),
                                            sign=sign))]

    def _mcu_design(self, wire_pin_7=False) -> dict:
        d = self.p._design()
        component(d, "U2")["parameters"] = dict(self.MCU)
        if wire_pin_7 == "alone":
            add_net(d, "GPIO7", "U2.7")  # listed on a net that holds nothing else: connected to nothing (A-96)
        elif wire_pin_7:
            next(n for n in d["nets"] if n["name"] == "RESET_N")["nodes"].append({"refdes": "U2", "pin": "7"})
        return d

    def _supervisor(self, upper="100k", lower=None, rows=(), extra_node=None):
        """An open-drain power-good output U9.1 on net PG_N with R9 to VIN, and optionally R8 to ground."""
        d = self.p._design()
        add_part(d, "U9", _pins(("1", "PG", "open_collector"), ("2", "GND", "power_in"), ("3", "VDD", "power_in")),
                 value="SUP", footprint="SOT-23")
        component(d, "U9")["parameters"] = dict(self.SUP)
        add_part(d, "R9", passive2(), value=upper, footprint="R_0402")
        nodes = ["U9.1", "R9.1"]
        grounded = [("U9", "2")]
        if lower:
            add_part(d, "R8", passive2(), value=lower, footprint="R_0402")
            nodes.append("R8.1")
            grounded.append(("R8", "2"))
        if extra_node:
            nodes.append(extra_node)
        add_net(d, "PG_N", *nodes)
        for net, members in (("GND", grounded), ("+3V3", [("U9", "3")]), ("VIN", [("R9", "2")])):
            next(n for n in d["nets"] if n["name"] == net)["nodes"] += [{"refdes": r, "pin": p} for r, p in members]
        record = [("sup.json", self.p._record(
            [self.p._pin("1", "PG", "open_drain_output", limits=[self.p._limit("absolute_maximum", -0.3, 6.5)]),
             self.p._pin("2", "GND", "ground"), self.p._pin("3", "VDD", "supply_input")],
            library=self.SUP, footprint="SOT-23", mpn=("TI", "SUP-1", "SOT-23")))]
        bom = pilot_bom_rows() + [["U9", "1", "SUP", "SOT-23", "TI", "SUP-1", ""]] + list(rows)
        return d, record, bom

    def _lifecycle(self, rule, subject, failing, apparent_fixes, verified_fix, changed_requirements=()):
        """A signed failure; apparent fixes on unapproved evidence, and approved changes to the requirement itself,
        must leave it open; a fix that meets the original requirement closes it."""
        register = Register("PILOT-1")
        first = run_one(rule, failing)
        self.assertIn(subject, failed_subjects(first), rule)
        register.apply_runs([first], "run-1", self.AT)
        finding = register.by_key()[(rule, subject)]
        self.assertEqual(finding.evidence_status, "approved pin record")
        for number, (inputs, why) in enumerate(apparent_fixes, start=2):
            run = run_one(rule, inputs)
            self.assertNotIn(subject, failed_subjects(run), (rule, number))  # the failure is gone from the run
            self.assertFalse(run.subject_passed(subject), (rule, number))    # and the subject has not passed
            self.assertNotEqual(run.outcome, Outcome.PASS, (rule, number))
            update = register.apply_runs([run], f"run-{number}", self.AT)
            self.assertEqual(update.closed, [], (rule, number))              # was: verified closed (A-86)
            self.assertIs(finding.lifecycle, Lifecycle.OPEN, (rule, number))
            self.assertIn(why, finding.not_reverified, (rule, number))
        for number, inputs in enumerate(changed_requirements, start=20):
            # An approved record that now states another requirement. The subject passes against the new one;
            # the finding was about the old one, which nothing has compared (round 15, A-97).
            run = run_one(rule, inputs)
            self.assertTrue(run.subject_passed(subject), (rule, number))
            update = register.apply_runs([run], f"run-{number}", self.AT)
            self.assertEqual(update.closed, [], (rule, number))
            self.assertIs(finding.lifecycle, Lifecycle.OPEN, (rule, number))
            self.assertIn(f"did not compare {finding.obligations[0]}", finding.not_reverified, (rule, number))
        last = run_one(rule, verified_fix)
        self.assertTrue(last.subject_passed(subject), rule)
        update = register.apply_runs([last], "run-last", self.AT)
        self.assertEqual(update.closed, [finding.finding_id], rule)
        self.assertIs(finding.lifecycle, Lifecycle.VERIFIED_CLOSED, rule)

    # ------------------------------------------------------------------ A-86

    def test_a86_a_draft_record_cannot_close_a_voltage_limit_finding(self):
        def inputs(limit, sign, tag, vin_max=36):
            ldo = self.p._ldo(sign=sign, vin_limits=[self.p._limit("absolute_maximum", -0.3, limit)])
            cfg = rated_config()
            cfg["rail_voltages"] = dict(RAILS, rails=[dict(r, max_v=vin_max) if r["net"] == "VIN" else r for r in RAILS["rails"]])
            return self.p._inputs(records=[("ldo.json", ldo)], config=cfg, tag=tag)

        # Signed: 36 V on a 30 V pin. A draft that says 40 V is not a fix. Nor is the same statement signed: that
        # changes the requirement, and the finding was about 30 V. Bringing the rail under 30 V is the fix.
        self._lifecycle("R-LIM-001", "refdes:U1:pin:1", inputs(30, True, "a"),
                        [(inputs(40, False, "b"), "ldo.json is a DRAFT, not signed")], inputs(30, True, "d", vin_max=28),
                        changed_requirements=[inputs(40, True, "c")])

    def test_a86_a_draft_record_cannot_close_a_pin_function_finding(self):
        on_ground = self.p._design()
        move_node(on_ground, "U1.1", "GND")
        signed, draft = [("ldo.json", self.p._ldo())], [("ldo.json", self.p._ldo(sign=False))]
        other_role = [("ldo.json", self.p._ldo(sign=False, change=lambda doc: doc["pins"][0].update(role="signal_input")))]
        self._lifecycle(
            "R-PIN-001", "refdes:U1:pin:1", self.p._inputs(design=on_ground, records=signed, tag="a"),
            [(self.p._inputs(design=on_ground, records=other_role, tag="b"), "ldo.json is a DRAFT, not signed"),  # the role changed in a draft
             (self.p._inputs(records=draft, tag="c"), "ldo.json is a DRAFT, not signed")],                     # the wiring fixed, the record unsigned
            self.p._inputs(records=signed, tag="d"))

    def test_a86_a_draft_record_cannot_close_a_pin_on_no_net_finding(self):
        def inputs(connection, sign, tag, wired=False):
            return self.p._inputs(design=self._mcu_design(wired), records=self._mcu_record(connection, sign=sign), tag=tag)

        subject = "refdes:U2:pin:7"
        self._lifecycle("R-CONN-004", subject, inputs("must_connect", True, "a"),
                        [(inputs("may_be_unused", False, "b"), "mcu.json is a DRAFT, not signed")],
                        inputs("must_connect", True, "c2", wired=True),
                        changed_requirements=[inputs("may_be_unused", True, "c")])
        # Wiring the pin to another pin is read from the exports, not from the record, so it closes the finding
        # whatever stands behind the record: the requirement to connect the pin is met.
        register = Register("PILOT-1")
        register.apply_runs([run_one("R-CONN-004", inputs("must_connect", True, "d"))], "run-1", self.AT)
        wired = run_one("R-CONN-004", inputs("must_connect", False, "e", wired=True))
        self.assertEqual(len(register.apply_runs([wired], "run-2", self.AT).closed), 1)
        # A draft failure is kept, and says what stands behind it.
        draft = run_one("R-CONN-004", inputs("must_connect", False, "f"))
        self.assertEqual(failed_subjects(draft), {subject})
        self.assertEqual(draft.failures[0].context["evidence_status"], "DRAFT pin record")

    def test_a86_no_subject_passes_on_a_draft_record_or_a_provisional_match(self):
        subject = "refdes:U1:pin:1"
        signed, draft = [("ldo.json", self.p._ldo())], [("ldo.json", self.p._ldo(sign=False))]
        for rule in ("R-PIN-001", "R-LIM-001"):
            self.assertTrue(run_one(rule, self.p._inputs(records=signed, tag=rule + "s")).subject_passed(subject), rule)
            unsigned = run_one(rule, self.p._inputs(records=draft, tag=rule + "d"))
            self.assertFalse(unsigned.subject_passed(subject), rule)  # was True in all three rules
            self.assertIn("ldo.json is a DRAFT, not signed", unsigned.skipped[subject])
            self.assertEqual(unsigned.verified_aspects(subject), frozenset())
        # A signed record matched on an identity nothing establishes is no better: the BOM gives no manufacturer.
        rows = [r for r in pilot_bom_rows() if r[0] != "U1"] + [["U1", "1", "LDO3V3", "SOT-23-5", "", "TLV1117", ""]]
        provisional = run_one("R-LIM-001", self.p._inputs(records=signed, bom_rows=rows, tag="p"))
        self.assertFalse(provisional.subject_passed(subject))
        self.assertEqual(provisional.outcome, Outcome.INDETERMINATE)
        self.assertIn("ldo.json is matched provisionally: no BOM or library parameter states the manufacturer of tlv1117",
                      provisional.reason)
        self.assertEqual(provisional.coverage["with a provisional match"], 1)

    # ------------------------------------------------------------------ A-87

    def test_a87_a_record_is_matched_on_every_statement_of_identity(self):
        ldo = [("ldo.json", self.p._ldo())]
        self.assertTrue(self.p._match(records=ldo)["U1"].approved)  # positive control: BOM gives TI TLV1117
        # A library parameter that names another part is not overridden by the BOM.
        d = self.p._design()
        component(d, "U1")["parameters"]["Manufacturer Part Number"] = "OTHER-LDO"
        conflict = self.p._match(design=d, records=ldo, tag="a")["U1"]
        self.assertIsNone(conflict.record)  # was matched
        self.assertIn("library parameter 'Manufacturer Part Number' gives OTHER-LDO, which the record does not apply to", conflict.reason)
        # The same part number from another manufacturer is another part.
        rows = [r for r in pilot_bom_rows() if r[0] != "U1"] + [["U1", "1", "LDO3V3", "SOT-23-5", "Some Other Maker", "TLV1117", ""]]
        maker = self.p._match(records=ldo, bom_rows=rows, tag="b")["U1"]
        self.assertIsNone(maker.record)  # was matched
        self.assertIn("BOM BASE gives Some Other Maker TLV1117, which the record does not apply to", maker.reason)
        # A record that names both statements applies: whichever is fitted, it was written for it.
        both = [("ldo.json", self.p._ldo(change=lambda doc: doc["applies_to"].append(
            {"manufacturer": "Some Other Maker", "mpn": "TLV1117", "package": "SOT-23-5"})))]
        self.assertTrue(self.p._match(records=both, bom_rows=rows, tag="c")["U1"].approved)
        d = self.p._design()
        component(d, "U1")["parameters"].update({"Manufacturer Part Number": "tlv1117", "Manufacturer": "ti"})
        self.assertTrue(self.p._match(design=d, records=ldo, tag="d")["U1"].approved)  # agreeing statements, any case
        # The exports disputing a part-number parameter leave the identity unsettled.
        d = self.p._design()
        component(d, "U1")["parameter_conflicts"] = ["Manufacturer Part Number"]
        self.assertIn("the exports dispute 'Manufacturer Part Number'", self.p._match(design=d, records=ldo, tag="e")["U1"].reason)
        # A substitution in another variant's BOM that the record does not name.
        inputs = self.p._inputs(records=ldo, tag="f")
        base = inputs.boms[0]
        alt = replace(base, variant="ALT", lines=tuple(replace(l, mpn="TLV1117-ALT") if "U1" in l.refdes else l for l in base.lines))
        swapped = inputs.pin_records.match(inputs.design, (base, alt), inputs.connectivity.pins, inputs.config.passive_value_prefixes)
        self.assertIn("BOM ALT gives TI TLV1117-ALT, which the record does not apply to", swapped["U1"].reason)
        # Absence is not contradiction, and is not establishment either: a provisional match.
        rows = [r for r in pilot_bom_rows() if r[0] != "U1"] + [["U1", "1", "LDO3V3", "SOT-23-5", "", "TLV1117", ""]]
        no_maker = self.p._match(records=ldo, bom_rows=rows, tag="g")["U1"]
        self.assertIsNotNone(no_maker.record)
        self.assertFalse(no_maker.approved)
        self.assertEqual(no_maker.status, "approved pin record, provisional match")
        blank = [r for r in pilot_bom_rows() if r[0] != "U1"] + [["U1", "1", "LDO3V3", "SOT-23-5", "", "", ""]]
        by_value = [("ldo.json", self.p._ldo(change=lambda doc: doc["applies_to"].append(
            {"manufacturer": "TI", "mpn": "LDO3V3", "package": "SOT-23-5"})))]
        value_only = self.p._match(records=by_value, bom_rows=blank, tag="h")["U1"]
        self.assertIn("the part number is taken from the value field alone", value_only.provisional)
        self.assertFalse(value_only.approved)
        # Own probe: a library that lists alternates numbers them, and each is a statement of what may be fitted.
        d = self.p._design()
        component(d, "U1")["parameters"].update({"Manufacturer Part Number 1": "TLV1117", "Manufacturer 1": "TI",
                                                 "Manufacturer Part Number 2": "OTHER-LDO", "Manufacturer 2": "Other"})
        alternate = self.p._match(design=d, records=ldo, tag="i")["U1"]
        self.assertIn("library parameter 'Manufacturer Part Number 2' gives Other OTHER-LDO, which the record does not apply to",
                      alternate.reason)
        d = self.p._design()
        component(d, "U1")["parameter_conflicts"] = ["Manufacturer 2"]
        self.assertIn("the exports dispute 'Manufacturer 2'", self.p._match(design=d, records=ldo, tag="j")["U1"].reason)
        # One record is for one package.
        with self.assertRaises(PinRecordError) as caught:
            parse_record(self.p._ldo(change=lambda doc: doc["applies_to"].append(
                {"manufacturer": "TI", "mpn": "TLV1117-DCY", "package": "SOT-223"})), "two.json")
        self.assertIn("applies_to names more than one package (sot-223, sot-23-5)", str(caught.exception))

    # ------------------------------------------------------------------ A-88, A-95

    def _refused(self, change, message, sign=True):
        with self.assertRaises(PinRecordError) as caught:
            parse_record(self.p._ldo(change=change, sign=sign), "bad.json")
        self.assertIn(message, str(caught.exception))

    def test_a88_a_key_the_schema_does_not_name_is_refused_at_every_level(self):
        def misspelt(doc):
            limit = doc["pins"][0]["limits"][0]
            limit["max_volts"] = limit.pop("max_v")

        self._refused(misspelt, "pins[0].limits[0]: unknown keys ['max_volts']")  # was accepted, signed, with no upper limit
        self._refused(lambda doc: doc["pins"][0]["limits"][0].pop("max_v"), "a limit states both min_v and max_v")
        self._refused(lambda doc: doc["identity"].update(footprnt="x"), "identity: unknown keys ['footprnt']")
        self._refused(lambda doc: doc["applies_to"][0].update(pkg="x"), "applies_to[0]: unknown keys ['pkg']")
        self._refused(lambda doc: doc["pins"][0].update(conection="must_connect"), "pins[0]: unknown keys ['conection']")
        self._refused(lambda doc: doc["pins"][0]["evidence"].update(pg="4"), "pins[0].evidence: unknown keys ['pg']")
        # Two statements that contradict each other are refused, not read in some order (round 14).
        self._refused(lambda doc: doc["pins"][0].update(connection="must_not_connect"),
                      "a supply_input pin cannot be must_not_connect")
        # Positive controls: an explicit null is a statement, and a comment is allowed where the schema names it.
        open_ended = parse_record(self.p._ldo(vin_limits=[self.p._limit("absolute_maximum", -0.3, None)]), "ok.json")
        self.assertIsNone(open_ended.pins["1"].limits[0].max_v)
        self.assertTrue(parse_record(self.p._ldo(change=lambda doc: doc["pins"][0].update(_comment="checked")), "ok.json").signed)

    def test_a95_a_sign_off_is_complete_and_well_formed_or_the_record_is_refused(self):
        def signed_with(**changes):
            doc = self.p._ldo()
            for key, value in changes.items():
                if value is None:
                    del doc["sign_off"][key]
                else:
                    doc["sign_off"][key] = value
            return doc

        def refused(message, **changes):
            with self.assertRaises(PinRecordError) as caught:
                parse_record(signed_with(**changes), "bad.json")
            self.assertIn(message, str(caught.exception))

        refused("sign_off.revision must be a whole number, 1 or more", revision=None, reviewed_on="not-a-date")  # was signed
        refused("sign_off.reviewed_on must be a calendar date written YYYY-MM-DD", reviewed_on="not-a-date")
        refused("sign_off.reviewed_on must be a calendar date written YYYY-MM-DD", reviewed_on="2026-13-40")
        refused("sign_off.reviewed_on must be a calendar date written YYYY-MM-DD", reviewed_on="7 December 2026")
        for bad in (0, -1, True, "1", 1.5):
            refused("sign_off.revision must be a whole number, 1 or more", revision=bad)
        refused("sign_off.reviewed_by must be a non-empty string", reviewed_by=" ")
        refused("sign_off.content_sha256 must be the record's content digest", content_sha256="yes")
        refused("sign_off: unknown keys ['approved']", approved=True)
        # A stale digest is another matter: a well-formed sign-off over content that has since changed. A draft.
        stale = self.p._ldo()
        stale["pins"][3]["role"] = "analog"
        self.assertEqual(parse_record(stale, "stale.json").status, "DRAFT, changed after it was signed")
        ok = parse_record(self.p._ldo(), "ok.json")
        self.assertEqual((ok.signed, ok.status), (True, "reviewed by test engineer, 2026-12-07, revision 1"))
        # The shipped example is a record the tool takes as approved evidence, so it shows every field one needs.
        example = json.loads((SKILL_ROOT / "references" / "examples" / "pin_record_example.json").read_text(encoding="utf-8"))
        self.assertTrue(parse_record(example, "example.json").signed)

    def test_a_signed_record_with_incomplete_evidence_is_a_draft(self):
        def evidence(**changes):
            def apply(doc):
                for key, value in changes.items():
                    if value is None:
                        doc["pins"][0]["evidence"].pop(key, None)
                    else:
                        doc["pins"][0]["evidence"][key] = value
            return apply

        no_digest = parse_record(self.p._ldo(change=evidence(sha256=None)), "a.json")
        self.assertEqual((no_digest.signed, no_digest.status), (False, "DRAFT, 1 pin(s) give no SHA-256 of the document (1)"))
        no_place = parse_record(self.p._ldo(change=evidence(page=None, section=None)), "b.json")
        self.assertIn("1 pin(s) give no page or section (1)", no_place.status)
        # A role read from a symbol name with no datasheet read is an inference, and says so; it is never approved.
        inferred = parse_record(self.p._ldo(change=evidence(basis="inferred", reasoning="pin is named VIN", document=None,
                                                             revision=None, sha256=None)), "c.json")
        self.assertIn("1 pin(s) rest on inference from a symbol or pin name, not on a datasheet (1)", inferred.status)
        self._refused(evidence(basis="inferred"), "an inferred entry must give its reasoning")
        self._refused(evidence(sha256="abc"), "evidence.sha256 must be the document's SHA-256")
        run = run_one("R-LIM-001", self.p._inputs(records=[("ldo.json", self.p._ldo(change=evidence(sha256=None)))]))
        self.assertFalse(run.subject_passed("refdes:U1:pin:1"))
        # A finding does not credit a datasheet with what nobody read in one (seen on the first real board: a
        # requirement inferred from a symbol was reported as "the datasheet requires").
        def guessed(doc):
            evidence(basis="inferred", reasoning="pin is named VIN", document=None, revision=None, sha256=None)(doc)
            doc["pins"][0]["limits"][0]["max_v"] = 30
        over = run_one("R-LIM-001", self.p._inputs(records=[("ldo.json", self.p._ldo(change=guessed))], tag="i")).failures[0]
        self.assertIn("the record's absolute maximum -0.3 V to 30 V, inferred with no datasheet read, is exceeded", over.message)
        self.assertNotIn("datasheet's", over.message)
        self.assertEqual(over.context["evidence_status"], "DRAFT pin record; this pin inferred, no datasheet read")
        self.assertIn("inferred from the symbol or pin name, no datasheet read (pin is named VIN)", over.evidence[-1].claim)
        d = self._mcu_design()
        loose = self._mcu_record("must_connect", sign=False, evidence={"basis": "inferred", "reasoning": "pin is named GPIO7"})
        open_pin = run_one("R-CONN-004", self.p._inputs(design=d, records=loose, tag="j")).failures[0]
        self.assertIn("is on no net, and the record, inferred from the pin name with no datasheet read, requires it to be connected",
                      open_pin.message)

    # ------------------------------------------------------------------ A-89

    def test_a89_a_resistor_to_a_rail_is_not_the_pin_voltage(self):
        subject = "refdes:U9:pin:1"

        def run(tag, config=None, **kwargs):
            d, record, bom = self._supervisor(**kwargs)
            return run_one("R-LIM-001", self.p._inputs(design=d, records=record, bom_rows=bom, config=config, tag=tag))

        fitted = [["R9", "1", "100k", "R_0402", "Yageo", "RC-100K", ""], ["R8", "1", "1k", "R_0402", "Yageo", "RC-1K", ""]]
        divider = run("a", lower="1k", rows=fitted)  # 36 V x 1k / 101k is about 0.36 V at the pin
        self.assertEqual(failed_subjects(divider), set())  # was: fails as 36 V on a 6.5 V pin
        lead = next(r for r in divider.leads if r.subject == subject)
        self.assertIn("net PG_N has a resistor (R9; fitted in BASE) to VIN, declared up to 36 V", lead.message)
        self.assertIn("it depends on what else is on the net (1 other pin(s): R8.1) and on which parts are fitted", lead.message)
        self.assertFalse(divider.subject_passed(subject))
        # The upper resistor not fitted in the only build: nothing to read.
        dnp = [["R9", "1", "100k", "R_0402", "Yageo", "RC-100K", "DNP"], fitted[1]]
        unfitted = run("b", lower="1k", rows=dnp)
        self.assertEqual((failed_subjects(unfitted), list(unfitted.leads)), (set(), []))  # was: the same failure
        # Fitting not established (the resistor is on no BOM): still a lead, and the lead says so.
        unknown = run("c")
        self.assertIn("(R9; fitting unknown in BASE)", next(r for r in unknown.leads if r.subject == subject).message)
        # A competing driver on the net is named, not reasoned about.
        driven = run("d", rows=fitted[:1], extra_node="U2.7")
        self.assertIn("(1 other pin(s): U2.7)", next(r for r in driven.leads if r.subject == subject).message)
        # The engineer settles it by declaring the net's range. Then, and only then, it is judged.
        def declared(low, high):
            cfg = rated_config()
            cfg["rail_voltages"] = dict(cfg["rail_voltages"], rails=cfg["rail_voltages"]["rails"] + [{"net": "PG_N", "min_v": low, "max_v": high}])
            return cfg

        over = run("e", config=declared(0, 36), rows=fitted[:1])
        self.assertEqual(failed_subjects(over), {subject})
        self.assertIn("net PG_N is declared at 0 to 36 V; the datasheet's absolute maximum -0.3 V to 6.5 V is exceeded", over.failures[0].message)
        within = run("f", config=declared(0, 0.4), lower="1k", rows=fitted)
        self.assertTrue(within.subject_passed(subject))
        self.assertEqual(within.verified_aspects(subject), {"absolute maximum, upper limit 6.5 V against pin 2",
                                                            "absolute maximum, lower limit -0.3 V against pin 2"})

    def test_a_voltage_pass_names_what_was_compared_and_what_was_not(self):
        subject = "refdes:U1:pin:1"

        def run(tag, limits):
            return run_one("R-LIM-001", self.p._inputs(records=[("ldo.json", self.p._ldo(vin_limits=limits))], tag=tag))

        limit = self.p._limit
        full = run("a", [limit("absolute_maximum", -0.3, 40), limit("recommended", 12, 38),
                         limit("absolute_maximum", -0.3, 45, duration="transient")])  # VIN is declared at 9 to 36 V
        self.assertEqual(full.verified_aspects(subject), {"absolute maximum, upper limit 40 V against pin 2",
                                                          "absolute maximum, lower limit -0.3 V against pin 2",
                                                          "recommended range, upper limit 38 V against pin 2"})
        note = next(n for n in full.notes if n.subject == subject)
        self.assertIn("within its absolute maximum, upper limit 40 V against pin 2; ", note.message)
        self.assertIn("recommended range, upper limit 38 V against pin 2. Not compared: a transient limit", note.message)
        self.assertIn("the recommended minimum of 12 V (operating range)", note.message)
        self.assertEqual(set(note.uncompared), {"a transient limit", "the recommended minimum"})
        self.assertEqual([n for n in run("b", [limit("absolute_maximum", -0.3, 40)]).notes if n.subject == subject], [])
        # One finding per pin, however many limits it breaks, at the severity of the worst.
        both = run("c", [limit("recommended", 2.5, 28), limit("absolute_maximum", 10, 30)])
        self.assertEqual([(f.subject, f.severity) for f in both.failures], [(subject, Severity.HIGH)])
        self.assertEqual(both.failures[0].context["aspect"], "absolute maximum, upper limit 30 V against pin 2")

    # ------------------------------------------------------------------ A-90, A-93

    def test_a90_a_part_missing_from_the_pin_inventory_is_incomplete_not_passed(self):
        d = self.p._design()
        inventory = {c["refdes"]: tuple(x["number"] for x in c["pins"]) for c in d["components"]}
        complete = run_one("R-CONN-004", self.p._inputs(records=None, inventory=inventory))
        self.assertEqual(indeterminate_subjects(complete), {"refdes:U2"})  # positive control: U2 pin 7 is on no net
        missing = run_one("R-CONN-004", self.p._inputs(records=None, tag="a", inventory={k: v for k, v in inventory.items() if k != "U2"}))
        self.assertEqual(missing.outcome, Outcome.INDETERMINATE)  # was PASS
        self.assertIn("the EDIF export lists no pins for this part, so whether it has a pin on no net is not established",
                      next(r.message for r in missing.indeterminates if r.subject == "refdes:U2"))
        self.assertFalse(missing.subject_passed("refdes:U2"))
        d2 = self.p._design()
        add_part(d2, "X9", [], value="TP", footprint="TP")  # own probe: a part with an empty pin list is not "no open pins"
        empty = run_one("R-CONN-004", self.p._inputs(design=d2, records=None, tag="c", inventory=dict(inventory, X9=())))
        self.assertIn("refdes:X9", indeterminate_subjects(empty))
        self.assertFalse(empty.subject_passed("refdes:X9"))
        # An inventory that lacks a pin the netlist has on a net: the exports disagree, and nothing is concluded.
        short = run_one("R-CONN-004", self.p._inputs(records=None, tag="b", inventory=dict(inventory, U1=inventory["U1"][1:])))
        message = next(r.message for r in short.indeterminates if r.subject == "refdes:U1")
        self.assertIn("the two exports do not agree about this part's pins; on a net in the netlist and not in the EDIF pin list: 1", message)
        self.assertFalse(short.subject_passed("refdes:U1"))

    def test_a93_an_open_pin_is_a_lead_where_the_part_is_fitted_and_nothing_where_it_is_not(self):
        def run(tag, row=None, records=None, mark=None):
            d = self.p._design()
            add_part(d, "C9", passive2(), value="100nF", footprint="C_0402")
            next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": "C9", "pin": "1"})
            if mark:
                mark(d)
            rows = pilot_bom_rows() + ([row] if row else [])
            return run_one("R-CONN-004", self.p._inputs(design=d, records=records, bom_rows=rows, tag=tag))

        not_fitted = run("a", ["C9", "1", "100nF", "C_0402", "Murata", "CAP-1", "DNP"])
        self.assertEqual((failed_subjects(not_fitted), [r.subject for r in not_fitted.leads]), (set(), []))  # was a Medium finding
        self.assertIn("no variant fits the part (not fitted in BASE): not judged", not_fitted.skipped["refdes:C9"])
        fitted = run("b", ["C9", "1", "100nF", "C_0402", "Murata", "CAP-1", ""])
        self.assertEqual(failed_subjects(fitted), set())
        self.assertIn("is a two-pin part with pin 2 on no net (fitted in BASE)", next(r.message for r in fitted.leads).replace("\n", " "))
        # With a record the requirement is the datasheet's, and it still holds only for a build that has the part.
        cap = {"Library Name": "Passive.IntLib", "Library Reference": "CAP"}
        record = [("cap.json", self.p._record([self.p._pin("1", "1", "passive"), self.p._pin("2", "2", "passive")],
                                              library=cap, footprint="C_0402", mpn=("Murata", "CAP-1", "0402")))]
        mark = lambda d: component(d, "C9").update(parameters=dict(cap))  # noqa: E731
        required = run("c", ["C9", "1", "100nF", "C_0402", "Murata", "CAP-1", ""], records=record, mark=mark)
        self.assertEqual(failed_subjects(required), {"refdes:C9:pin:2"})
        self.assertIn("the datasheet requires it to be connected (passive); the part is fitted in BASE", required.failures[0].message)
        absent = run("d", ["C9", "1", "100nF", "C_0402", "Murata", "CAP-1", "DNP"], records=record, mark=mark)
        self.assertEqual(failed_subjects(absent), set())
        self.assertIn("no variant fits the part", absent.skipped["refdes:C9:pin:2"])

    # ------------------------------------------------------------------ R-PIN-001 rulings

    def test_pin_contradiction_checks_are_made_independently_and_claim_only_what_they_compare(self):
        ldo = [("ldo.json", self.p._ldo())]
        clean = run_one("R-PIN-001", self.p._inputs(records=ldo))
        self.assertEqual(clean.verified_aspects("refdes:U1:pin:1"), {"supply against pin 2"})
        self.assertEqual(clean.verified_aspects("refdes:U1:pin:2"), {"ground at 0 V"})
        # Two nets declared at the same fixed voltage: no voltage across the supply as declared.
        d = self.p._design()
        add_net(d, "AGND", "U1.1")
        next(n for n in d["nets"] if n["name"] == "VIN")["nodes"][:] = [n for n in next(
            n for n in d["nets"] if n["name"] == "VIN")["nodes"] if (n["refdes"], n["pin"]) != ("U1", "1")]
        cfg = rated_config()
        cfg["rail_voltages"] = dict(cfg["rail_voltages"], rails=cfg["rail_voltages"]["rails"] + [{"net": "AGND", "min_v": 0, "max_v": 0}])
        level = run_one("R-PIN-001", self.p._inputs(design=d, records=ldo, config=cfg, tag="a"))
        self.assertEqual(failed_subjects(level), {"refdes:U1:pin:1"})
        self.assertIn("net AGND and net GND are both declared at 0 V: there is no voltage across the supply", level.failures[0].message)
        # A pin that must not be connected is judged whatever else is undecided about the part.
        reserved = [("ldo.json", self.p._ldo(en=self.p._pin("4", "RSVD", "signal_input", "must_not_connect")))]
        undeclared = dict(PILOT_CONFIG, supply_nets=[])
        mixed = run_one("R-PIN-001", self.p._inputs(records=reserved, config=undeclared, tag="b"))
        self.assertEqual(failed_subjects(mixed), {"refdes:U1:pin:4"})
        self.assertIn("refdes:U1:pin:1", indeterminate_subjects(mixed))
        self.assertEqual(mixed.failures[0].context["aspect"], "left unconnected")

    # ------------------------------------------------------------------ A-91, A-92

    def test_a91_a_resistance_is_read_under_the_rules_the_value_comparison_uses(self):
        for text in ("10 K", "4.7 M", "1 G", "10 F", "10k 0402", "10k milliohm", "10kH", ""):
            self.assertIsNone(parse_resistance(text), text)  # the first two were 10 000 and 4 700 000 ohms
        for text, ohms in (("10k", 10e3), ("4k7", 4.7e3), ("4.7 kΩ", 4.7e3), ("10 K R", 10e3), ("10k J", 10e3),
                           ("10k 1%", 10e3), ("33", 33.0), ("0R", 0.0)):
            self.assertEqual(parse_resistance(text), ohms, text)
        self.assertIsNone(read_quantity("10 K", "ohm", letter_point=True))
        self.assertEqual(read_quantity("10k 0402", "ohm", letter_point=True, metadata_tokens=frozenset({"0402"})), 10000)
        self.assertIsNone(read_quantity("100nF", "ohm"))

    def test_a92_a_gate_charge_bound_needs_a_bounded_current_and_a_reviewed_envelope(self):
        self.assertEqual(self.r13._buck()["Q-2"].verdict, buck.OK)  # positive control: bounded current, reviewed envelope
        no_envelope = self.r13._buck(lambda s: s["intent"].pop("gate_charge_envelope"))["Q-2"]
        self.assertEqual(no_envelope.verdict, buck.VERIFY)  # three covered test conditions are not a guaranteed envelope

        def estimated(s):
            s["inductor"].pop("l_min_over_current_h")
            s["mosfet"]["qg_c"]["at_id_a"] = 13.0  # above the 12.6 A estimate

        checks = self.r13._buck(estimated)
        self.assertEqual((checks["Q-2"].verdict, checks["I-1"].verdict), (buck.VERIFY, buck.VERIFY))  # Q-2 was OK
        self.assertIn("is an estimate, not a bound, so the current the gate charge must cover is not established", checks["Q-2"].summary)
        for missing in ("reviewed_by", "evidence"):
            partial = self.r13._buck(lambda s, missing=missing: s["intent"].update(
                gate_charge_envelope={k: v for k, v in QG_ENVELOPE.items() if k != missing}))
            self.assertEqual(partial["Q-2"].verdict, buck.VERIFY, missing)
            self.assertIn("no reviewed gate-charge envelope for this stage is on record", partial["Q-2"].summary)
        # Point 6: a reviewed application limit says what it rests on and what it covers, not only who reviewed it.
        self.assertEqual(self.r13._buck(self.r13._limit(18.0))["L-2"].verdict, buck.OK)
        bare = self.r13._buck(self.r13._limit(18.0), lambda s: s["intent"]["inductor_rms_limit_a"].pop("conditions"))
        self.assertEqual(bare["L-2"].verdict, buck.VERIFY)
        self.assertIn("does not give the review it rests on and the stage conditions", dict(bare["R-1"].numbers)["intent.inductor_rms_limit_a"])

    # ------------------------------------------------------------------ A-94

    def test_a94_only_a_layout_rule_is_read_as_a_layout_directive(self):
        def block(payload: str) -> str:
            return protel2_text() + "{\r\nWIND_ACT\r\n" + payload + "\r\n}\r\n"

        for payload in ("U1-1 U2-1", "R1-1 Resistor 10 k 0603-1 Passive", "some free text", "Length Constraint",
                        "Length Constraint [Max Length = 50mm] U1-1", "Length Constraint [U1-1 U2-1]",
                        "Length Constraint [Max Length = fifty]", "[Max Length = 50mm]", "Length Constraint [Max Length = 50mm"):
            with self.assertRaises(AltiumParseError, msg=payload) as caught:
                parse_protel(block(payload))  # the first was accepted as a directive
            self.assertIn("is not a layout rule", str(caught.exception), payload)
        families = ("Length Constraint [Min Length = 0mm    Max Length = 50mm]", "Matched Net Lengths [Tolerance = 5mm]",
                    "Daisy Chain Stub Length [Limit = 25.4mm]")
        for payload in families:
            self.assertEqual([rule for _net, rule, _line in parse_protel(block(payload)).directives], [payload])
            self.assertTrue(parse_layout_rule(payload).known, payload)
        rule = parse_layout_rule(families[0])
        self.assertEqual((rule.family, rule.settings), ("Length Constraint", (("Min Length", "0mm"), ("Max Length", "50mm"))))
        # The right shape under a name not yet seen in a real export: read, since the shape leaves no room for
        # connectivity, and reported as unverified.
        unseen = "Width Constraint [Min Width = 0.2mm]"
        self.assertEqual(len(parse_protel(block(unseen)).directives), 1)
        self.assertEqual(unverified_families(list(families) + [unseen]), ["Width Constraint"])
        record = _layout_directives([("WIND_ACT", unseen, 1), ("WIND_ACT", families[0], 5)], None)
        self.assertEqual(record["unverified_families"], ["Width Constraint"])
        self.assertNotIn("unverified_families", _layout_directives([("WIND_ACT", families[0], 5)], None))
        # The EDIF reader holds the Rule property to the same grammar.
        lines = edif_text(pilot_design()).splitlines()
        net = next(k for k, l in enumerate(lines) if l.strip().startswith("(Net I2C_SCL"))
        joined_end = next(k for k in range(net, len(lines)) if lines[k].strip() == ")")
        for prop, message in (('(Property Rule (String "U1-1 U2-1" ))', "does not hold a layout rule"),
                              ('(Property ClassName (String "" ))', "net property 'ClassName' is empty")):
            with self.assertRaises(EdifError) as caught:
                parse_altium_edif("\n".join(lines[:joined_end + 1] + [prop] + lines[joined_end + 1:]))
            self.assertIn(message, str(caught.exception))

    # ------------------------------------------------------------------ the report

    def test_the_report_puts_high_findings_first_keeps_leads_apart_and_says_what_stands_behind_a_finding(self):
        cli = CommandLine("test_list_rules_and_check_coverage")
        cli.ws = self.ws
        d = self.p._design()
        move_node(d, "U1.1", "GND")                      # a High pin finding, on a draft record
        component(d, "R1")["value"] = "22k"              # a value mismatch
        add_part(d, "D9", passive2(), value="LED", footprint="LED_0603")  # placed and never wired: a review lead
        design_path = self.ws.write_json("r14_design.json", d)
        edf = self.ws.root / "r14.EDF"
        edf.write_bytes(edif_text(d).encode("cp1252"))
        records = self.ws.root / "r14_records"
        records.mkdir()
        (records / "ldo.json").write_text(json.dumps(self.p._ldo(sign=False)), encoding="utf-8")
        rows = pilot_bom_rows() + [["D9", "1", "LED", "LED_0603", "Lite", "LED-1", ""]]
        code, out, err = cli._run(["run", "--design", str(design_path), "--connectivity", str(edf),
                                   "--bom", f"BASE={self.ws.write_csv('r14_bom.csv', BOM_HEADER, rows)}",
                                   "--config", str(self.ws.write_json("r14_cfg.json", rated_config())),
                                   "--pin-records", str(records), "--allow-untraced", "--out", str(self.ws.root / "runs_r14")])
        self.assertEqual(code, 1, out + err)
        run_dir = cli._report_dir(out)
        markdown = (run_dir / "report.md").read_text(encoding="utf-8")
        report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        # High first, whatever it is about; every finding once.
        self.assertLess(markdown.index("### High severity ("), markdown.index("## Review leads ("))
        for finding in report["findings"]:
            self.assertEqual(markdown.count(f"| {finding['finding_id']} |"), 1, finding["finding_id"])
        # Severity and what stands behind the evidence are separate columns.
        pin = next(f for f in report["findings"] if f["rule_id"] == "R-PIN-001")
        self.assertEqual((pin["severity"], pin["evidence_status"]), ("high", "DRAFT pin record"))
        self.assertIn(f"| {pin['finding_id']} | high | DRAFT pin record | R-PIN-001 | Electrical and connectivity |", markdown)
        # A lead is listed apart, and is not a finding.
        self.assertIn("- R-CONN-004 refdes:D9: review lead: D9 (LED) is not connected to anything", markdown)
        self.assertNotIn("refdes:D9", [f["subject"] for f in report["findings"]])
        # Rule maturity, evidence status and coverage, said apart.
        self.assertIn("**Exploratory pin checks.** Rule maturity: R-PIN-001, R-LIM-001, R-CONN-004 are draft rules", markdown)
        self.assertIn("pin records were matched to 1 of 17 parts (0 on an approved record, 1 on a DRAFT record, 0 on a "
                      "provisional match). Raised by this run: 1 potential violation(s), 1 of which rest on records that are "
                      "not approved evidence, and 1 review lead(s)", markdown)
        # What "subjects judged" counts, beside the layer table.
        self.assertIn("| Layer 1 | R-BOM-003 | nominal value compared |", markdown)
        layer2 = report["layers"][1]
        self.assertEqual(layer2["coverage"]["R-PIN-001"]["with a DRAFT pin record"], 1)
        self.assertEqual(layer2["review_leads"], 1)
        self.assertIn("nominal value compared", report["layers"][0]["coverage"]["R-BOM-003"])

    def test_a_near_duplicate_name_of_low_severity_is_listed_with_the_leads(self):
        def finding(rule, severity):
            return Finding("F-001", rule, "netpair:A1 <> A11", severity, "names differ by one inserted digit", "f", [], "r", "r")

        self.assertTrue(is_review_lead(finding("R-NAME-001", Severity.LOW)))
        self.assertFalse(is_review_lead(finding("R-NAME-001", Severity.HIGH)))  # the same name twice is not a lead
        self.assertFalse(is_review_lead(finding("R-BOM-006", Severity.LOW)))
        # The evidence status of a finding survives the register being saved and loaded.
        register = Register("PILOT-1")
        d = self.p._design()
        move_node(d, "U1.1", "GND")
        register.apply_runs([run_one("R-PIN-001", self.p._inputs(design=d, records=[("ldo.json", self.p._ldo(sign=False))]))],
                            "run-1", self.AT)
        path = self.ws.root / "register.json"
        register.save(path)
        self.assertEqual([f.evidence_status for f in Register.load(path, "PILOT-1").findings.values()], ["DRAFT pin record"])


class Round15(Base):
    """Astra's round 15 reproductions (A-96 to A-101), its rulings, and the report wording it required."""

    AT = "2026-12-08T00:00:00Z"

    def setUp(self):
        super().setUp()
        self.p = PinChecks("test_a_record_applies_only_on_a_full_match")
        self.p.ws = self.ws
        self.r14 = Round14("test_a91_a_resistance_is_read_under_the_rules_the_value_comparison_uses")
        self.r14.ws, self.r14.p = self.ws, self.p
        self.r13 = Round13("test_point_3_the_rule_says_what_it_compared")

    def _conn(self, connection, tag, wired=False, sign=True, bom_rows=None, boms=None):
        inputs = self.p._inputs(design=self.r14._mcu_design(wired), records=self.r14._mcu_record(connection, sign=sign),
                                bom_rows=bom_rows, tag=tag)
        return replace(inputs, boms=boms(inputs.boms[0])) if boms else inputs

    # ------------------------------------------------------------------ A-96

    def test_a96_a_pin_alone_on_a_net_is_not_connected(self):
        subject = "refdes:U2:pin:7"
        for sign in (True, False):
            register = Register("PILOT-1")
            register.apply_runs([run_one("R-CONN-004", self._conn("must_connect", f"a{sign}"))], "run-1", self.AT)
            alone = run_one("R-CONN-004", self._conn("must_connect", f"b{sign}", wired="alone", sign=sign))
            self.assertFalse(alone.subject_passed(subject), sign)  # was True: listed on a net, connected to nothing
            self.assertEqual(register.apply_runs([alone], "run-2", self.AT).closed, [], sign)  # was closed
            self.assertEqual(failed_subjects(alone), {subject}, sign)
            self.assertIn("U2.7 (GPIO7) is alone on net GPIO7, which holds no other pin, and the datasheet requires it to be "
                          "connected", alone.failures[0].message)
            # Positive control: the pin on a net with another pin. Read from the exports, so it closes on a draft too.
            wired = run_one("R-CONN-004", self._conn("must_connect", f"c{sign}", wired=True, sign=sign))
            self.assertEqual(wired.verified_aspects(subject), {"connected to another part"})
            self.assertEqual(len(register.apply_runs([wired], "run-3", self.AT).closed), 1, sign)
        # A pin the record lets be unused, alone on a net, is in order; it verifies that and nothing about a connection.
        unused = run_one("R-CONN-004", self._conn("may_be_unused", "d", wired="alone"))
        self.assertEqual(unused.verified_aspects(subject), {"open pin allowed by the record"})

    # ------------------------------------------------------------------ A-97

    def _vin(self, limits, tag, vin=(9, 36)):
        cfg = rated_config()
        cfg["rail_voltages"] = dict(RAILS, rails=[dict(r, min_v=vin[0], max_v=vin[1]) if r["net"] == "VIN" else r
                                                  for r in RAILS["rails"]])
        return self.p._inputs(records=[("ldo.json", self.p._ldo(vin_limits=limits))], config=cfg, tag=tag)

    def test_a97_a_finding_about_one_limit_is_closed_only_against_that_limit(self):
        subject, limit = "refdes:U1:pin:1", self.p._limit
        for end, failing, removed, changed, fixed in (
                ("upper limit 30 V", [limit("absolute_maximum", -0.3, 30)], [limit("absolute_maximum", -0.3, None)],
                 [limit("absolute_maximum", -0.3, 40)], dict(vin=(9, 28))),
                ("lower limit 10 V", [limit("absolute_maximum", 10, 40)], [limit("absolute_maximum", None, 40)],
                 [limit("absolute_maximum", 5, 40)], dict(vin=(12, 36)))):
            register = Register("PILOT-1")
            register.apply_runs([run_one("R-LIM-001", self._vin(failing, "a" + end[:5]))], "run-1", self.AT)
            finding = register.by_key()[("R-LIM-001", subject)]
            obligation = f"absolute maximum, {end} against pin 2"
            self.assertEqual(finding.obligations, [obligation])
            # The end that was violated is taken out of the record. The other end is still compared, and passes.
            run = run_one("R-LIM-001", self._vin(removed, "b" + end[:5]))
            self.assertTrue(run.subject_passed(subject))
            self.assertNotIn(obligation, run.verified_aspects(subject))  # was verified as a generic "absolute maximum"
            self.assertEqual(register.apply_runs([run], "run-2", self.AT).closed, [], end)  # was closed
            self.assertIn(f"did not compare {obligation}", finding.not_reverified)
            # The value is changed in a signed record: another requirement, not this one met.
            self.assertEqual(register.apply_runs([run_one("R-LIM-001", self._vin(changed, "c" + end[:5]))], "run-3", self.AT).closed, [])
            # Positive control: the same limit, and the rail brought inside it.
            closed = register.apply_runs([run_one("R-LIM-001", self._vin(failing, "d" + end[:5], **fixed))], "run-4", self.AT).closed
            self.assertEqual(closed, [finding.finding_id], end)
        # A changed requirement is closed by a person saying so, with a rationale: it is not verified by a run.
        register = Register("PILOT-1")
        register.apply_runs([run_one("R-LIM-001", self._vin([limit("absolute_maximum", -0.3, 30)], "e"))], "run-1", self.AT)
        finding = register.by_key()[("R-LIM-001", subject)]
        register.close_by_determination(finding.finding_id, "A. Engineer", "record revision 2: the limit is 40 V, datasheet rev D", self.AT)
        self.assertIs(finding.lifecycle, Lifecycle.VERIFIED_CLOSED)
        self.assertEqual(finding.history[-1]["event"], "closed_by_determination")

    # ------------------------------------------------------------------ A-98, A-99

    def test_a98_two_manufacturer_parameters_that_differ_leave_the_identity_unresolved(self):
        ldo = [("ldo.json", self.p._ldo())]
        blank = [r for r in pilot_bom_rows() if r[0] != "U1"] + [["U1", "1", "LDO3V3", "SOT-23-5", "", "", ""]]

        def match(tag, *pairs):
            d = self.p._design()
            for name, value in pairs:
                component(d, "U1")["parameters"][name] = value
            return self.p._match(design=d, records=ldo, bom_rows=blank, tag=tag)["U1"]

        for tag, order in (("a", (("Manufacturer", "TI"), ("Mfr", "OTHER"))), ("b", (("Mfr", "OTHER"), ("Manufacturer", "TI")))):
            conflict = match(tag, *order, ("MPN", "TLV1117"))
            self.assertIsNone(conflict.record, order)  # the first order was an approved match
            self.assertIn("the library parameters state more than one manufacturer for one part number: 'Manufacturer' = 'TI' "
                          "and 'Mfr' = 'OTHER'", conflict.reason)
        # Controls: two names that agree, in either order; and another slot's manufacturer is not a conflict.
        self.assertTrue(match("c", ("Manufacturer", "TI"), ("Mfr", "ti"), ("MPN", "TLV1117")).approved)
        self.assertTrue(match("d", ("Mfr", "ti"), ("Manufacturer", "TI"), ("MPN", "TLV1117")).approved)
        self.assertTrue(match("e", ("Manufacturer 1", "TI"), ("Manufacturer", "TI"), ("Manufacturer Part Number", "TLV1117")).approved)
        second = match("f", ("Manufacturer", "TI"), ("MPN", "TLV1117"), ("Manufacturer 2", "Other"), ("MPN 2", "OTHER-LDO"))
        self.assertIn("library parameter 'MPN 2' gives Other OTHER-LDO, which the record does not apply to", second.reason)

    def test_a99_an_evidence_location_is_usable_or_the_record_is_not_approved(self):
        def located(**fields):
            def change(doc):
                for pin in doc["pins"]:
                    for key, value in fields.items():
                        if value is ...:
                            pin["evidence"].pop(key, None)
                        else:
                            pin["evidence"][key] = value
            return change

        for page in ("   ", "", ...):  # blank or absent, with a blank section: no location. Was signed
            record = parse_record(self.p._ldo(change=located(page=page, section="")), "blank.json")
            self.assertEqual((record.signed, record.status), (False, "DRAFT, 4 pin(s) give no page or section (1, 2, 3, 4)"), page)
        for fields, message in ((dict(page=[]), "page must be a page number or text"), (dict(page=False), "page must be a page number"),
                                (dict(page=0), "page must be a page number"), (dict(section=5), "section must be text")):
            with self.assertRaises(PinRecordError, msg=fields) as caught:  # the first two were signed
                parse_record(self.p._ldo(change=located(**fields)), "bad.json")
            self.assertIn(message, str(caught.exception))
        # Positive controls: a page number alone, and a section alone.
        self.assertTrue(parse_record(self.p._ldo(change=located(page=4, section=...)), "page.json").signed)
        self.assertTrue(parse_record(self.p._ldo(change=located(page=..., section="6.1")), "section.json").signed)

    # ------------------------------------------------------------------ A-100

    def test_a100_a_build_failure_needs_a_variant_established_to_fit_the_part(self):
        subject = "refdes:U2:pin:7"

        def row(fitted):
            return [r for r in pilot_bom_rows() if r[0] != "U2"] + [["U2", "1", "MCU", "QFN-32", "Microchip", "MCU-32", fitted]]

        fitted = run_one("R-CONN-004", self._conn("must_connect", "a", bom_rows=row("")))
        self.assertEqual(failed_subjects(fitted), {subject})
        self.assertIn("the part is fitted in BASE", fitted.failures[0].message)
        absent = run_one("R-CONN-004", self._conn("must_connect", "b", bom_rows=row("DNP")))
        self.assertEqual(failed_subjects(absent), set())
        self.assertIn("no variant fits the part (not fitted in BASE)", absent.skipped[subject])
        unknown = run_one("R-CONN-004", self._conn("must_connect", "c", bom_rows=row("maybe")))
        self.assertEqual(failed_subjects(unknown), set())  # was a High failure reading "the part is fitting unknown in BASE"
        message = next(r.message for r in unknown.indeterminates if r.subject == subject)
        self.assertIn("is on no net, and the datasheet requires it to be connected (bidirectional). Not raised as a finding: "
                      "whether any variant fits the part is not established (fitting unknown in BASE)", message)
        self.assertFalse(unknown.subject_passed(subject))
        # Mixed: fitted in one variant is enough for a finding, which names both.
        def two(base):
            other = replace(base, variant="ALT", lines=tuple(replace(l, dnp=None) if "U2" in l.refdes else l for l in base.lines))
            return (base, other)

        mixed = run_one("R-CONN-004", self._conn("must_connect", "d", bom_rows=row(""), boms=two))
        self.assertIn("the part is fitted in BASE; fitting unknown in ALT", mixed.failures[0].message)

    # ------------------------------------------------------------------ A-101

    def test_a101_a_supply_is_judged_against_its_stated_reference_and_requirement(self):
        subject = "refdes:U1:pin:1"

        def run(tag, change=None, en=None, moves=(("U1.1", "GND"),), limits=None):
            d = self.p._design()
            for node, net in moves:
                move_node(d, node, net)
            record = [("ldo.json", self.p._ldo(change=change, en=en, vin_limits=limits))]
            return run_one("R-PIN-001", self.p._inputs(design=d, records=record, tag=tag))

        self.assertEqual(failed_subjects(run("a")), {subject})  # positive control: needs 2.5 V against pin 2, and shares its net
        # The record makes the pin's connection depend on a state: grounding it may be the datasheet's own instruction.
        state = run("b", change=lambda doc: doc["pins"][0].update(connection="state_dependent", condition="its block is enabled"))
        self.assertEqual(failed_subjects(state), set())  # was a failure
        self.assertIn("whether that is a violation is not established: the record makes this pin's connection depend on: "
                      "its block is enabled", next(r.message for r in state.indeterminates if r.subject == subject))
        unused = run("c", change=lambda doc: doc["pins"][0].update(connection="may_be_unused"))
        self.assertIn("the record lets this pin be left unused", next(r.message for r in unused.indeterminates if r.subject == subject))
        # No operating minimum that applies always: the record states nothing that zero volts contradicts.
        limit = self.p._limit
        for tag, limits in (("d", [limit("absolute_maximum", -0.3, 40)]), ("e", [limit("recommended", 2.5, 38, when="the output is enabled")]),
                            ("f", [limit("recommended", 0, 38)])):
            no_need = run(tag, limits=limits)
            self.assertEqual(failed_subjects(no_need), set(), tag)
            self.assertIn("the record states no minimum operating voltage for it that applies always",
                          next(r.message for r in no_need.indeterminates if r.subject == subject))
        # A second ground-role pin on the supply's own net is not the supply's reference.
        other_ground = run("g", en=self.p._pin("4", "AGND2", "ground"), moves=(("U1.4", "VIN"),))
        self.assertEqual(failed_subjects(other_ground), set())  # was: fails against the other ground pin
        self.assertTrue(other_ground.subject_passed(subject))   # against pin 2, which is what its range is referred to
        self.assertEqual(other_ground.verified_aspects(subject), {"supply against pin 2"})
        # Two ranges referred to two pins: which one is the reference is not established.
        two = run("h", en=self.p._pin("4", "AGND2", "ground"),
                  limits=[limit("recommended", 2.5, 38), limit("recommended", 2.5, 38, reference="4")])
        self.assertIn("the record refers its operating voltage to more than one pin",
                      next(r.message for r in two.indeterminates if r.subject == subject))

    # ------------------------------------------------------------------ the report, and point 10

    def test_the_report_separates_this_run_from_the_register_and_counts_by_reason(self):
        cli = CommandLine("test_list_rules_and_check_coverage")
        cli.ws = self.ws
        records = self.ws.root / "r15_records"
        records.mkdir()
        (records / "ldo.json").write_text(json.dumps(self.p._ldo(sign=False)), encoding="utf-8")
        register = self.ws.root / "r15_register.json"

        def run(design, tag):
            design_path = self.ws.write_json(f"r15_{tag}.json", design)
            edf = self.ws.root / f"r15_{tag}.EDF"
            edf.write_bytes(edif_text(design).encode("cp1252"))
            code, out, err = cli._run(["run", "--design", str(design_path), "--connectivity", str(edf),
                                       "--bom", f"BASE={self.ws.write_csv(f'r15_{tag}.csv', BOM_HEADER, pilot_bom_rows())}",
                                       "--config", str(self.ws.write_json(f"r15_{tag}_cfg.json", rated_config())),
                                       "--pin-records", str(records), "--allow-untraced", "--register", str(register),
                                       "--out", str(self.ws.root / f"runs_r15_{tag}")])
            self.assertEqual(code, 1, out + err)
            return (cli._report_dir(out) / "report.md").read_text(encoding="utf-8")

        wrong = self.p._design()
        move_node(wrong, "U1.1", "GND")
        first = run(wrong, "a")
        self.assertIn("Raised by this run: 1 potential violation(s), 1 of which rest on records that are not approved evidence", first)
        self.assertIn("Open from earlier runs and not raised again by this one: 0.", first)
        self.assertIn("parts with no record were not checked against pin-record requirements", first)
        self.assertIn("That a pin shares its net with a pin of another part is read from the exports and holds without one", first)
        self.assertNotIn("Nothing here is a pass unless", first)
        # The left-unjudged subjects, counted by reason.
        self.assertIn("## Left unjudged, by reason (", first)
        self.assertRegex(first, r"\| R-LIM-001 \| \d+ \| not judged as passed: ldo.json is a DRAFT, not signed")
        # Why parts have no record, as counts.
        self.assertIn("| Layer 2 | R-PIN-001 | no pin record: the design file does not give the part's library name and "
                      "library reference | 15 |", first)

    def test_a_note_recorded_on_an_open_finding_is_shown_with_it(self):
        # What is known beyond the exports (a drawing that disagrees with them) is recorded as a decision that is
        # not a waiver. The finding stays open and blocking, and the report shows the note beside it.
        cli = CommandLine("test_list_rules_and_check_coverage")
        cli.ws = self.ws
        d = pilot_design()
        component(d, "R1")["value"] = "22k"
        register_path = self.ws.root / "note_register.json"
        register = Register("PILOT-1")
        register.apply_runs([run_one("R-BOM-003", build_inputs(self.ws, d, tag="note"))], "run-0", self.AT)
        finding = next(iter(register.findings.values()))
        register.decide(finding.finding_id, Disposition.UNDECIDED, "A. Engineer",
                        "the drawing shows 10k; the export says 22k; not yet reconciled", self.AT)
        self.assertTrue(finding.is_blocking)
        register.save(register_path)
        code, out, err = cli._run(["run", "--design", str(self.ws.write_json("note.json", d)),
                                   "--bom", f"BASE={self.ws.write_csv('note.csv', BOM_HEADER, pilot_bom_rows())}",
                                   "--config", str(self.ws.write_json("note_cfg.json", PILOT_CONFIG)), "--allow-untraced",
                                   "--register", str(register_path), "--out", str(self.ws.root / "runs_note")])
        self.assertEqual(code, 1, out + err)
        markdown = (cli._report_dir(out) / "report.md").read_text(encoding="utf-8")
        self.assertIn("| Finding | Note on record | Evidence | Lifecycle |", markdown)
        self.assertIn("| undecided, A. Engineer: the drawing shows 10k; the export says 22k; not yet reconciled |", markdown)
        self.assertIn(f"| {finding.finding_id} |", markdown)

    def test_mode_dependent_limits_are_one_line_per_part_and_reason(self):
        mcu = {"Library Name": "MCU.IntLib", "Library Reference": "MCU"}
        limit = self.p._limit("absolute_maximum", -0.3, 2.75, reference="10", when="the low-voltage mode is on")
        pins = [self.p._pin(str(n), f"VDD{n}", "supply_input", limits=[limit]) for n in range(1, 10)] + [self.p._pin("10", "VSS", "ground")]
        d = self.p._design()
        component(d, "U2")["parameters"] = dict(mcu)
        for net in d["nets"]:
            net["nodes"] = [n for n in net["nodes"] if n["refdes"] != "U2"]
        d["nets"] = [n for n in d["nets"] if n["nodes"]]
        next(n for n in d["nets"] if n["name"] == "+3V3")["nodes"] += [{"refdes": "U2", "pin": str(n)} for n in range(1, 10)]
        next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": "U2", "pin": "10"})
        record = [("mcu.json", self.p._record(pins, library=mcu, footprint="QFN-32", mpn=("Microchip", "MCU-32", "QFN-32")))]
        run = run_one("R-LIM-001", self.p._inputs(design=d, records=record))
        lines = [r for r in run.indeterminates if r.subject.startswith("refdes:U2")]
        self.assertEqual(len(lines), 1)  # was nine lines, one per supply pin
        self.assertIn("U2: 9 pin(s) on declared nets not judged (1 (VDD1), 2 (VDD2)", lines[0].message)
        self.assertFalse(any(run.subject_passed(f"refdes:U2:pin:{n}") for n in range(1, 10)))

    def test_point_10_a_gate_charge_envelope_is_bound_to_the_stage_it_was_reviewed_for(self):
        self.assertEqual(self.r13._buck()["Q-2"].verdict, buck.OK)  # positive control: the envelope covers the stage
        # A statement left on the part record is not a review of this stage.
        on_part = self.r13._buck(lambda s: s["intent"].pop("gate_charge_envelope"),
                                 lambda s: s["mosfet"]["qg_c"].update(guaranteed_envelope=dict(QG_ENVELOPE)))["Q-2"]
        self.assertEqual(on_part.verdict, buck.VERIFY)
        for change, message in (
                (lambda s: s["intent"]["gate_charge_envelope"].update(vds_v=48.0), "the reviewed envelope covers a drain voltage of 48 V, below the 60 V of this stage"),
                (lambda s: s["intent"]["gate_charge_envelope"].update(id_a=5.0), "the reviewed envelope covers a drain current of 5 A, below the"),
                (lambda s: s["intent"]["gate_charge_envelope"].pop("vgs_v"), "the reviewed envelope does not state the gate voltage it covers"),
                (lambda s: s["intent"]["gate_charge_envelope"].update(tj_max_c=85.0), "the reviewed envelope covers -55 to 85 C, not the stage's -40 to 125 C"),
                (lambda s: s["intent"]["gate_charge_envelope"].pop("tj_min_c"), "does not state the junction temperature range it covers"),
                (lambda s: s["intent"].pop("junction_temperature_c"), "the stage's junction temperature range is not declared")):
            check = self.r13._buck(change)["Q-2"]
            self.assertEqual(check.verdict, buck.VERIFY, message)
            self.assertIn(message, check.summary)
        # The stage changes after the review: its input goes above what the envelope covers, and the OK is lost.
        raised = self.r13._buck(lambda s: s["mosfet"]["qg_c"].update(at_vds_v=100.0),
                                lambda s: s["intent"]["vin_max_v"].update(value=85.0))["Q-2"]
        self.assertNotEqual(raised.verdict, buck.OK)
        self.assertIn("the reviewed envelope covers a drain voltage of 80 V, below the 85 V of this stage", raised.summary)

    # ------------------------------------------------------------------ own probes of the round 15 fixes

    def test_own_probe_a_placeholder_document_digest_is_not_evidence(self):
        def zeros(doc):
            for pin in doc["pins"]:
                pin["evidence"]["sha256"] = "0" * 64

        record = parse_record(self.p._ldo(change=zeros), "zeros.json")  # was approved: the form of a digest, of no document
        self.assertEqual((record.signed, record.status),
                         (False, "DRAFT, 4 pin(s) give a placeholder, not the SHA-256 of a document (1, 2, 3, 4)"))
        self.assertTrue(parse_record(self.p._ldo(), "ok.json").signed)

    def test_own_probe_no_pin_rule_raises_a_finding_for_a_part_no_build_is_known_to_have(self):
        subject = "refdes:U1:pin:1"

        def rows(fitted):
            return [r for r in pilot_bom_rows() if r[0] != "U1"] + [["U1", "1", "LDO3V3", "SOT-23-5", "TI", "TLV1117", fitted]]

        on_ground = self.p._design()
        move_node(on_ground, "U1.1", "GND")
        over = [("ldo.json", self.p._ldo(vin_limits=[self.p._limit("absolute_maximum", -0.3, 30)]))]
        for rule, inputs in (("R-PIN-001", dict(design=on_ground, records=[("ldo.json", self.p._ldo())])),
                             ("R-LIM-001", dict(records=over))):
            fitted = run_one(rule, self.p._inputs(bom_rows=rows(""), tag=rule + "a", **inputs))
            self.assertEqual(failed_subjects(fitted), {subject}, rule)  # positive control
            unknown = run_one(rule, self.p._inputs(bom_rows=rows("maybe"), tag=rule + "b", **inputs))
            self.assertEqual(failed_subjects(unknown), set(), rule)  # was a High finding on a part of unknown fitting
            self.assertIn("Not raised as a finding: whether any variant fits the part is not established (fitting unknown in BASE)",
                          next(r.message for r in unknown.indeterminates if r.subject == subject))
            self.assertFalse(unknown.subject_passed(subject), rule)
            absent = run_one(rule, self.p._inputs(bom_rows=rows("DNP"), tag=rule + "c", **inputs))
            self.assertEqual(failed_subjects(absent) | indeterminate_subjects(absent) & {subject}, set(), rule)
            self.assertIn("no variant fits the part (not fitted in BASE): its pins are not judged", absent.skipped["refdes:U1"])

    def test_own_probe_a_pin_tied_only_to_its_own_part_is_neither_verified_nor_failed(self):
        d = self.r14._mcu_design()
        next(n for n in d["nets"] if any((x["refdes"], x["pin"]) == ("U2", "8") for x in n["nodes"]))["nodes"][:] = [
            x for x in next(n for n in d["nets"] if any((y["refdes"], y["pin"]) == ("U2", "8") for y in n["nodes"]))["nodes"]
            if (x["refdes"], x["pin"]) != ("U2", "8")]
        d["nets"] = [n for n in d["nets"] if n["nodes"]]
        add_net(d, "LOOP", "U2.7", "U2.8")  # two pins of one part on a net with nothing else
        run = run_one("R-CONN-004", self.p._inputs(design=d, records=self.r14._mcu_record("must_connect")))
        self.assertEqual(failed_subjects(run), set())
        self.assertFalse(run.subject_passed("refdes:U2:pin:7"))  # was verified as connected
        self.assertIn("must be connected, and its net (LOOP) holds only other pins of U2",
                      next(r.message for r in run.indeterminates if r.subject == "refdes:U2:pin:7"))

    def test_closures_by_a_draft_rule_are_listed_apart_from_closures_by_a_frozen_rule(self):
        from hwreview.report import closure_lines
        register = Register("PILOT-1")
        wrong_value = pilot_design()
        component(wrong_value, "R1")["value"] = "22k"
        on_ground = self.p._design()
        move_node(on_ground, "U1.1", "GND")
        signed = [("ldo.json", self.p._ldo())]
        register.apply_runs([run_one("R-BOM-003", build_inputs(self.ws, wrong_value, tag="cl1")),
                             run_one("R-PIN-001", self.p._inputs(design=on_ground, records=signed, tag="cl2"))], "run-1", self.AT)
        frozen_id, = [f.finding_id for f in register.findings.values() if f.rule_id == "R-BOM-003"]
        draft_id = register.by_key()[("R-PIN-001", "refdes:U1:pin:1")].finding_id
        update = register.apply_runs([run_one("R-BOM-003", build_inputs(self.ws, pilot_design(), tag="cl3")),
                                      run_one("R-PIN-001", self.p._inputs(records=signed, tag="cl4"))], "run-2", self.AT)
        self.assertEqual(sorted(update.closed), sorted([frozen_id, draft_id]))
        lines = closure_lines(update.closed, register.findings)
        self.assertIn(f"- By a frozen 1A rule (1): {frozen_id} (R-BOM-003).", lines)
        self.assertTrue(any(line.startswith(f"- By a draft 1B rule (1), exploratory: {draft_id} (R-PIN-001). The draft rules are "
                                            "not accepted by external review") for line in lines), lines)
        # Nothing closed by a draft rule: the line says so, and is not left out.
        self.assertIn("- By a draft 1B rule (0), exploratory: none.", " ".join(closure_lines([frozen_id], register.findings)))

    def test_own_probe_a_pin_is_connected_in_a_build_only_to_parts_that_build_has(self):
        subject = "refdes:U2:pin:7"

        def inputs(tag, fitted="", second=None, boms=None):
            """U2.7 on a net with R77 (and optionally R78) and nothing else."""
            d = self.r14._mcu_design("alone")
            rows = pilot_bom_rows()
            for ref, state in (("R77", fitted), ("R78", second)):
                if state is None:
                    continue
                add_part(d, ref, passive2(), value="10k", footprint="R_0402")
                next(n for n in d["nets"] if n["name"] == "GPIO7")["nodes"].append({"refdes": ref, "pin": "1"})
                next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": ref, "pin": "2"})
                rows = rows + [[ref, "1", "10k", "R_0402", "Yageo", "RC0402-10K", state]]
            made = self.p._inputs(design=d, records=self.r14._mcu_record("must_connect"), bom_rows=rows, tag=tag)
            return replace(made, boms=boms(made.boms[0])) if boms else made

        register = Register("PILOT-1")
        register.apply_runs([run_one("R-CONN-004", self._conn("must_connect", "open"))], "run-1", self.AT)
        # The "fix" wires the pin to a resistor that no build fits. In the build it is connected to nothing.
        absent = run_one("R-CONN-004", inputs("a", fitted="DNP"))
        self.assertFalse(absent.subject_passed(subject))  # was verified as connected to another part
        self.assertEqual(register.apply_runs([absent], "run-2", self.AT).closed, [])  # was closed
        self.assertEqual(failed_subjects(absent), {subject})
        self.assertIn("U2.7 (GPIO7) is on net GPIO7 with R77 and nothing else, and in BASE U2 is fitted and R77 is not: there "
                      "the pin is connected to nothing, and the datasheet requires it to be connected", absent.failures[0].message)
        # Fitting of the only other part unknown: neither a failure nor a connection.
        unknown = run_one("R-CONN-004", inputs("b", fitted="maybe"))
        self.assertEqual(failed_subjects(unknown), set())
        self.assertFalse(unknown.subject_passed(subject))
        self.assertIn("holds only R77, whose fitting is not established in BASE",
                      next(r.message for r in unknown.indeterminates if r.subject == subject))
        self.assertEqual(register.apply_runs([unknown], "run-3", self.AT).closed, [])
        # One of two parts on the net is fitted: connected.
        one_of_two = run_one("R-CONN-004", inputs("c", fitted="DNP", second=""))
        self.assertEqual(one_of_two.verified_aspects(subject), {"connected to another part"})
        # Per build: fitted beside the part in BASE, left out in ALT, where the part is still fitted.
        def two(base):
            alt = replace(base, variant="ALT", lines=tuple(replace(l, dnp=True) if "R77" in l.refdes else l for l in base.lines))
            return (base, alt)

        mixed = run_one("R-CONN-004", inputs("d", boms=two))
        self.assertEqual(failed_subjects(mixed), {subject})
        self.assertIn("in ALT U2 is fitted and R77 is not", mixed.failures[0].message)
        # Positive control: the only other part is fitted wherever the part is. This closes the finding.
        fitted = run_one("R-CONN-004", inputs("e"))
        self.assertEqual(fitted.verified_aspects(subject), {"connected to another part"})
        self.assertEqual(len(register.apply_runs([fitted], "run-4", self.AT).closed), 1)
        # A pin that may be left unused, on a net whose only other part is not fitted, is in order and verifies nothing.
        d = self.r14._mcu_design("alone")
        add_part(d, "R77", passive2(), value="10k", footprint="R_0402")
        next(n for n in d["nets"] if n["name"] == "GPIO7")["nodes"].append({"refdes": "R77", "pin": "1"})
        next(n for n in d["nets"] if n["name"] == "GND")["nodes"].append({"refdes": "R77", "pin": "2"})
        rows = pilot_bom_rows() + [["R77", "1", "10k", "R_0402", "Yageo", "RC0402-10K", "DNP"]]
        unused = run_one("R-CONN-004", self.p._inputs(design=d, records=self.r14._mcu_record("may_be_unused"), bom_rows=rows, tag="f"))
        self.assertEqual((failed_subjects(unused), unused.verified_aspects(subject)), (set(), set()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
