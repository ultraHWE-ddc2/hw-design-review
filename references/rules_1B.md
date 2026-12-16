# 1B rule list (draft) and the three layers

Draft `1B-2026-11-30-d7`, revised after review rounds 9, 10, 13, 14 and 15 (A-57 to A-63, A-67 to A-70, the reviewer's item f on R-I2C-001, A-86 to A-95, and A-96 to A-101). d5 added three rules that rest on reviewed pin records (R-PIN-001, R-LIM-001, R-CONN-004), built after two real boards showed that the errors that mattered were pin-function and pin-limit errors. Round 14 was their first external review and round 15 the second: each accepted them with changes, and d6 and d7 make those changes. They are not accepted for reliance. Not frozen. Rounds 11 to 14 also changed the buck trial (A-74 to A-76, A-79 to A-81, A-84, A-85, A-92). A run
executes the frozen 1A rules and these rules together; its manifest records
the identifier `<1A ruleset>+<1B ruleset>` and every rule version.

## The three layers

| Layer | Question | Where it lives | State |
| --- | --- | --- | --- |
| 1. Consistency | Do the netlist, the BOMs and the variants agree, and is anything unconnected or undriven? | `rules_1A.md`, rules R-VAL, R-CONN, R-NAME, R-PORT, R-BOM, R-VAR | Frozen baseline, under external review |
| 2. Ratings and pin checks | Is each part within its rating where it sits, and does any pin contradict what its pin record states, given what the engineer declares? | This file, rules R-DER, R-I2C, R-PIN, R-LIM, R-CONN-004 | Draft |
| 3. Design calculations | Is each circuit sized correctly for its job (ripple, saturation, current limit, loop)? | `scripts/hwreview/calc/`, the parts library | Trial: one topology, outside the rule list |

Layer 1 needs only the exports. Layer 2 also needs declarations of operating
conditions, because a netlist says which rail a part is on and not how many
volts the rail carries. Layer 3 also needs datasheet values, held as part
records, and a description of each circuit's design intent.

## Rules

| Rule | Version | Check | Needs (capabilities) | Inputs and configuration | Default severity | Indeterminate / not applicable when |
| --- | --- | --- | --- | --- | --- | --- |
| R-DER-001 | 1.0.0 | For every two-terminal capacitor, the largest voltage the declared rail ranges allow across it, against its rated voltage from the library. Above the rating: High. Above the declared derating limit: Medium | component_parameters | design; rail_voltages, derating_policy, capacitor_prefixes | Medium | rail_voltages or derating_policy not declared; a terminal on a net of undeclared voltage (the net is reported, the capacitor is not judged); rated voltage missing, unreadable or stated twice with different values; not a two-terminal part |
| R-I2C-001 | 1.3.0 | For each declared bus line and each variant, each segment of the line that holds a device pin: a pull-up must be fitted (High if none, which also catches a device cut off by an unfitted series resistor); the effective pull-up must be at least (Vrail - 0.4 V) / Isink for the declared mode, and at most trise / (0.8473 x Cbus) when the bus capacitance is declared | component_parameters | design, BOMs; i2c_buses, rail_voltages, resistor_prefixes, fitting_from_boms | Medium | i2c_buses or rail_voltages not declared; bus capacitance not declared (the message gives the capacitance the fitted pull-up supports); fitting unknown for a pull-up or a series resistor; resistance missing or unreadable. Not applicable when i2c_buses is declared as [] |
| R-PIN-001 | 0.3.0 | Pin-record contradictions. For every part with a pin record: a supply input that the record says needs a voltage at all times, on the net of the pin that voltage is referred to (or on a net declared at the same fixed voltage), and a pin that must not be connected sharing a net, are High failures. A ground pin on a net declared off 0 V, and two different terminals of one discrete part on one net, are review leads | none | design, BOMs, pin records; supply_nets, rail_voltages | High | No pin records given; a supply input or ground pin on a net that is not declared either way; a supply input on a ground pin's net whose record states no always-applicable requirement; a part no variant is established to fit; any record that is not approved evidence (the subject is left unjudged) |
| R-LIM-001 | 0.3.0 | For every pin with a continuous limit in its record, on a net with a declared range: the range against each end of each limit. Beyond an absolute maximum: High. Above a recommended range: Medium. A pass names each end compared, with its value and reference pin. An open-drain output on an undeclared net with a resistor to a rail above its absolute maximum is a review lead | none | design, BOMs, pin records; rail_voltages, resistor_prefixes | High | No pin records given; rail_voltages not declared; a limit that applies only in a state, or is referred to a pin not on a 0 V net (one line per part and reason); a pin on a net of undeclared voltage (the net is reported); a part no variant is established to fit; any record that is not approved evidence |
| R-CONN-004 | 0.4.0 | Every pin of every part that is on no net, from the complete pin list in the EDIF export; with a record, also a pin alone on a net that holds no other pin. With a record: an open pin that must be connected is a High failure when some variant is established to fit the part; a pin that may be unused, has no internal connection or must not be connected is in order. Without a record nothing is a failure: a part with no pin on any net, and a two-pin part that is not a connector with one pin on no net, are review leads, each with the variants that fit the part | none | design, BOMs, EDIF connectivity report, pin records; ignore_unconnected_prefixes, connector_prefixes | High | The connectivity report is not an EDIF export; a part the EDIF lists no pins for, or whose pins the two exports disagree about; any other part with a pin on no net and no record (one line per part, naming the pins); a state-dependent pin; a must-connect pin whose net holds only pins of its own part, or only parts of unknown fitting; a part of unknown fitting; any record that is not approved evidence |

### Failures, review leads and passes

The three pin rules give three kinds of result, kept apart (round 14):

- A **failure** is a stated requirement contradicted by the netlist or by a
  declaration. It opens a finding whatever stands behind the record. The
  finding carries an **evidence status** beside its severity: `approved pin
  record`, `DRAFT pin record`, or `approved pin record, provisional match`.
  Severity says how serious the finding is if it is real; the status says how
  far its evidence has been approved. A High finding on a draft record is
  still to be acted on.
- A **review lead** is an observation an engineer has to read, which
  contradicts no stated requirement and can be deliberate. It is an
  indeterminate result: it opens no finding, its subject has not passed, and
  a rule with a lead has not passed. The report lists leads under their own
  heading. A lead cannot yet be given a recorded decision; that is not built.
- A **pass** is given only on approved evidence: a signed record, with
  complete evidence, matched to a part whose identity is established. A
  subject that would pass on a draft record or a provisional match is **left
  unjudged**. It is not a pass, so it cannot close a finding (A-86). One
  thing closes a finding whatever stands behind the record: a pin that was
  open and now shares its net with a pin of another part, because that is
  read from the exports. It says the pin is connected to something, not that
  it is connected to the right thing.

**A finding is closed only against the requirement it was raised on** (round
15, A-96 and A-97). A pass covers the aspect it names and nothing else, and
the aspect names the requirement itself:

- `absolute maximum, upper limit 30 V against pin 2`: one end of one limit,
  with its value and reference pin. A record changed to 40 V, or to no upper
  end, verifies another aspect or none.
- `supply against pin 2`: the supply input compared with the pin its
  operating voltage is referred to.
- `connected to another part`: a pin of another part is on the pin's net.
- `open pin allowed by the record`: the pin is open and the record lets it
  be. This does not close a finding that the pin must be connected.
- `ground at 0 V`, `left unconnected`.

So a requirement that is changed or removed, even in a signed record, does
not close the finding it was raised on: the run reports that it "passed this
subject but did not compare" the original aspect, and the finding stays open
until a person closes it by a recorded determination with a rationale. Only
meeting the original requirement closes it by itself.

**A finding is a statement about a build** (A-100). All three rules raise a
finding on a pin only when some variant is established to fit the part. Where
fitting is unknown the same observation is an indeterminate result that says
so, and a part no variant fits is left unjudged.

### Pin records

A netlist says which pin is on which net, not what the pin is. A pin record is
an engineer's reviewed statement, from the datasheet, of each pin's role,
whether it must be connected, and the voltages it tolerates. One JSON file per
library part, schema `hwreview.pinrecord/1`, in a directory given with
`--pin-records`. Example: `references/examples/pin_record_example.json`.

- **Identity.** `library_name`, `library_reference`, `footprint`, and
  `pin_numbers_digest`: the SHA-256 of the part's pin numbers, one per line,
  in natural order. The digest is an inventory check: it detects a record
  applied to a symbol with other pins. It covers numbers, not names, because
  the exports give no name for a pin on no net. It does not show that the
  symbol is unchanged, and it does not detect a changed function or limit.
- **Applicability.** `applies_to` lists manufacturer, part number and package.
  One record is for one package: entries that name different packages are
  refused. The record binds its footprint to that package, and the sign-off
  is what stands behind the binding.
- **Matching** (A-87). A record applies to a design part only when library
  name, library reference, footprint and pin numbers all match, and every
  statement of the part's identity that the inputs make is one the record
  names. The statements are collected from all of these, never from the first
  that answers: each BOM that lists the part, with its manufacturer; every
  library parameter whose name is a part number (`Manufacturer Part Number`,
  `Manufacturer Part Number 2`, `MPN`, `Part Number`), with the manufacturer
  parameter of the same number; and the design file's own part-number field.
  A statement with a manufacturer must match an entry's manufacturer and part
  number, compared without regard to case and spacing; one without must match
  a part number. One statement the record does not name means no match, and
  the reason quotes it. So a library parameter that names another part is not
  overridden by a BOM, a substitution in another variant's BOM is not
  ignored, and the same part number from another manufacturer is another
  part. The exports disputing any identity parameter means no match. Two
  manufacturer parameters of one part number that differ (`Manufacturer = A`
  beside `Mfr = B`) leave that identity unresolved, whichever the export
  lists first, and no record is matched (A-98). No match means no record: the
  part is as it was, and is counted as not covered. Two records that match
  one part match neither.
- **A provisional match.** When nothing contradicts the record and the
  identity is still not established, the match is made and marked
  provisional: no input states the manufacturer of the part number, or the
  part number comes from the value field alone (used only when no BOM or
  library parameter states one, on a part class that is not declared
  numeric). A provisional match counts as a draft does.
- **Each pin** has a `role` (`supply_input`, `supply_output`, `ground`,
  `signal_input`, `signal_output`, `open_drain_output`, `bidirectional`,
  `analog`, `passive`, `no_internal_connection`), a `connection`
  (`must_connect`, `may_be_unused`, `must_not_connect`, or `state_dependent`
  with its condition), optionally `needs_external_source` (false for a pin the
  part drives itself, such as a timing pin), optionally a `terminal` for a
  discrete part, and `limits`. A supply or ground pin marked
  `must_not_connect` is refused: the two statements contradict each other.
- **A limit** has a `kind` (`absolute_maximum` or `recommended`), `min_v` and
  `max_v`, the `reference` pin it is measured against, `applies_when`
  (`always`, or a state in words) and a `duration` (`continuous` or
  `transient`). Both `min_v` and `max_v` are written, each a number or
  `null`: an end that does not exist is stated, not left out.
- **Every key is checked, at every level** (A-88). A key the schema does not
  name is refused, in the record, its identity, an `applies_to` entry, a pin,
  a limit, the evidence and the sign-off. A limit written `max_volts` would
  otherwise be a limit with no upper end.
- **Evidence** per pin: the document, its revision, the document's SHA-256,
  and a page or section. A location must be usable: a page number, or text
  that is not blank; a location of another type refuses the record, and a
  blank one makes it a draft (A-99). So does a digest that is one digit
  repeated: it has the form of a digest and is the digest of no document.
  `basis` is `quoted` (the document states it there),
  `derived` (reasoned from what the document states, with the reasoning) or
  `inferred` (read from a symbol or pin name with no datasheet read, with the
  reasoning). An inferred entry is never approved evidence. A finding says
  whose statement it rests on: "the datasheet requires" only for a quoted
  entry, "the record, derived from the datasheet," or "the record, inferred
  from the pin name with no datasheet read," otherwise, and an inferred
  entry shows in the finding's evidence status.
- **A record must list every pin.** One that does not is refused, and one bad
  record in the directory refuses the run.
- **Sign-off** (A-95). `reviewed_by`, `reviewed_on` (a calendar date,
  YYYY-MM-DD), a `revision` (a whole number, 1 or more), and
  `content_sha256`: the SHA-256 of the record without the sign-off block. A
  sign-off block that is present is complete and well formed, or the record
  is refused. The sign-off is an attestation by a named engineer, of the same
  standing as `declared_by` in the configuration. It is not authentication:
  the digest shows what was signed, not who signed it. **It is the
  engineer's to give. A tool, or an assistant, that can compute the digest
  must never write the block.**
- **Approved, or a draft.** A record is approved evidence only when it has a
  well-formed sign-off over its present content, every pin's evidence is
  complete (document, revision, SHA-256, and a page or section), and no pin
  rests on inference. Otherwise it is a draft, and its status says why: `not
  signed`, `changed after it was signed`, `2 pin(s) give no SHA-256 of the
  document`, `3 pin(s) rest on inference from a symbol or pin name`. A draft
  can raise a finding. It cannot make a subject pass.
- **Every finding cites the record:** the datasheet location, and the record's
  file, digest and status. The digest is in the finding's fingerprint, so a
  changed record voids an accepted decision that rested on it.
- **Not in a record:** the rail a pin is expected to be on in this board, or
  the role the circuit gives it. A record is reusable datasheet evidence; the
  expected rail is design intent and belongs with the board's declarations.
- **Not built:** supply dependencies of outputs; family templates; records
  feeding the drive analysis of R-CONN-002 (R-PIN-001 only notes where the
  library's pin type and the record disagree, and R-CONN-002's result is not
  corrected by it); a recorded decision on a review lead.

### R-PIN-001 in detail

- **What it is.** Three contradiction checks. It does not establish that a
  pin is on a net its function permits: a supply input on a declared supply
  may still be on the wrong supply, and most swapped terminals contradict
  nothing a record states. On the second real board it would have caught at
  most one class of the six wiring errors that were corrected.
- **Supply input against its stated reference** (round 15, A-101). The check
  is made only when the record states the requirement it contradicts: the pin
  must be connected, it has a recommended minimum above zero that applies
  always, and that minimum is referred to one pin. Then a supply input on the
  same net as that reference pin, or on a net declared at the same fixed
  voltage as its net, is a failure: there is no voltage across the supply.
  The reference is the pin the record names, not any ground-role pin of the
  part: a part can have several. A supply input the record lets be unused,
  makes state-dependent, or gives only a mode-dependent range states no such
  requirement; if it sits on the net of one of the part's ground pins the
  result is indeterminate and says which statement is missing.
- **A ground pin is the part's local reference**, not a statement about board
  ground. On a net declared at 0 V it is in order. On a net declared at
  another voltage it is a review lead: a part can work in a shifted reference
  domain, and an engineer confirms the domain is intended.
- **An undeclared net contradicts nothing.** A supply input or ground pin on
  one is indeterminate, with the declaration that would settle it. (On the
  first real board that case was a supply pin behind a filter.)
- **The checks are made independently.** A pin that must not be connected is
  judged whatever else about the part is undecided.
- It does not judge whether the circuit does what was intended, never infers
  a function from a net name, and never calls a transistor or diode reversed.
  Two terminals of one part on one net are a review lead, with the words
  "this can be deliberate".
- A pin on no net is left to R-CONN-004.
- Where the library types a pin as an input and the record says the part
  drives it itself, the rule notes that a "no source" finding from R-CONN-002
  on that net may be a false alarm. R-CONN-002 itself is unchanged.

### R-LIM-001 in detail

- **The voltage of a net comes only from its declaration** (A-89). The rule
  never works a voltage out from the parts on a net.
- **Direct case.** The pin's net has a declared range. Above the limit's
  maximum, or for an absolute maximum below its minimum, is a failure. One
  finding per pin, at the severity of the worst limit broken, naming each.
- **A pass names each end it compared**, with its value and reference pin:
  `absolute maximum, upper limit 40 V against pin 2`. An end the record does
  not give is not compared and verifies nothing. Where the pin's record has
  more, the pass carries a note of what was not compared: a transient limit,
  the lower end of a recommended range.
- **Limits that cannot be judged are one line per part and reason**, naming
  the pins: a mode-dependent limit on every supply pin of a large part is
  one thing to know, not twenty lines.
- **The lower end of a recommended range is not compared, and that is
  said.** It is where the part starts to work, not a stress limit, and a rail
  that can be off does not violate it. Whether the rail is high enough when
  the part is on needs the off state told apart from the operating state,
  which a declared range does not do. Until it does, operating-range coverage
  is incomplete: an always-on supply below the part's minimum is not found.
- **Pulled-up open-drain output: a review lead.** An `open_drain_output` on a
  net with no declared voltage, with a two-pin resistor to a rail declared
  above the pin's absolute maximum, is reported as a lead that names the
  resistor, the variants that fit it, and what else is on the net. It is
  never a failure and never a pass: a second resistor to ground makes a
  divider, another driver may hold the net, and the resistor may not be
  fitted. A resistor no variant fits raises nothing. The engineer settles it
  by declaring the net's range, which the direct case then judges.
- **Not judged:** transients, sequencing, the unpowered state, a limit that
  applies only in a state, a limit referred to a pin that is not on a 0 V
  net.

### R-CONN-004 in detail

- The pin list comes from the EDIF export's library cells, which list every
  pin of every part. A CSV connectivity report cannot support the rule.
- **A missing pin list is not "no pins on no net"** (A-90). A part the EDIF
  export lists no pins for, a part with an empty pin list, and a part whose
  pins the two exports disagree about (a pin on a net in one and not in the
  other, or on a net in the netlist and absent from the EDIF pin list) are
  each indeterminate.
- **Without a record nothing is a failure** (A-93). Two cases are review
  leads, each with the variants that fit the part: a part with no pin on any
  net, and a two-pin part that is not a connector with one pin on no net. On
  the second real board these were an LED placed and never wired, and a
  capacitor with one pin open. They are true of the drawing; whether they are
  a defect depends on fitting and intent, and a prefix does not establish
  either. A part no variant fits is not judged. A part that is on no net by
  design (a jumper shunt) belongs in `ignore_unconnected_prefixes`.
- **With a record**, a pin that must be connected and is open is a High
  failure, and the finding says which variants fit the part. It is a finding
  only when some variant is established to fit the part; with fitting
  unknown it is indeterminate; a part no variant fits is not judged (A-100).
- **Open means connected to nothing** (A-96). With a record, a pin alone on
  a net that holds no other pin is as open as a pin on no net. A pin whose
  net holds only other pins of its own part is neither: it is indeterminate
  when it must be connected, because that can be what the datasheet asks or
  two floating pins tied together. A wired pin verifies `connected to
  another part` and nothing about what it is wired to.
- **Connected in a build means the other part is in that build** (own probe
  of A-96 and A-100). In every variant that fits the part, some other part
  on the pin's net has to be fitted too. A must-connect pin whose net holds
  only parts that such a variant leaves out is a High failure naming the
  variant: there the pin is connected to nothing. Where their fitting is
  unknown it is indeterminate. Neither verifies a connection, so neither
  closes a finding.
- The pin's electrical type is not used. The exports give a type only to a
  pin that is on a net, so a rule that flagged "input or I/O pins on no net"
  could not tell them from passive ones.
- Any other part with pins on no net and no record is one indeterminate line
  naming the pins, so that a transistor terminal on no net is visible before
  its record exists.
- A no-connect marker on the drawing is not read as a statement of what the
  pin is.

### R-DER-001 in detail

- **Stress** across a capacitor on nets A and B is the larger of
  `max(A) - min(B)` and `max(B) - min(A)`, from the declared ranges. A rail that
  can be off should be declared with `min_v` 0.
- **Rated voltage** is the library parameter `Voltage Rating (DC)`, `Voltage
  Rating`, `Voltage - Rated`, `Rated Voltage` or `Voltage`, read as a number
  followed by `V` (or `kV`). If a part has more than one of these and they
  differ, it is indeterminate.
- **One limit for every capacitor.** Per-technology limits (ceramic, polymer,
  electrolytic, tantalum) are not supported yet; the report quotes each failing
  part's value so a stricter limit can be applied by hand.
- **Not judged:** ripple current, DC-bias loss of capacitance, temperature,
  surge and transient voltage, AC-rated (X and Y) capacitors unless their nets
  are declared.

### R-I2C-001 in detail

- **A bus line** is the list of nets the engineer declares for SCL and for SDA.
  Series resistors split a line into several nets; list them all.
- **Fitting must be established** (A-58). With no BOM, or a BOM that carries no
  fitting information, the rule is indeterminate: the netlist as drawn is not
  a build. A pull-up or series resistor a BOM does not list has unknown
  fitting.
- **Segments.** Per variant, the nets of a line are grouped by the fitted
  two-pin resistors that join two of them. A segment holding a pin of a
  device fitted in that variant is judged; a one-pin part (a test point) is
  not a device, and neither is a resistor.
- **Series resistors: reach, but no electrical verdict** (A-59, A-67). A fitted
  series resistor joins two segments only when its resistance is read and is
  at most 100 ohm; a larger or unreadable one makes the line indeterminate.
  Joining means only that a pull-up reaches the far side, so that a missing
  pull-up or a cut-off device is still reported. A segment that contains a
  fitted series resistor above zero ohm gets no verdict on levels or rise
  time: both depend on where the capacitance sits, which the declarations do
  not say (100 ohm, a 4.7 k pull-up and 75 pF beyond it give 305 ns against
  300 ns). The message gives an estimate with all the capacitance beyond the
  series resistance, labelled as an estimate. Only a zero-ohm link is a wire.
- **Powered state only.** The bus is judged with each pull-up rail at its
  declared maximum. A rail declared from 0 V still counts as a pull-up rail;
  whether the bus behaves while that rail is off is not judged.
- **A pull-up** is a fitted two-pin resistor from a net of the segment to a net
  whose declared maximum voltage is above zero.
- **Limits** are from the I2C-bus specification (NXP UM10204): rise time 1000 ns
  (standard), 300 ns (fast), 120 ns (fast-mode plus); low level 0.4 V at 3 mA,
  or at 20 mA in fast-mode plus. The rise time of an RC charge from 30% to 70%
  is `0.8473 x R x C`.
- **A rating that is not a finite number is unreadable** (A-70): a text such as
  400 digits followed by `V` overflows to infinity, and is indeterminate.
- **Resistance** is the library parameter `Resistance` or `Value` of a part
  in a declared resistor class. It is read with or without a unit (`10kR`,
  `6.49kO`, `4.7k`, `33`, `4k7`): on a resistor a number with no unit is a
  resistance (round 13, item f). The number is read by the value parser the
  BOM rules use, so a unit of another dimension, or any text left after the
  value, is unreadable here too.
- **Not judged:** bus capacitance itself (declare it); the sink capability,
  low-level voltage and input thresholds of each device (the specification's
  0.4 V at 3 mA, or 20 mA in fast-mode plus, is used for every device and
  every rail voltage, which the specification does not guarantee below 2 V);
  resistor tolerance; pull-ups to more than one voltage; level shifting; and
  a pull-up that lives off the board. These must be settled before the rule
  is frozen.

## Declarations these rules rest on

All three are engineering declarations with a named author, hashed into the
run manifest and into the fingerprint of every finding that depends on them.

```json
"rail_voltages": {"declared_by": "<engineer>", "rails": [
    {"net": "GND", "min_v": 0, "max_v": 0},
    {"net": "VIN", "min_v": 0, "max_v": 36, "note": "vehicle supply, load dump clamped"}]},
"derating_policy": {"declared_by": "<engineer>", "reference": "<policy document and revision>",
                    "capacitor_voltage_ratio_max": 0.8},
"i2c_buses": {"declared_by": "<engineer>", "buses": [
    {"name": "SENSOR", "mode": "fast", "capacitance_pf": 120,
     "scl": ["I2C_SCL", "SCL_B"], "sda": ["I2C_SDA", "SDA_B"]}]}
```

`i2c_buses` absent means R-I2C-001 is indeterminate; `"buses": []` declares
the design has none. Every number in a declaration must be finite: `NaN`,
`Infinity` and numbers too large to be finite are refused wherever the tool
reads JSON (A-60), because a comparison against one is false either way.

## Part parameters

Both rules read each part's library parameters from the design file
(`components[].parameters`). `parse-altium --edif board.EDF` takes them from
the EDIF export and cross-checks them against the Protel 2.0 netlist. The
netlist alone does not grant the `component_parameters` capability: on a real
export it listed only some of each part's parameters. A parameter the two
exports state differently is dropped, listed in the capability note and
recorded on the part (`parameter_conflicts`). A quantity that a library may
hold under several names (`Voltage Rating`, `Voltage`) is unknown if any of
those names is disputed: another name surviving does not settle which export
was right (A-57).

The parameters are what the library says. A wrong library entry gives a wrong
result, so the evidence of every finding quotes the parameter text it used.

## Layer 3 trial: buck design calculations

`hwreview calc-buck --stage stage.json --parts parts_library --out review.md`

- **Stage description** (`hwreview.stage.buck/1`): design intent, placeholder
  derating limits, and what the netlist shows around the controller. Every
  value names its basis: netlist, library, diagram or assumption. Example:
  `references/examples/buck_stage_example.json`.
- **Part records** (`hwreview.part/1`, in `parts_library/`): the numbers the
  checks need from a datasheet, each with its section, plus the datasheet's
  title, revision and link, who extracted them and who verified them. A
  record's `verified_by` is null until an engineer has checked it against the
  datasheet; the review lists every unverified record it used.
- **Verdicts:** FINDING, VERIFY, OK, CANNOT JUDGE. Nothing is assumed: a check
  whose input is missing says what it needs. A pin above an absolute maximum
  is a FINDING; VERIFY is for uncertainty or thin margin below a limit (A-61).
- **Results are conditional.** While any part record used is unverified, or
  the stage states a value over a record's, the "within limits" section says
  so and names them. The switching frequency is an estimate until the
  datasheet's equation is in the part record, so that check is never better
  than VERIFY, and a comparison with typical saturation or heat figures is
  never called within limits, whatever the margin.
- **A verdict carries the quality of what it rests on** (A-76). The switching
  frequency is an estimate, the saturation and heat figures on record are
  typical values at 25 C, and the gate charge is on record without its
  conditions. A check that rests on any of these returns VERIFY where its
  arithmetic would say OK, until the part records carry guaranteed figures.
  A FINDING is never softened this way. With the shipped records the OK
  verdicts left are static or nominal: set point, mode strap, enable divider,
  pin voltages, MOSFET voltage and capacitor voltage derating. The inductance
  check (L-1) is labelled as nominal design guidance.
- **A bound is used in the arithmetic it governs, not only tested for
  presence** (A-79 to A-81). The guaranteed fields and what each one does:
  `fsw_bounds_hz` (min/typ/max) replaces the frequency estimate;
  `l_min_over_current_h` sets the worst-case ripple, and through it the
  full-load peak, the current-limit need (I-1), the RMS current (L-2, I-3)
  and the delay overshoot (I-2, I-3), so none of those is OK without it;
  `i_sat_min_over_temperature_a` is the saturation figure the peak is compared
  with, and `i_rms_rated_a` (with `at_ambient_c` and `rise_c`) the figure the
  RMS current is compared with: L-2 needs both, and a peak or RMS above either
  is a FINDING; `t_delay_isns_max_s` bounds the comparator delay;
  `ton_min_max_s` and `toff_min_max_s` are the maxima of the minimum on- and
  off-times that D-1 compares with; and the gate charge's `at_vgs_v` must be
  at or above the highest gate-drive voltage (the VCC regulator's maximum, or
  the bias rail when VCCX is powered) for Q-2, because gate charge rises with
  gate voltage and a figure taken below the drive is not an upper bound.
  Tests assert that changing a bound's value or applicability changes the
  verdict, not only that adding the field unlocks OK.
- **A guaranteed figure that contradicts its own record is not used** (own
  probe after A-79 to A-81). Each one must be a finite positive number on the
  conservative side of the typical or nominal figure the same record carries:
  `l_min_over_current_h` at or below the bottom of the tolerance band at zero
  current; `i_sat_min_over_temperature_a` at or below the typical 25 C current
  for a 30% drop; `t_delay_isns_max_s`, `ton_min_max_s` and `toff_min_max_s`
  at or above the single figures on record; `fsw_bounds_hz` in order and
  overlapping what the fitted RT resistor gives by the datasheet's table;
  `i_rms_rated_a` with its ambient temperature and rise. A figure that fails
  is set aside, the checks that would rest on it are judged as if it were
  absent, and check R-1 (CANNOT JUDGE) names it with the reason. Before this,
  an inductance "lower bound" of 1 H, or a negative one, turned I-1 to OK.
  Round 13 changed two of these conditions. A saturation bound must state
  the inductance drop it is defined at (`at_drop_pct`); it is compared with a
  typical figure only when that figure uses the same drop, and it is usable
  only at a drop the design's policy permits (`inductance_drop_max_pct`).
  The conditions of `i_rms_rated_a` must be physically meaningful: a finite
  ambient and a positive rise.
- **A datasheet RMS rating does not carry a thermal conclusion** (A-84). It
  holds for its own ambient, temperature rise and test mounting. It can show
  a FINDING (the current is above it) and cannot show that this board is
  within limits. L-2 is OK only with a limit an engineer has reviewed for the
  application, `intent.inductor_rms_limit_a`, whose value is the one
  compared. The entry names its reviewer (`reviewed_by`), the review it rests
  on (`evidence`) and the stage conditions that review covers (`conditions`:
  ambient, mounting, losses); a name beside a number is not a review (round
  14, point 6). A limit above the part's rated RMS current, or above the
  typical heat figure when no rating is on record, is set aside. Comparing
  the limit with a datasheet or typical figure is a plausibility check, not
  proof of a contradiction.
- **A gate-charge maximum bounds the stage only when its conditions cover
  it** (A-85): the gate voltage, drain voltage and drain current it was taken
  at must each be on record and at or above the stage's highest drive
  voltage, maximum input voltage and worst-case peak current. Otherwise Q-2
  is VERIFY and says which condition is missing or short. Two more things are
  needed for OK (round 14, A-92). The peak current the test current is
  compared with must itself be bounded: without a guaranteed frequency and an
  inductance bound over the current excursion it is an estimate, and a test
  current above an estimate establishes nothing. And three covered test
  conditions are not a guaranteed envelope: the **stage** must carry
  `intent.gate_charge_envelope`, a reviewed statement (`reviewed_by`,
  `evidence`) of what the maximum is guaranteed over, in numbers: `vgs_v`,
  `vds_v`, `id_a`, `tj_min_c`, `tj_max_c`. Each is compared with the stage,
  whose junction temperature range is declared in
  `intent.junction_temperature_c`. The statement belongs to the stage and not
  to the part record, so a stage that changes beyond the reviewed envelope
  loses the OK instead of reusing an approval given for other conditions
  (round 15, point 10). Without it Q-2 stays at VERIFY. The tool checks that
  the numbers cover the stage; that the envelope is true is the reviewer's
  statement.
- **Capacitor ripple is never called within limits** (A-62, A-68, A-74). The
  current in one capacitor of a parallel bank is not bounded by the total:
  between branches of opposite reactance a circulating current can exceed
  it. So the check returns CANNOT JUDGE when ratings are missing and VERIFY
  otherwise, stating how the total compares with the smallest rating as a
  nominal figure. The per-capacitor estimate (series R-C at the switching
  frequency, shared by complex admittance) is shown as an estimate.
- **Shunt heating** (A-69, A-75). Two cases are judged. At full load: RMS
  current at the largest ripple with the resistor at the top of its
  tolerance; above the rating is a FINDING, and if the load's peak is above
  the lowest current limit the summary says the point is not reachable. Held
  at the current limit: the RMS current cannot exceed the peak, and the peak
  is the threshold current plus what the inductor current gains during the
  comparator delay. That is a bound only with a maximum delay and a lower
  bound on inductance over the current excursion in the part records, the
  condition the saturation check uses; otherwise it is an estimate and the
  verdict is VERIFY. The bound holds when the delay covers the whole interval
  from the threshold being crossed to the switch turning off, the inductance
  bound covers that current excursion, and no more than the maximum input
  voltage is across the inductor; it bounds electrical power and is not a
  thermal qualification of the resistor (round 12, point 9). The power
  limit is a policy value in the stage description, a placeholder until a
  resistor derating policy with its temperature and mounting basis is given.
- **Saturation against the current limit** is never "within limits" on a
  margin: the part records must carry a guaranteed saturation current over
  temperature, a maximum comparator delay and a lower bound on inductance
  over the current excursion. With typical figures the verdict is VERIFY, or
  FINDING above the 30%-drop current.
- **Switching frequency** is VERIFY whether or not the intended value falls
  inside the estimate: an estimate cannot prove a mismatch either.
- **Each capacitor uses the limit for its own technology** (A-63), on the
  input and the output, against the highest set point the reference and
  divider tolerances allow.
- **Before a result may rely on a part record** it needs: exact part and
  package, datasheet revision and a digest of the document, the page, table
  or section of each value, units, whether each value is a minimum, typical
  or maximum, its test conditions and temperature range, who verified it and
  when, and a revision of the record itself. The shipped records carry the
  section and min/typ/max only; the rest is not built.
- **Outside the rule list.** It writes no findings to the register and does
  not affect a run's label. It supports one controller family (LM5148-Q1) and
  one topology (synchronous buck with a shunt). The stage description is
  written by hand from the netlist; it is not yet generated or cross-checked
  against the design file.

## Review round 14 findings, fixed in 1B-2026-11-30-d6

Round 14 was the first external review of the pin records, the three pin
rules and the layout-directive readers. Each finding was reproduced against
the round 14 snapshot before it was changed; tests are in class `Round14`.
Rows marked "own probe" are gaps of the same pattern that our own probes
found after the first fix.

| # | Defect | Fix |
| --- | --- | --- |
| A-86 | A draft record made its rule indeterminate, but each subject the rule examined still counted as passed, so a draft could close a finding in all three rules: by changing a limit, a role, or `must_connect` to `may_be_unused` | A subject passes only on an approved record matched to an established part. Otherwise it is left unjudged, which cannot close a finding. Failures on a draft are kept and carry their evidence status. Register tests run signed failure, then a draft "fix" (stays open), then a signed fix (closes), for each rule |
| A-87 | A record matched on the BOM's part number alone: a library parameter naming another part, and the same part number from another manufacturer, were ignored | Identity is every statement the inputs make, each with its source; one statement the record does not name means no match. Manufacturer is matched where stated. Missing evidence makes a provisional match, not an approved one |
| A-87, own probe | Only five fixed parameter names were read, so an alternate under `Manufacturer Part Number 2` was not seen | Part-number parameters are recognised by the shape of their name, with any number, each paired with the manufacturer parameter of the same number |
| A-88 | A limit written `max_volts` was accepted as a signed limit with no upper end, and the pin passed | Unknown keys are refused at every level; a limit states both ends, each a number or null |
| A-89 | An open-drain output was judged at the rail its pull-up goes to: a divider giving 0.36 V was reported as 36 V on a 6.5 V pin, and a pull-up not fitted still failed | A net's voltage comes only from its declaration. The pull-up case is a review lead with the resistor's fitting and what else is on the net; never a failure, never a pass |
| A-90 | A part missing from the EDIF pin list was passed over, and the rule passed | Missing, empty (own probe) or disputed pin lists are indeterminate |
| A-91 | The resistance reader took `10 K` as 10 kilohm and `4.7 M` as 4.7 megohm, though the value comparison treats a capital letter written apart as possibly a tolerance grade | `bom.read_quantity`: one reading of one quantity under the comparison's rules. `parse_resistance` uses it |
| A-92 | Q-2 was OK with the gate charge taken at 13 A against a 12.6 A peak that was itself an estimate | Q-2 needs the peak current bounded and a reviewed `guaranteed_envelope`; see the buck section |
| A-93 | A capacitor marked not fitted, with one pin open, was a Medium finding that "it does nothing" | Record-free cases are review leads with fitting by variant; a part no variant fits is not judged |
| A-94 | Any four-line block after the nets was read as a layout directive, including one holding node references | The text must be a layout rule: a name, then settings in square brackets. Anything else is refused. The EDIF `Rule` property is held to the same grammar. See `design_schema.md` |
| A-95 | A sign-off with no revision and `reviewed_on` "not-a-date" counted as signed | A sign-off is complete and well formed or the record is refused; a stale digest is a draft, tested separately |
| R-PIN-001 | A supply input marked must-not-connect on an undeclared net went indeterminate before the connection was examined; a ground pin off 0 V was a failure | Checks are independent; the contradictory record is refused; ground is a local reference and off 0 V is a lead |

Rulings applied: item f (A-91); point 6 (a reviewed limit states its evidence
and conditions); point 7 (no Q-2 OK without a guaranteed envelope); the
departures table for pin records (digest as an inventory check, fallback only
for absence, derived evidence names its source, inference is draft, the
sign-off is an attestation and never written by a tool or assistant).

Not done, and said so: the off state told apart from the operating state
(R-LIM-001 recommended minimum); limits in a shifted reference domain;
competing drivers and dividers are named in a lead, not solved; a recorded
decision on a review lead; the expected rail of a pin as design intent.

## Review round 15 findings, fixed in 1B-2026-11-30-d7

Each finding was reproduced against the round 15 snapshot before it was
changed; tests are in class `Round15`. Rows marked "own probe" are gaps of
the same pattern that our own probes found after the first fix.

| # | Defect | Fix |
| --- | --- | --- |
| A-96 | A pin on a net that held nothing else counted as connected, and closed a must-connect finding, on a draft record too | With a record, a pin alone on a net is open. A wired pin verifies `connected to another part` only |
| A-96, own probe | A pin whose net held only other pins of its own part counted as connected | Indeterminate when the pin must be connected |
| A-96 and A-100, own probe | A must-connect pin whose net held only parts that no build fits was verified as connected, and closed its finding | Connection is judged per build: a failure for a variant that fits the part and none of the others on its net, indeterminate where their fitting is unknown |
| A-97 | A signed limit of -0.3 to 30 V failed on 36 V; replacing it with -0.3 V to no upper end passed and closed the finding, because the remaining lower end verified a generic "absolute maximum" | A pass names each end of each limit with its value and reference pin; a finding closes only against that same aspect. A changed requirement needs a recorded determination. The same for must-connect against may-be-unused |
| A-98 | `Manufacturer = TI` beside `Mfr = OTHER` matched the TI record when listed in that order and not in the other | Every manufacturer parameter of a slot is a statement; two that differ leave the identity unresolved in either order |
| A-99 | A page of whitespace, a list or `false`, with an empty section, counted as a complete source location in a signed record | A location is a page number or non-blank text; another type refuses the record, a blank one makes it a draft |
| A-99, own probe | Sixty-four zeros counted as a document digest. The test fixture and the shipped example used exactly that | A digest of one repeated digit makes the record a draft |
| A-100 | A must-connect pin on a part of unknown fitting was a High failure whose message read "fitting unknown" | A finding needs a variant established to fit the part; otherwise indeterminate, saying why |
| A-100, own probe | R-PIN-001 and R-LIM-001 raised findings without looking at fitting at all | The same gate in all three rules; a part no variant fits is left unjudged |
| A-101 | A state-dependent supply pin tied to ground failed unconditionally; a supply failed against any ground-role pin of its part that shared its net | The check needs a must-connect pin with an always-applicable minimum above zero referred to one pin, and compares with that pin only |

Rulings applied: point 1 (left-unjudged subjects counted by reason in the
report, each still listed in the JSON); point 2 (connection closes without an
approved record only on a real connection); point 8 (an unseen directive
family is opaque, unverified metadata); point 10 (the gate-charge envelope is
bound to its stage); the report wording in the reviewer's section 8; and
the reviewer's section 12: "Closed this run" lists findings closed by a
draft rule apart from those closed by a frozen rule, and says the draft
closure is to be confirmed.

Not done, and said so: a recorded decision on a review lead (point 5); a
declared source that is not on its rail as a finding and not a refusal
(point 11), which waits for the contract on intent declarations; what a pin
must be connected to; states and reference domains beyond what a record's
limits already state.

