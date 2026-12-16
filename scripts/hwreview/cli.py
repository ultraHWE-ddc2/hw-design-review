"""Command line for the 1A review.

Run it through the launcher, which works with ``python -I``:

    python -I scripts/hwreview_cli.py parse-altium --netlist board.NET --name PCB1234 --revision B \
        --pins pins.csv [--pins-complete-asserted-by "A. Engineer"] [--no-erc-means-nc] --out design.json

    python -I scripts/hwreview_cli.py run --design design.json --netlist board.NET --pins pins.csv \
        --bom BASE=bom.csv --connectivity connectivity.csv \
        --export-record export.json --baseline baseline.json \
        --config review_config.json --register findings.json --out review_runs

    python -I scripts/hwreview_cli.py decide --register findings.json --design-name NAME \
        F-003 --disposition accept --by "A. Engineer" --rationale "..." --reference "email 2026-11-20"
    python -I scripts/hwreview_cli.py determine --register findings.json --design-name NAME \
        F-007 --by "A. Engineer" --rationale "..." --reference "ECO-0412"
    python -I scripts/hwreview_cli.py validate-design design.json
    python -I scripts/hwreview_cli.py list-rules
    python -I scripts/hwreview_cli.py check-coverage [matrix.csv]

``run`` writes every result into a new directory under ``--out``, named after
the run time and content id, and prints its path. A run that fails writes
nothing, so an earlier report can never pass for a new one (Astra A-40).

Exit status of ``run``: 0 passed (with or without accepted findings),
1 failed, 2 incomplete, 3 the inputs could not be used (schema, derivation,
baseline, configuration, coverage or register errors).

Untraced runs (``--allow-untraced``) never update the authoritative findings
register: they write ``register.exploratory.json`` in the run directory
instead (Astra A-33).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from .jsonio import loads as strict_loads
from .bom import BomError, load_bom
from .capability import Capability
from .calc.buck import StageError
from .calc.buck import run as run_buck
from .config import ConfigError, load_config, natural_key, validate_against_design
from .coverage import DEFAULT_MATRIX, CoverageError, load_coverage, validate_coverage
from .design import DesignSchemaError, design_from_dict
from .edif import EDIF_SUFFIXES
from .engine import resolve_fitting, Label, decide_label, run_rules
from .findings import Disposition, Register, RegisterError
from .independent import ConnectivityReportError, load_connectivity
from .manifest import (
    BaselineError,
    BaselineRecord,
    BaselineStatus,
    ExportRecord,
    InputFile,
    build_manifest,
    check_baseline,
)
from .parsers.altium import AltiumParseError, derive, verify_derivation
from .pinrecords import PinRecordError, files_of, load_pin_records
from .report import ReviewResult, to_json, to_markdown
from .rules import RULES, RULESET_RUN_ID
from .rules.base import ReviewInputs

EXIT = {Label.PASSED: 0, Label.PASSED_WITH_ACCEPTED: 0, Label.FAILED: 1, Label.INCOMPLETE: 2}
EXIT_BAD_INPUT = 3


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_bom_arg(text: str) -> tuple[str, str]:
    variant, sep, path = text.partition("=")
    if not sep or not variant.strip() or not path.strip():
        raise argparse.ArgumentTypeError(f"--bom expects VARIANT=path (CSV or XLSX), got {text!r}")
    return variant.strip(), path.strip()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hwreview", description="Deterministic 1A schematic/BOM review checks.")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the rule list (frozen 1A rules and the draft 1B rules)")
    run.add_argument("--design", required=True, help="typed design file (hwreview.design/1)")
    run.add_argument("--netlist", help="raw ECAD netlist the design file was derived from")
    run.add_argument("--pins", help="pin-attribute CSV the design file was derived from, if any")
    run.add_argument("--edif", help="EDIF export the design file took its part parameters from, when it is not the "
                                    "file given as --connectivity")
    run.add_argument("--bom", action="append", type=_parse_bom_arg, default=[], metavar="VARIANT=PATH",
                     help="one BOM (CSV or XLSX) per assembly variant; repeat for each variant")
    run.add_argument("--connectivity", help="independent ECAD connectivity report: an Altium 'EDIF for PCB' netlist (.EDF), "
                          "or a CSV with columns refdes, pin, net")
    run.add_argument("--export-record", help="export record JSON")
    run.add_argument("--baseline", help="baseline (released snapshot) record JSON")
    run.add_argument("--allow-untraced", action="store_true",
                     help="exploratory run without verified tracing; the label is at best INCOMPLETE and the "
                          "authoritative register is not updated")
    run.add_argument("--config", help="review configuration JSON")
    run.add_argument("--pin-records", help="directory of reviewed pin records (hwreview.pinrecord/1, one JSON file per "
                                           "library part); the pin-function, pin-limit and pins-on-no-net rules use them")
    run.add_argument("--coverage", help=f"coverage matrix CSV (default: {DEFAULT_MATRIX.name} shipped with the skill)")
    run.add_argument("--register", help="findings register JSON (created if missing)")
    run.add_argument("--model", help="model that drove this run, if any; recorded in the manifest")
    run.add_argument("--out", required=True, help="parent directory; each run writes a new subdirectory")

    pa = sub.add_parser("parse-altium", help="convert an Altium Protel netlist into a typed design file")
    pa.add_argument("--netlist", required=True, help="Protel-format netlist (.NET) from Design > Netlist For Project > Protel")
    pa.add_argument("--name", required=True, help="design name, for example the board part number")
    pa.add_argument("--revision", required=True, help="schematic revision the netlist was exported from")
    pa.add_argument("--pins", help="pin-attribute CSV: designator, pin, name, electrical type, hidden, No ERC, sheet")
    pa.add_argument("--edif", help="'EDIF for PCB' export of the same project state: each part's library parameters are "
                                   "read from it and cross-checked against the netlist")
    pa.add_argument("--pins-complete-asserted-by", metavar="NAME",
                    help="name of the engineer asserting the pin file lists every pin of every part")
    pa.add_argument("--no-bom-means-not-fitted", action="store_true",
                    help="declare the project convention that component kind 'Standard (No BOM)' marks a part that "
                         "is not fitted in any build (needs a Protel2 netlist)")
    pa.add_argument("--no-erc-means-nc", action="store_true",
                    help="declare the project convention that No ERC on an unconnected pin marks an intentional no-connect")
    pa.add_argument("--out", required=True, help="typed design file to write")

    for name, help_text in (("decide", "record a disposition on a finding"),
                            ("determine", "close a finding by recorded determination")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--register", required=True)
        p.add_argument("--design-name", required=True)
        p.add_argument("finding_id")
        if name == "decide":
            p.add_argument("--disposition", required=True, choices=[d.value for d in Disposition if d is not Disposition.UNDECIDED])
        p.add_argument("--by", required=True, help="name of the person making the decision")
        p.add_argument("--rationale", default="")
        p.add_argument("--reference", default="", help="where the approval is recorded (email, ticket, minutes)")

    cb = sub.add_parser("calc-buck", help="design-calculation review of one buck stage (trial; not part of the rule list)")
    cb.add_argument("--stage", required=True, help="stage description JSON (hwreview.stage.buck/1)")
    cb.add_argument("--parts", required=True, help="parts library directory holding the part records the stage names")
    cb.add_argument("--out", required=True, help="Markdown report to write; a JSON file is written next to it")

    v = sub.add_parser("validate-design", help="validate a typed design file")
    v.add_argument("design")
    sub.add_parser("list-rules", help="list the frozen 1A rules")
    c = sub.add_parser("check-coverage", help="check the coverage matrix against the rule list")
    c.add_argument("coverage", nargs="?", default=str(DEFAULT_MATRIX))
    return parser


def _load_design_file(path: str) -> tuple[dict, object]:
    try:
        raw = strict_loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as exc:  # not JSON, or a number that is not finite
        raise DesignSchemaError([f"not valid JSON: {exc}"]) from exc
    return raw, design_from_dict(raw)


def cmd_run(args: argparse.Namespace, out=None) -> int:
    out = out or sys.stdout
    notes: list[str] = []
    try:
        raw_design, design = _load_design_file(args.design)
        config = load_config(args.config)
        boms = tuple(load_bom(path, variant, config.bom_columns, config.dnp_in_value) for variant, path in args.bom)
        variants = [b.variant for b in boms]
        if len(set(variants)) != len(variants):
            raise BomError(f"variant names must be unique, got {variants}")
        connectivity = load_connectivity(args.connectivity, config.report_ignore_net_regex) if args.connectivity else None
        pin_records = load_pin_records(args.pin_records) if args.pin_records else None
        coverage_path = args.coverage or str(DEFAULT_MATRIX)
        coverage = load_coverage(coverage_path)
        problems = validate_coverage(coverage, [r.rule_id for r in RULES])
        if problems:
            raise CoverageError("coverage matrix is inconsistent:\n  - " + "\n  - ".join(problems))

        inputs = [InputFile.from_path("design", args.design)]
        inputs += [InputFile.from_path(f"bom:{variant}", path) for variant, path in args.bom]
        for role, path in (("connectivity_report", args.connectivity), ("netlist", args.netlist),
                           ("pin_attributes", args.pins), ("config", args.config), ("coverage", coverage_path)):
            if path:
                inputs.append(InputFile.from_path(role, path))
        if args.pin_records:
            inputs += [InputFile.from_path(f"pin_record:{path.name}", path) for path in files_of(args.pin_records)]
        export = ExportRecord.load(args.export_record) if args.export_record else None
        baseline_rec = BaselineRecord.load(args.baseline) if args.baseline else None
        if export is not None:
            inputs.append(InputFile.from_path("export_record", args.export_record))
        if baseline_rec is not None:
            inputs.append(InputFile.from_path("baseline_record", args.baseline))

        # The design file must be exactly what the parser makes from the raw exports (A-31).
        if design.derivation is not None:
            edif_path = args.edif or (args.connectivity if args.connectivity
                                      and Path(args.connectivity).suffix.casefold() in EDIF_SUFFIXES else None)
            derivation_problems = verify_derivation(raw_design, args.netlist, args.pins, edif_path)
        else:
            derivation_problems = ["design file has no derivation record; traced runs need a design produced by a "
                                   "parser (parse-altium) from the exported files"]
        if derivation_problems:
            if not args.allow_untraced:
                raise BaselineError(derivation_problems)
            notes += [f"derivation not verified: {p}" for p in derivation_problems]
        baseline = check_baseline(
            export, baseline_rec, inputs, design.info.revision, design.info.source_netlist_sha256, args.allow_untraced
        )
        if derivation_problems and baseline.traced:
            baseline = BaselineStatus(False, baseline.notes + ("derivation not verified",),
                                      baseline.snapshot_id, baseline.design_revision)
        declaration_problems = validate_against_design(config, design, [b.variant for b in boms])
        if declaration_problems:
            raise ConfigError("configuration declarations do not match the design:\n  - "
                              + "\n  - ".join(declaration_problems))
        register = Register.load(args.register, design.info.name) if args.register else Register(design.info.name)
    except (DesignSchemaError, ConfigError, BomError, ConnectivityReportError, CoverageError, BaselineError,
            RegisterError, PinRecordError, OSError) as exc:
        print(f"hwreview: cannot run (no report written): {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT

    run_at = _now()
    review_inputs = resolve_fitting(ReviewInputs(design, boms, connectivity, config, pin_records))
    runs = run_rules(review_inputs, RULES)
    directives = (design.derivation or {}).get("layout_directives")
    if directives:
        notes.append(f"layout directives (net classes and layout rules) on {len(directives['nets'])} net(s) were read from "
                     f"the exports and are not evaluated: {', '.join(directives['nets'][:8])}"
                     + (" ..." if len(directives["nets"]) > 8 else "")
                     + ("" if directives.get("exports_agree", True) else
                        ". BASELINE DISCREPANCY: the netlist and the EDIF export do not carry the same layout rules. "
                        "Explain it before the baseline is accepted; the exporters may write rules differently, or the "
                        "files may come from different saved states")
                     + ("" if not directives.get("unverified_families") else
                        ". UNVERIFIED METADATA on a net: " + ", ".join(directives["unverified_families"]) + ". These have "
                        "the shape of a layout rule under a name not seen in a real export. The shape does not establish "
                        "what they are. Find out before this export is counted as baseline evidence"))
    if pin_records is not None:
        matched = pin_records.match(design, review_inputs.boms, connectivity.pins if connectivity is not None else None,
                                    config.passive_value_prefixes)
        used = {m.record.source: m.record for m in matched.values() if m.record is not None}
        drafts = sorted(f"{name} ({record.status})" for name, record in used.items() if not record.signed)
        provisional = sorted({f"{m.record.source} ({m.provisional})" for m in matched.values()
                              if m.record is not None and m.record.signed and m.provisional})
        notes.append(f"pin records: {len(pin_records.records)} loaded from {pin_records.directory}; "
                     f"{sum(1 for m in matched.values() if m.record is not None)} of {len(matched)} part(s) matched "
                     f"{len(used)} of them"
                     + (f". Not approved evidence: {'; '.join(drafts)}" if drafts else "")
                     + (f". Matched provisionally: {'; '.join(provisional)}" if provisional else "")
                     + (". A result that rests on one of these can raise a finding; it is not a pass and cannot close a "
                        "finding" if drafts or provisional else ""))
    for bom in review_inputs.boms:
        if bom.fitting_basis:
            gone = sorted(bom.absent_not_fitted, key=natural_key)
            unknown = sorted(bom.absent_unknown, key=natural_key)
            notes.append(f"BOM {bom.variant} {bom.fitting_basis}. Inferred not fitted under the declaration, not "
                         f"independently verified ({len(gone)}): "
                         f"{', '.join(gone) or 'none'}. Fitting unknown ({len(unknown)}): {', '.join(unknown) or 'none'}")
    manifest = build_manifest(
        inputs, RULESET_RUN_ID, {r.rule_id: r.version for r in RULES}, config.sha256(), baseline, run_at, args.model
    )
    update = register.apply_runs(runs, f"{manifest.content_id}@{run_at}", run_at)
    label = decide_label(runs, register, baseline.traced)
    notes += [f"BOM {b.variant}: {len(b.issues)} row(s) could not be fully read" for b in boms if b.issues]
    if connectivity is not None and connectivity.issues:
        notes.append(f"connectivity report: {len(connectivity.issues)} row(s) could not be fully read")

    stem = f"{run_at.replace(':', '').replace('-', '').replace('+0000', 'Z')}_{manifest.content_id}"
    run_dir = Path(args.out) / stem
    suffix = 1
    while run_dir.exists():  # two runs in the same second never share a directory
        suffix += 1
        run_dir = Path(args.out) / f"{stem}-{suffix}"
    run_dir.mkdir(parents=True)
    if args.register and not baseline.traced:
        notes.append("untraced run: the authoritative register was not updated; this run's register is "
                     "register.exploratory.json in the run directory")
    result = ReviewResult(manifest, tuple(runs), label, update, register, tuple(coverage), tuple(notes),
                          design.capabilities, config.to_canonical_dict())
    (run_dir / "report.json").write_text(json.dumps(to_json(result), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (run_dir / "report.md").write_text(to_markdown(result), encoding="utf-8")
    (run_dir / "manifest.json").write_text(json.dumps(manifest.to_dict(), indent=2) + "\n", encoding="utf-8")
    if args.register:
        register.save(args.register if baseline.traced else run_dir / "register.exploratory.json")
    print(f"{label.label.value}  (content id {manifest.content_id})", file=out)
    print(f"report: {run_dir}", file=out)
    for reason in label.reasons:
        print(f"  - {reason}", file=out)
    return EXIT[label.label]


def cmd_parse_altium(args: argparse.Namespace, out=None) -> int:
    out = out or sys.stdout
    try:
        if args.pins_complete_asserted_by is not None and not args.pins:
            raise AltiumParseError(["--pins-complete-asserted-by needs --pins"])
        doc = derive(args.netlist, args.name, args.revision, args.pins, args.pins_complete_asserted_by,
                     args.no_erc_means_nc, args.no_bom_means_not_fitted, args.edif)
        design = design_from_dict(doc)  # the parser's output must satisfy the schema it targets
    except (AltiumParseError, DesignSchemaError, OSError) as exc:
        print(f"hwreview: cannot parse: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    Path(args.out).write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    present = sorted(c.value for c in design.capabilities.present)
    absent = sorted(c.value for c in Capability if c not in design.capabilities.present)
    print(f"wrote {args.out}: {len(design.components)} components, {len(design.nets)} nets", file=out)
    print(f"  capabilities present: {', '.join(present) or 'none'}", file=out)
    print(f"  capabilities absent:  {', '.join(absent) or 'none'} (rules needing them will report unsupported)", file=out)
    return 0


def cmd_decide(args: argparse.Namespace, out=None) -> int:
    out = out or sys.stdout
    try:
        register = Register.load(args.register, args.design_name)
        if args.command == "decide":
            f = register.decide(args.finding_id, Disposition(args.disposition), args.by, args.rationale, _now(),
                                args.reference)
            print(f"{f.finding_id}: {f.decision.disposition.value if f.decision else ''} recorded for {args.by}", file=out)
        else:
            f = register.close_by_determination(args.finding_id, args.by, args.rationale, _now(), args.reference)
            print(f"{f.finding_id}: closed by determination ({args.by})", file=out)
        register.save(args.register)
    except RegisterError as exc:
        print(f"hwreview: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "run":
        return cmd_run(args)
    if args.command in ("decide", "determine"):
        return cmd_decide(args)
    if args.command == "parse-altium":
        return cmd_parse_altium(args)
    if args.command == "calc-buck":
        try:
            run_buck(args.stage, args.parts, args.out)
        except StageError as exc:
            print(f"hwreview: cannot review the stage: {exc}", file=sys.stderr)
            return EXIT_BAD_INPUT
        except (KeyError, TypeError) as exc:
            print(f"hwreview: cannot review the stage: a value the review needs is missing or malformed ({exc!r})",
                  file=sys.stderr)
            return EXIT_BAD_INPUT
        return 0
    if args.command == "validate-design":
        try:
            _, design = _load_design_file(args.design)
        except (DesignSchemaError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_BAD_INPUT
        caps = ", ".join(sorted(c.value for c in design.capabilities.present)) or "none"
        print(f"valid: {design.info.name} rev {design.info.revision}; {len(design.components)} components, "
              f"{len(design.nets)} nets; capabilities: {caps}")
        return 0
    if args.command == "list-rules":
        print(f"ruleset {RULESET_RUN_ID}")
        for rule in RULES:
            caps = ", ".join(sorted(c.value for c in rule.required_capabilities)) or "-"
            print(f"{rule.rule_id}  v{rule.version}  {rule.title}  [needs: {caps}]")
        return 0
    if args.command == "check-coverage":
        try:
            problems = validate_coverage(load_coverage(args.coverage), [r.rule_id for r in RULES])
        except CoverageError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_BAD_INPUT
        for p in problems:
            print(f"- {p}")
        print("coverage matrix OK" if not problems else f"{len(problems)} problem(s)")
        return 0 if not problems else 1
    return EXIT_BAD_INPUT
