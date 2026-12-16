# Frozen 1A rule list

Superseding baseline `1A-2026-11-30-r10`. History: kickoff freeze
`1A-2026-11-16`; revised to `1A-2026-11-22` after review round 3 (A-26 to
A-40); to `1A-2026-11-22-r2` after round 4 (A-41 to A-44 and the deviation
rulings); to `1A-2026-11-22-r3` after round 5 (A-45 to A-47 and its rulings);
to `1A-2026-11-29` after an internal review by a second model (F-1 to F-7,
listed at the end of this file); to `1A-2026-11-29-r2` after round 6 (A-48 to
A-50); to `1A-2026-11-29-r3` after round 7 (A-51, A-52) and a sweep of the
drive analysis for the same class of defect (F-8 to F-10); to
`1A-2026-11-30-r4` after the first run on a real Altium export showed two
false passes in the value comparison (F-11, F-12, at the end of this file);
to `1A-2026-11-30-r5` when fitting became readable from BOMs that list fitted
parts only ("Fitting state" below); to `1A-2026-11-30-r6` after review round
9 (A-53 to A-57 and two rulings, at the end of this file); to
`1A-2026-11-30-r7` after review round 10 (A-64 to A-66 and rulings 6 and 7);
to `1A-2026-11-30-r8` after review round 11 (A-71 to A-73); to
`1A-2026-11-30-r9` after review round 12 (A-77, A-78, the rulings on points 1
to 4, and defects of the same patterns found by our own probes); to
`1A-2026-11-30-r10` after review round 13 (A-82, A-83, the rulings on points
1 to 4, and the reviewer's build-now item e on R-BOM-002). r10 is not yet
re-reviewed. Changing a rule's logic bumps its version; adding or
removing a rule, or any revision, gets a new ruleset id. Both are recorded in
every run manifest. The code is the source of truth:
`scripts/hwreview/rules/`. `python -I scripts/hwreview_cli.py list-rules`
prints the live list.

| Rule | Version | Check | Needs (capabilities) | Inputs and configuration | Default severity | Indeterminate / not applicable when |
| --- | --- | --- | --- | --- | --- | --- |
| R-VAL-001 | 1.2.0 | Parser connectivity matches an independent ECAD connectivity report: same pins, same pin grouping | none | design, connectivity report (CSV, or an Altium EDIF-for-PCB netlist read by a reader that shares no code with the netlist parser) | High | No report; a net (design or report) holding a pin that is missing from either source, or listed on two report nets, is not compared |
| R-CONN-001 | 1.0.0 | Single-pin and empty nets (a no-connect-marked pin is exempt) | none | design | High (empty net: Low) | none |
| R-CONN-002 | 1.9.0 | Logic inputs with no established source (drive analysis below) | pin_electrical_types | design; supply_nets, declared_sources, resistor and connector prefixes | High | Net has only conditional or unestablished possible sources |
| R-CONN-003 | 1.1.0 | Unconnected pins without an intentional no-connect marker | no_connect_markers, complete_pin_lists | design; ignore_unconnected_prefixes | Medium | none |
| R-NAME-001 | 1.2.0 | Possible split nets: same name after normalization in one scope (High); local shadows global (Medium); one standalone digit inserted mid-name (Low). Scope only with hierarchy. An allow-listed pair is exempted (listed in the report), never passed | none | design; net_name_allowlist | per class | none |
| R-PORT-001 | 1.1.0 | Ports whose net never leaves their own sheet | hierarchy | design | High | Not applicable with no ports; port indeterminate when a part has no sheet |
| R-BOM-001 | 1.2.0 | Reference designators agree (missing, extra, duplicate) per variant. Under fitting_from_boms a netlist part absent from a BOM passes, with a visible note, only when the full BOM lists it or the schematic marks it not fitted; a part on a variant BOM that the full BOM lacks fails | none | design, BOMs; non_bom_prefixes, fitting_from_boms | High | No BOM; unreadable or truncated BOM rows are indeterminate |
| R-BOM-002 | 1.1.0 | BOM quantity equals designator count. A row that the BOM's own DNP or Fitted column marks as not fitted may carry quantity 0 (how an ECAD tool writes a variant BOM); its designators stay listed. Quantity 0 never establishes that a row is not fitted | none | BOMs | Medium | No quantity column, or a non-integer or missing quantity |
| R-BOM-003 | 1.13.0 | Value agrees: nominal (unit-aware, separated units read anywhere, capital P/N/U prefixes and lower-case units accepted; a letter used as the decimal point is read as a number only on passive_value_prefixes parts, also when written apart (`10 R 5`, `10 k5`), otherwise it is a part name compared as text; a fraction is one token; an unsigned exponent is read on a numeric part class; two numbers written without a prefix or unit compare exactly; digits written with a leading zero are text) plus voltage, power, current, tolerance and dielectric when both sides state them. The value of a numeric part is a notation: the nominal value, then recognised attributes. One-sided attributes and text the engineer has declared as descriptive (`value_metadata_tokens`) are shown as a note on the passing subject. The rule's reason states how many subjects had their nominal value compared and how many were compared as part names only | component_values | design, BOMs; no_value_prefixes, passive_value_prefixes, value_units | High | Value missing on either side (both missing is skipped only for no_value_prefixes); one side states an attribute twice with different values; designator on several BOM lines; any text after the value that is not a recognised attribute and is not declared in `value_metadata_tokens` (no text is taken as harmless by its characters, and four digits are not taken as a package code); identical texts that neither side reads as a value; a capital letter written apart that is both a tolerance grade and a multiplier or unit (F, G, K, M), unless every pairing of the two readings of each side agrees; texts differing only in case |
| R-BOM-004 | 1.2.0 | Footprint agrees (case, spacing and one-sided library prefix ignored) | component_footprints | design, BOMs | High | Footprint missing on either side; designator on several BOM lines |
| R-BOM-005 | 1.2.0 | Schematic DNP agrees with the BOM of the variant it describes (the full BOM under fitting_from_boms). Only parts the BOM lists are compared | schematic_dnp | design, BOMs; schematic_dnp_variant, schematic_dnp_authority, fitting_from_boms | High | Several BOMs without schematic_dnp_variant; no DNP information. Not applicable when schematic_dnp_authority is "variants_only" with a named approver |
| R-BOM-006 | 1.0.0 | Every BOM line has an MPN (Medium) and a manufacturer (Low) | none | BOMs | Medium | A BOM with no MPN column is one Medium failure |
| R-VAR-001 | 1.4.0 | Per variant, nets left with one fitted pin once DNP parts are removed | none | design, BOMs; fitting_from_boms, non_bom_prefixes | High | No DNP information; fitting state unknown for a part on the net |
| R-VAR-002 | 1.10.0 | Per variant, inputs that lose their established source once DNP parts are removed, with unknown fitting bounded along the whole source path. A net with no source even with every part fitted is left to R-CONN-002 (skipped, not passed) | pin_electrical_types | design, BOMs; as R-CONN-002 | High | Driven only if parts with unknown fitting are fitted; or only conditional/unestablished sources remain |
| R-VAR-003 | 1.4.0 | Option groups fitted per their rule (exactly one / at most one) in every variant | none | BOMs; option_groups, fitting_from_boms, non_bom_prefixes | High | Option groups not declared; member missing or fitting unknown. Not applicable when declared as [] |

## Drive analysis (R-CONN-002, R-VAR-002)

**Principle: nothing is assumed.** A net counts as driven only when a source
is established and everything that source depends on is established too.
Anything that might be a source but is not established makes the net
indeterminate, never passed.

- **Rails.** A `supply_nets` entry, or a net exported as power or ground. An
  external rail is available as declared (optionally for some variants only).
  Any other rail is available while one of its source parts (declared, or any
  output/power_out part on it) is fitted and that part's input rails are all
  available, resolved to a fixed point; rails that feed each other in a loop
  never resolve. A power or ground net with no declared supply is unresolved
  (F-9): the export says what kind of net it is, not that it is powered.
- **A source's input rails** are stated by `supplied_from`, or inferred from
  its pins. The inference is complete only when every pin that could be a
  supply input is accounted for. It is unknown, and the rail unresolved, when
  a supply pin (power_in, power) is on a net that is not a rail or is
  unconnected (A-48); when a passive or untyped pin is on a net that is not a
  rail, since it may be a supply input the symbol does not type as one (A-51);
  or when no input is identified at all.
- **A driver's supply must be completely established** (A-56). An output pin
  counts on its type only when every supply pin of its part is on an available
  rail and the part has no passive or untyped pin that is unconnected or on a
  net that is not a declared rail: such a pin may be a supply input the symbol
  does not type as one, so finding ground does not show that all were found.
  Unconnected counts (A-65): if that pin is the supply input, the part is not
  powered. The same holds for a rail's source part. The same rule
  already applied to rail sources (A-51). A pin the engineer declares in
  `declared_sources` stands as declared.
- **A part is not powered from its own output** (A-72). A pin of a source part
  on a rail that part supplies is taken as its output only when it is the one
  candidate there, by the engineer's declaration that the part sources the
  rail. An explicit supply input (`power_in`) on that rail is a circular
  dependency and leaves the rail unresolved. So does a second untyped, passive
  or ambiguous pin there, or any such pin beside an explicit output: it may be
  a sense, feedback or supply input. `supplied_from` settles it.
- **A passive pin may drive, unless its part class is declared as never
  driving** (rounds 9 and 10). The library gives a passive pin no direction, so
  it cannot prove "no source": a net whose only candidates are such pins is
  indeterminate, as it is for a connector pin. Pin count says nothing about
  it. A definite "no source" failure needs every other part on the net to be
  in `non_driving_prefixes` (default: capacitors and test points), a declared
  class shown in every report.
- **Signal sources.** An output or power_out pin, while its part is fitted and
  powered: every supply pin of the part on an available rail (F-8). A driving
  part with no supply pin listed is not established (F-10).
- **Declared sources** (`declared_sources`, tagged, with a reason). A declared
  net is an unconditional source while its `depends_on` parts are fitted. A
  declared pin is a source while its `depends_on` parts are fitted and, where
  its part lists supply pins, those are on available rails.
- **Declarations are authoritative.** When a declared pin's dependency is not
  fitted, that pin's own type cannot re-establish it; another powered output
  on the net still can (A-49). When a declared net lapses, the tool cannot
  tell which pin the declaration was about, so only a separately declared pin
  source sustains the net (A-52).
- **Conditional drivers** (bidirectional, tri_state, open_collector,
  open_emitter) do not establish drive alone. The net needs a pull or a
  declaration. (Reset/default state of declared drivers: 1B, coverage C-111.)
- **Pulls.** A two-pin resistor whose other terminal is on a sourced net (not
  the same net) sources the net; followed to a fixed point.
- **Source paths.** Every sourced net records the parts its drive depends on,
  through pulls, drivers, their supply rails and those rails' sources.
- **Unknown fitting (R-VAR-002).** The net passes only if it is still driven
  with every part of unknown fitting removed as a source (its input pins still
  count). If it is driven only when they are fitted, it is indeterminate and
  names the parts (`depends_on`).
- **Not checked:** whether a regulator or driver is enabled (its enable pin
  state), and whether a declared rail's source really produces that rail.
- A net with inputs and nothing above is undriven (FAIL).

## Fitting state (R-VAR-*, R-BOM-005)

A part's fitting state is unknown when its DNP or Fitted cell is unreadable or
missing (a truncated row), when both columns exist and either is unreadable or
they disagree, or when it appears on several BOM lines that disagree. Unknown
fitting makes every dependent check indeterminate.

**A part a BOM does not list has unknown fitting** (A-54). For every BOM that
states fitting, by a column or under `fitting_from_boms`, every netlist part
expected on a BOM gets a state. One the BOM does not list, with nothing to
explain its absence, is unknown in that variant; it is never taken as fitted.
R-BOM-001 reporting the missing row does not make a variant result that
relied on the part correct. Parts whose prefix is in `non_bom_prefixes` are
not expected on a BOM and are left out.

**R-VAR-002 does not pass having judged nothing** (round 9 ruling). It leaves
to R-CONN-002 every net with no established source even with all parts
fitted. If that is every net with inputs, the rule is indeterminate and says
how many cases were left, instead of passing on the nets that have no inputs.
When it judged some and left others, its pass covers the judged cases only:
the rule's reason says "partial coverage" with both counts, and the report's
"Outcome by layer" table totals the subjects left unjudged.

**BOMs that list fitted parts only (`fitting_from_boms`).** Altium writes a
variant BOM by leaving the not-fitted parts out, with no DNP or Fitted column.
Absence then carries the fitting, but only if someone says so: the engineer
declares, by name, that the BOMs list fitted parts only and which BOM is the
design with no variation applied (the full BOM). The declaration is applied
before any rule runs, to every BOM that has no DNP or Fitted column of its
own; a BOM that states fitting itself is left exactly as loaded.

| A netlist part that the BOM... | ...is read as |
| --- | --- |
| lists | fitted |
| does not list, and the full BOM lists | not fitted in that variant |
| does not list, no BOM lists, and the schematic marks not fitted | not fitted |
| does not list, with nothing to explain it | fitting unknown; R-BOM-001 fails it |

Nothing is assumed about the last row: it is never read as fitted or as not
fitted. Parts whose prefix is in `non_bom_prefixes` are not expected on a BOM
and are left out of this reading. **An absence read this way is an inference
under the declaration, not a verification**: the method cannot tell a part
left off a variant BOM on purpose from one left off by mistake. Every note
and every report says "inferred not fitted under the declaration, not
independently verified", and lists the parts per BOM with those of unknown
fitting.

**Altium "Standard (No BOM)" (`parse-altium --no-bom-means-not-fitted`).**
Altium leaves a part of this component kind out of every BOM. Whether that
means "not fitted" is a project convention, declared when the netlist is
parsed and recorded in the design file's derivation. With it, kind "Standard
(No BOM)" gives schematic DNP true, kind "Standard" gives false, and any
other kind leaves it unstated. The netlist must be Protel 2.0 and carry the
kind on every part. This describes the design with no variant applied;
variant fitting is not in the netlist.

## Notes, verified aspects and closure

A subject can pass with a note naming what was not compared. Separately, a
passing subject records the aspects its check positively compared and found
in agreement (R-BOM-003: nominal, unit, and every attribute both sides state;
R-BOM-004: footprint). A finding keeps every aspect it has failed on as an
outstanding obligation; a later mismatch adds to the list and never replaces
it. The finding closes only when a passing run verifies every obligation.

## Finding fingerprints

A waiver or false-positive decision binds to: rule, rule version, subject,
the rule's context facts, every evidence item (kind, source, location, claim),
and the configuration values the rule reads (its `config_keys`). Evidence
source revisions are kept in the record but left out of the fingerprint, so a
revision change with identical facts keeps the decision. BOM row numbers and
file paths are shown as evidence locations but are not fingerprinted either,
since both change without the facts changing. Any change in the fingerprinted
facts voids the decision and reopens the finding.

## Evidence each rule may cite

The engine rejects a FAIL result with no evidence, or with evidence of a kind
its rule does not declare.

| Rule | Evidence kinds |
| --- | --- |
| R-VAL-001 | netlist, connectivity_report |
| R-CONN-001, R-CONN-002, R-CONN-003, R-NAME-001, R-PORT-001 | netlist |
| R-BOM-001, R-BOM-003, R-BOM-004, R-BOM-005 | netlist, bom |
| R-BOM-002, R-BOM-006 | bom |
| R-VAR-001, R-VAR-002 | netlist, bom |
| R-VAR-003 | bom, config |

## Subjects

| Subject form | Used by |
| --- | --- |
| `net:<name>` | R-CONN-001, R-CONN-002, R-VAL-001 |
| `reportnet:<name>` | R-VAL-001 (a report net the design splits) |
| `pin:<refdes>.<pin>` | R-CONN-003, R-VAL-001 |
| `netpair:<a> <> <b>` | R-NAME-001 (evaluated when both nets still exist) |
| `port:<sheet><name>` | R-PORT-001 |
| `variant:<v>:refdes:<refdes>` | R-BOM-001, R-BOM-003, R-BOM-004, R-BOM-005 |
| `variant:<v>:bomline:<first refdes>` | R-BOM-002, R-BOM-006 |
| `variant:<v>:net:<name>` | R-VAR-001, R-VAR-002 |
| `variant:<v>:group:<name>` | R-VAR-003 |

## Skipped and exempted subjects

A rule may leave a subject unjudged: it is then neither passed nor failed and
cannot close a finding. R-NAME-001 skips a pair in `net_name_allowlist` and
lists it as an exemption in the report, with its reason and approver.
R-VAR-002 skips a net that has no established source even with every part
fitted, because R-CONN-002 judges that case.

## Internal review findings fixed in 1A-2026-11-29

| # | Defect | Fix |
| --- | --- | --- |
| F-1 | An allow-list entry closed a naming finding as "verified", with no reason, approver or trace in the report | Entries need a reason and an approver; the pair is exempted and listed, never passed |
| F-2 | A variant finding closed when its net lost its source in every variant | R-VAR-002 skips such nets; R-CONN-002 reports them |
| F-3 | Waivers were voided by an unrelated BOM row or a moved file | Row numbers and file paths are left out of fingerprints |
| F-4 | One part without a footprint stopped the whole board from loading | Only pin types are cross-checked at load; part-level gaps are indeterminate per part |
| F-5 | A rail counted as powered although its regulator's input rail was absent | Rail availability chains through each source's input rails |
| F-6 | A declared rail source did not have to be on the rail | Validation requires a pin on the rail; `supplied_from` must name declared rails |
| F-7 | "100NF" did not match "0.1uF"; "1n4148" was read as 1.4148 nF | Capital P/N/U and lower-case units accepted; fraction digits limited so part numbers stay names |

## Defects found by a sweep of the drive analysis, fixed in 1A-2026-11-29-r3

After round 7, every way the drive analysis can count a net as driven was
checked for an unestablished assumption. Three more were found and fixed.

| # | Defect | Fix |
| --- | --- | --- |
| F-8 | An output pin counted as a source although its part's supply rail was unavailable in the variant | A pin drives only while its part's supply pins are on available rails; the rail's sources join the source path |
| F-9 | A net exported as power or ground with no declared supply was assumed available in the full-netlist check | Never assumed; unresolved until declared |
| F-10 | A driving part with no supply pin listed counted as powered | Not established; the engineer declares the pin if it drives |

## Defects found on the first real export, fixed in 1A-2026-11-30-r4

The first run on a real Altium export (a power board: 640 parts, 267 nets, a
BOM that had been through a spreadsheet) showed two false passes in R-BOM-003.
Both reproduced before the fix. Not yet reviewed externally.

| # | Defect | Fix |
| --- | --- | --- |
| F-11 | A part number that lost its leading zero in a spreadsheet (`0430450227` in the schematic, `430450227` in the BOM) compared as equal, because both were read as the same number | Digits written with a leading zero (`0603`, `0430450227`) are text, never a value; `0.47` is still a value |
| F-12 | Two different all-digit part numbers compared as equal when they were within the 1e-6 tolerance meant for scaled values: `2002411732` and `2002411733`, and also `2002411732` and `2002411123` (two real connector part numbers on the board) | Two numbers written without a prefix or unit compare exactly. The tolerance still applies when either side is scaled (`4700` against `4.7k`) |

Known and **not fixed** in this baseline, found on the same export:

- R-CONN-002 reports a definite failure ("no source") when the only possible
  source on a net is an IC pin the library types as passive. A connector pin
  in the same position gives indeterminate. Whether an IC's passive pin
  should make the net indeterminate is an open design question.
- (Addressed in `1A-2026-11-30-r5` by two declarations, see "Fitting
  state".) R-BOM-001 had no way to know that a part is deliberately left out
  of the BOM (Altium component kind "Standard (No BOM)"), or that a variant
  BOM omits its not-fitted parts.

## Review round 9 findings, fixed in 1A-2026-11-30-r6

Each was reproduced against the round 9 snapshot before it was changed, and
each has a negative control and a positive control in `scripts/tests/run_tests.py`
(`Round9Layer1`).

| # | Defect | Fix |
| --- | --- | --- |
| A-53 | A part number compared as a value: `2002411732` matched `2002411733R` through the value tolerance, and `1234/A` matched `1234/B` with only a note | R-BOM-003 1.7.0. Only parts whose prefix is in `passive_value_prefixes` have a value; on every other part the field is an identifier and is compared whole (case and spacing ignored). Values are exact decimals with no tolerance. Uninterpreted text that differs between the two sides, or a unit on one side facing unread text on the other, is indeterminate |
| A-54 | A netlist part missing from a BOM that states fitting was taken as fitted, so a variant check that depended on it passed | Every expected part gets a fitting state for every such BOM; an unexplained absence is unknown. R-VAR-001 1.4.0, R-VAR-002 1.8.0, R-VAR-003 1.4.0 |
| A-55 | The EDIF reader ignored which cell the design block selects: a file whose design pointed at a component cell was still read and R-VAL-001 passed | The design block's cell and library are resolved and must be the one cell that holds the connectivity; one design block only; each instance's view must be the view its cell defines |
| A-56 | An output pin counted as a source when its part had one recognised supply pin and a passive pin on an undeclared net | The completeness rule for rail sources (A-51) now applies to ordinary drivers. R-CONN-002 1.7.0 |
| A-57 | A parameter the two exports disagreed on was dropped, and another name for the same quantity (`Voltage` beside `Voltage Rating`) let the check pass | The design file records the disputed names per part (`parameter_conflicts`); a quantity is unknown if any of its names is disputed |
| Ruling | R-VAR-002 reported "pass" after leaving every net with inputs to R-CONN-002 | Indeterminate, with the count of cases left |
| Ruling | An IC pin typed passive gave a definite "no source" failure | Indeterminate: the pin may drive |

Astra's rulings on the earlier items: A-52, F-5 and F-9 closed; A-51 closed
for rail sources, with its counterpart for ordinary drivers raised as A-56;
A-26, A-45, F-8 and F-10 partly closed pending A-54 and A-56, which this
revision addresses.

## Review round 10 findings, fixed in 1A-2026-11-30-r7

Each was reproduced against the round 10 snapshot before it was changed; tests
are in class `Round10`.

| # | Defect | Fix |
| --- | --- | --- |
| A-64 | On a resistor, `10k` matched `10kH` and `10kF`: prefix context chose numeric parsing but nothing fixed the dimension, and units were compared only when both sides gave one | R-BOM-003 1.8.0. Each numeric part class has a declared quantity (`value_units`: R in ohm, C in F, L in H). An omitted unit is read as that one; a unit of another dimension is a mismatch, also when both sides agree on it. A class with no declared quantity and an omitted unit is indeterminate. A unit written apart from a prefixed number (`10k V`) is joined to it |
| A-65 | An unconnected passive pin on a driver was ignored by the completeness rule, so the output still counted | Unconnected passive and untyped pins are unresolved supply candidates, for drivers and for rail sources. R-CONN-002 1.8.0, R-VAR-002 1.9.0 |
| A-66 | The EDIF reader accepted two definitions of the cell that holds the design, comparing only pins and the presence of contents | A cell with contents may be defined once. A repeated library cell must match in pins, directions and view |
| Ruling 6 | "More than two pins" decided whether a passive pin might drive | Replaced by the declared class `non_driving_prefixes` |
| Ruling 7 | A pass after judging a few nets and skipping many read as full coverage | The rule's reason states the partial coverage; the report totals unjudged subjects per layer |
| Ruling 12 | One run label covered frozen and draft rules together | The report has an "Outcome by layer" table: each layer's own outcome, rule outcomes, open findings, subjects judged, indeterminate and left unjudged, and the rules that did not run |

Astra's round 10 closure of the round 9 items: A-54, A-57, A-58, A-61, A-63
and both rulings closed; A-53, A-55, A-56, A-59, A-60 and A-62 partly closed,
with the remainder raised as A-64, A-66, A-65, A-67, A-70 and A-68.

## Review round 11 findings, fixed in 1A-2026-11-30-r8

Each was reproduced against the round 11 snapshot before it was changed; tests
are in class `Round11`.

| # | Defect | Fix |
| --- | --- | --- |
| A-71 | On a resistor, `4m7Ohm` matched `4M7Ohm` (neither was read as a number, so case-folded text compared equal), `10m` matched `10 m H` (the detached unit was dropped) and `10.5` matched `10R5F` (the R marker hid a contradictory unit) | R-BOM-003 1.9.0, then 1.10.0. The letter-as-decimal-point form accepts every unit, so both `4m7Ohm` forms are read and differ. A number, prefix and unit written apart are joined step by step. An R marker with a unit other than ohm is not read as a value. On a numeric part class, a text that is not read as a number keeps its case: identical texts match, texts differing only in case are indeterminate, and a side that is not read against a side that is, is indeterminate. A number in exponent notation with a signed exponent (`8.85352E+12`, what a spreadsheet leaves of a long number) is read as a number, so the damage shows as a different value. Found by our own probe before round 12 and fixed in 1.10.0: `4k7 H` matched `4k7` with the `H` noted as text. A unit written apart from a letter-point value is now joined to it, and a unit or prefix left over beside an agreeing value (`10kOhm H`) is indeterminate |
| A-72 | A regulator whose `power_in` input sat on its own output net was explained as "supplied from ground": every pin on a rail the part supplies was skipped as an output | See "A part is not powered from its own output" above. R-CONN-002 1.9.0, R-VAR-002 1.10.0 |
| A-73 | The EDIF reader accepted two nets under one identifier with different display names | One net per identifier (matched without regard to case, as EDIF defines), as well as one per display name |

Astra's round 11 closure of earlier items: A-65, A-66, A-67, A-70, A-59 and
A-60 closed; A-64, A-53, A-55, A-56, A-68, A-69 and A-62 partly closed, with
the remainder raised as A-71, A-73, A-72, A-74 and A-75.

## Review round 12 findings, fixed in 1A-2026-11-30-r9

Each was reproduced against the round 12 snapshot before the fix was accepted;
tests are in class `Round12`. Rows marked "own probe" are defects of the same
pattern that our own probes found after the first fix.

| # | Defect | Fix |
| --- | --- | --- |
| A-77 | On a resistor, `10` matched `10 R 5`, `10 k5` and `1/2 Ohm`: the leading number was compared and the rest of the numeric expression became uninterpreted text noted on a passing subject | R-BOM-003 1.11.0, then 1.12.0. The letter-as-decimal-point form written apart (`10 R 5`, `4 k 7`, `10 k5`) is joined and read as one value on a numeric part class. A fraction (`1/2`) is one token: a power rating when it ends in W, otherwise unread, so the side is "not read as a number" and the comparison is indeterminate. Any other numeric text left after the value (a short bare number, `k5`, a second dimensioned value such as `2Ohm`) makes the comparison indeterminate before the nominal values are compared, so neither a pass nor a definite mismatch is claimed on a partial parse (round 12, point 4). Four-digit groups such as `1206` remain text. Round 12 rulings applied in the same version: identical texts that neither side reads as a value are indeterminate, with the textual agreement recorded as evidence (point 1); an unsigned exponent (`1E3`) is read as a number on a numeric part class only (point 2); a single letter written apart after the value (`10k F`) that may be an EIA tolerance grade (F G J K M D C B) is indeterminate rather than a unit mismatch, while an attached letter (`10kF`) is still a unit (point 3) |
| A-77, own probe | After that fix, `1` still matched `1,5k`, `2.2` matched `2.2 4.7`, and `10` matched `10 E3`, `10 0.5`, `10 5k`, `10R//10R`, `10R x2` and `10 (5)`: the list of shapes that continue a number did not cover them. `1E3` against `1 E3` was a definite mismatch on a partial parse | R-BOM-003 1.12.0. The list is replaced by a rule: on a numeric part class, any text after the value that holds a digit, is written only with the characters of a number, multiplier, prefix or unit, and is neither a recognised attribute nor a package code (four digits, or five with a leading zero) leaves the comparison indeterminate. Text with any other letter (`AEC-Q200`, a part number) is a word and stays a note. Stated limit: `10 1000` still passes, the `1000` being taken as a package code |
| Point 3, own probe | `10` against `10 K`, `10 M` or `10 G` was a definite mismatch (the letter read as a multiplier), and `10k F` on both sides a definite conflict with the declared quantity, although K, M, G and F are also EIA tolerance grades | R-BOM-003 1.12.0. A single capital grade letter written apart after the value is read both ways: as part of the value, and set aside. The result stands only when both readings give it; otherwise the comparison is indeterminate. A letter on both sides is read the same way on both, so `10 K` matches `10 K` |
| A-78 | The EDIF reader accepted an instance carrying two `viewRef` blocks, the first naming a cell that does not exist: the later reference overwrote the earlier one before validation, so R-VAL-001 passed | One view reference, one cell reference and one library reference per instance. A second is reported as a problem and the file is refused, so every reference encountered is validated rather than the last stored one. Whether Altium ever emits such a file is not established; this closes a malformed-input acceptance, not an exporter behaviour |
| Point 1, on the real board | On a board whose value field holds manufacturer part numbers, the point 1 ruling leaves every resistor, capacitor and inductor undecided: 811 of 1,211 comparisons on the pilot board, with the findings unchanged | No rule change. The remedy is a declaration by the engineer: a part class whose value field holds a part number is taken out of `passive_value_prefixes`, and its texts are compared as part names. R-BOM-003 now says so in its reason whenever identical text is not read as a value (1.12.0) |
| A-78, own probe | The reader also merged a second `interface` block into a cell (a part with one more pin), a second `Joined` block into a net, and a second `contents` block into the sheet; accepted a pin listed twice in one net; and let a second library reference in the design block replace the first | One interface per view, one contents block per cell, one Joined block per net, a pin once per net, one library reference in the design block. Each repeat is a problem and the file is refused |
| A-78, own probe | A property stated twice on one instance with different values was read as the first value (the export repeats properties, identically on the real board) | Identical repeats are one statement. A property stated with two different values is disputed: dropped, recorded in `parameter_conflicts` and listed in the capability note, like a parameter the two exports state differently |

Astra's round 12 closure of earlier items: A-72, A-73, A-74, A-56, A-62 and
A-68 closed; A-75 and A-69 closed within the stated operating model; A-71,
A-53, A-64 (remainder A-77), A-55 (remainder A-78) and A-76 (remainder A-79
to A-81, in `rules_1B.md`) partly closed. Rulings: identical unread text is
indeterminate (point 1); an unsigned exponent is read on a numeric class
(point 2); a letter that may be a grade is indeterminate, not a failure
(point 3); no definite mismatch from a partial parse (point 4); the
single-candidate source pin is accepted as reliance on the declaration (point
5); EDIF identifiers compared without regard to case is provisionally
accepted, with the EDIF 2 0 0 clause still to be verified (point 6).

## Review round 13 findings, fixed in 1A-2026-11-30-r10

Each was reproduced against the round 13 snapshot before it was changed; tests
are in class `Round13`. Rows marked "own probe" are gaps of the same pattern
that our own probes found after the first fix.

| # | Defect | Fix |
| --- | --- | --- |
| A-82 | On a resistor, `10` matched `10 milliohm`, `10 x2` written with the multiplication sign, and `10 1000`. The rule decided which leftover text was harmless by its characters: a word with any other letter was a note, and four digits were a package code | R-BOM-003 1.13.0. No text is harmless by its characters. After the nominal value, text is either a recognised attribute (voltage, power, current, tolerance, dielectric), one of the grade letters J, D, C, B (which cannot change a number), or text the engineer has declared as descriptive in `value_metadata_tokens`. Anything else leaves the comparison indeterminate, before the nominal values are compared. The default list is empty, so `10k 0402` is indeterminate until `0402` is declared |
| A-82, own probe | The declaration itself could hide meaning: `5`, `k5`, `5k`, `x2`, `2Ohm` or a bare `k` were accepted as descriptive, and `10` then matched `10 5` | A text written only with the characters of a number, multiplier, prefix or unit cannot be declared, except a group of four or more digits such as a package code. Declaring `1206` is the engineer's statement that `1206` after a value is a package code on this board |
| Point 4 | `10 K` matched `10 K`: a grade letter that is also a multiplier was read the same way on both sides because that made them agree | Each side is read both ways, independently, and the result stands only when every pairing gives it. `10 K` against `10 K` is indeterminate: the texts agree, the value is not established |
| Point 3 | With a part class declared as carrying part names, the larger count of judged subjects read as if nominal values had been checked | The rule's reason states "nominal value compared for N subject(s); part-name text compared for M subject(s), whose nominal values are not compared" on every run |
| A-83 | Two EDIF properties with one identifier and two display names (`Voltage Rating` 50V, `Other` 25V) were both read, the first kept, no conflict recorded | The reader keeps each property's identifier with its display name. An identifier under two names, or a name under two identifiers, establishes neither property: every name involved is dropped, recorded in `parameter_conflicts` and listed in the capability note. Identical repeats are still one statement |
| Item e | R-BOM-002 failed on every row an ECAD tool marks Not Fitted, because it writes quantity 0 beside the designator | R-BOM-002 1.1.0, as in the rule table above. A fitted row with quantity 0, a not-fitted row with a wrong non-zero quantity, and quantity 0 in a BOM with no fitting column all still fail |

Astra's round 13 closure of earlier items: A-78 and A-80 closed; A-77, A-53,
A-64 and A-71 partly closed (remainder A-82); A-55 partly closed (remainder
A-83); A-79, A-81 and A-76 partly closed (remainders A-84 and A-85, in
`rules_1B.md`). It found no wrong pass on real data within a rule's scope,
and ruled that the exit criteria are a gate on the trustworthiness of what 1A
claims, not a measure of what the tool is useful for.

## Review round 14: no frozen rule changed

Round 14 (on `1A-2026-11-30-r10`) closed A-82, A-83, A-53, A-55, A-64, A-71,
A-77 and A-79 for the frozen rules, and found no new defect in them: no wrong
numeric pass in R-BOM-003 and no unsupported part parameter from the EDIF
reader. The baseline stays `1A-2026-11-30-r10`; every frozen rule keeps its
version. Its new findings (A-86 to A-95) are in the draft rules, the buck
trial and the parser, and are recorded in `rules_1B.md`.

Three things outside the rules changed, for every run:

- **The parser reads only a layout rule as a layout directive** (A-94). See
  `design_schema.md`. A raw export that carries directives of the known
  grammar is read as before; one that carries anything else in their place is
  refused.
- **The report** puts High-severity findings first, whatever they are about,
  then the groups (point 9). Low-severity near-duplicate net names from
  R-NAME-001 (names that differ by one inserted digit) are listed under
  "Review leads". The rule, its findings and their decisions in the register
  are unchanged; only where the report lists them.
- **What "subjects judged" counts** is beside the layer table (point 4):
  R-BOM-003 states how many subjects had their nominal value compared and how
  many had part-name text compared. The counts were in the rule's reason
  already; they are now data in the run as well.

Exit criteria after round 14: criterion 1 not accepted (same-saved-state raw
reconciliation, the EDIF identifier clause, and the directive grammar, now
narrowed); criterion 2 accepted with conditions, for the frozen rules only;
criterion 3 accepted for the frozen rules. Reliance on layer 1 passes is not
lifted: the remaining gate is acceptance of a raw baseline and the parser. A
raw run counts toward criterion 1 with its raw hashes, the parser version,
evidence for the directive grammar, matching pin inventory and connectivity,
and an explanation of any directive difference.

## Review round 15: no frozen rule changed

Round 15 (on `1A-2026-11-30-r10`) raised nothing against the frozen rules.
Its six findings (A-96 to A-101) are in the draft pin rules and the pin
records, and are recorded in `rules_1B.md`. The baseline stays
`1A-2026-11-30-r10`.

Changes outside the rules, for every run:

- **The report shows a note recorded on an open finding.** A decision that is
  not a waiver (`undecided`, `fix`), with its rationale, appears beside the
  finding under "Note on record". It is the place for what is known beyond
  the exports, such as a drawing that disagrees with them. The finding stays
  open and blocking.
- **Left-unjudged subjects are counted by reason** in their own section.
- **A layout rule under a name not seen in a real export** is reported as
  unverified metadata. Its shape does not establish what it is, and an export
  that carries one is not accepted baseline evidence until that is settled.

Exit criteria after round 15: criterion 1 not accepted (same-saved-state raw
reconciliation and the EDIF identifier clause; the narrowed directive grammar
is accepted for the three observed families). Criterion 2 accepted with
conditions for the frozen rules, the condition being the draft rules' closure
paths, which round 15 found still open (A-96, A-97) and which are now
changed. Criterion 3 accepted for the frozen rules. Reliance on layer 1
passes is not lifted.

