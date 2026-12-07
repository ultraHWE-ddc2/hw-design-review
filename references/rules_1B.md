# 1B rule list (draft) and the three layers

Draft `1B-2026-11-30-d5`, revised after review rounds 9, 10 and 13 (A-57 to A-63, A-67 to A-70, and the reviewer's item f on R-I2C-001). d5 adds three rules that rest on reviewed pin records (R-PIN-001, R-LIM-001, R-CONN-004), built after two real boards showed that the errors that mattered were pin-function and pin-limit errors. Those three have not been reviewed externally. Not frozen. Rounds 11 to 13 also changed the buck trial (A-74 to A-76, A-79 to A-81, A-84, A-85). A run
executes the frozen 1A rules and these rules together; its manifest records
the identifier `<1A ruleset>+<1B ruleset>` and every rule version.

## The three layers

| Layer | Question | Where it lives | State |
| --- | --- | --- | --- |
| 1. Consistency | Do the netlist, the BOMs and the variants agree, and is anything unconnected or undriven? | `rules_1A.md`, rules R-VAL, R-CONN, R-NAME, R-PORT, R-BOM, R-VAR | Frozen baseline, under external review |
| 2. Ratings and pin checks | Is each part within its rating where it sits, and is each pin on a net its datasheet allows, given what the engineer declares and what the pin records state? | This file, rules R-DER, R-I2C, R-PIN, R-LIM, R-CONN-004 | Draft |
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
| R-PIN-001 | 0.1.0 | For every part with a pin record: a supply input on a net declared at 0 V, a ground pin on a net declared above 0 V, and a pin that must not be connected sharing a net, are High failures. Two different terminals of one discrete part on one net are a Low review lead | none | design, pin records; supply_nets, rail_voltages | High | No pin records given; a supply input or ground pin on a net that is not declared either way; any draft record used |
| R-LIM-001 | 0.1.0 | For every pin with a continuous limit in its record: the declared range of its net against the limit. Beyond an absolute maximum: High. Above a recommended range: Medium. An open-drain output on an undeclared net is judged at the rail its pull-up goes to | none | design, pin records; rail_voltages, resistor_prefixes | High | No pin records given; rail_voltages not declared; a limit that applies only in a state, or is referred to a pin not on a 0 V net; a pin on a net of undeclared voltage (the net is reported); any draft record used |
| R-CONN-004 | 0.2.0 | Every pin on no net, from the complete pin list in the EDIF export. With a record: a pin that must be connected is a High failure; a pin that may be unused, has no internal connection or must not be connected is in order. Without a record, two cases are Medium failures on the netlist alone: a part with no pin on any net, and a two-pin part that is not a connector with one pin on no net | none | design, EDIF connectivity report, pin records; ignore_unconnected_prefixes, connector_prefixes | High | The connectivity report is not an EDIF export; any other part with a pin on no net and no record (one line per part, naming the pins); a state-dependent pin; any draft record used |

### Pin records

A netlist says which pin is on which net, not what the pin is. A pin record is
an engineer's reviewed statement, from the datasheet, of each pin's role,
whether it must be connected, and the voltages it tolerates. One JSON file per
library part, schema `hwreview.pinrecord/1`, in a directory given with
`--pin-records`. Example: `references/examples/pin_record_example.json`.

- **Identity.** `library_name`, `library_reference`, `footprint`, and
  `pin_numbers_digest`: the SHA-256 of the part's pin numbers, one per line,
  in natural order. The digest detects a record applied to a symbol with other
  pins. It covers numbers, not names, because the exports give no name for a
  pin on no net. It does not detect a changed function or limit.
- **Applicability.** `applies_to` lists manufacturer, part number and package.
  A record applies to a design part only when library name, library
  reference, footprint and pin numbers all match and every part number the
  design gives for the part is listed. The part number comes from the BOMs
  that list the part; failing that from its library parameters; failing that
  from its value field, on a part class that is not declared numeric. No
  match means no record: the part is as it was, and is counted as not covered.
  Two records that match one part match neither.
- **Each pin** has a `role` (`supply_input`, `supply_output`, `ground`,
  `signal_input`, `signal_output`, `open_drain_output`, `bidirectional`,
  `analog`, `passive`, `no_internal_connection`), a `connection`
  (`must_connect`, `may_be_unused`, `must_not_connect`, or `state_dependent`
  with its condition), optionally `needs_external_source` (false for a pin the
  part drives itself, such as a timing pin), optionally a `terminal` for a
  discrete part, and `limits`.
- **A limit** has a `kind` (`absolute_maximum` or `recommended`), `min_v` and
  `max_v`, the `reference` pin it is measured against, `applies_when`
  (`always`, or a state in words) and a `duration` (`continuous` or
  `transient`).
- **Evidence** per pin: the document, its revision, and where; `basis` is
  `quoted` or `derived`, and a derived entry gives its reasoning.
- **A record must list every pin.** One that does not is refused, and one bad
  record in the directory refuses the run.
- **Sign-off.** `reviewed_by`, `reviewed_on`, a revision, and the SHA-256 of
  the record without the sign-off block. A record with no sign-off, or changed
  after it was signed, is a draft. A rule that used a draft record cannot
  pass: its findings stand, its outcome is at best indeterminate, and the
  report names the draft. The sign-off is a statement by a named engineer, of
  the same standing as `declared_by` in the configuration; it is not a
  cryptographic signature.
- **Every finding cites the record:** the datasheet location, and the record's
  file, digest and status. The digest is in the finding's fingerprint, so a
  changed record voids an accepted decision that rested on it.
- **Not built:** supply dependencies of outputs; family templates; records
  feeding the drive analysis of R-CONN-002 (R-PIN-001 only notes where the
  library's pin type and the record disagree).

### R-PIN-001 in detail

- A requirement is checked only against a declaration. A net that is not
  declared either way contradicts nothing: a supply input on such a net is
  indeterminate, with the declaration that would settle it, not a failure.
  (On the first real board that case was a supply pin behind a filter.)
- It does not judge whether the circuit does what was intended, never infers
  a function from a net name, and never calls a transistor or diode reversed.
  Two terminals of one part on one net are reported as a review lead, at Low
  severity, with the words "this can be deliberate".
- A pin on no net is left to R-CONN-004.
- Where the library types a pin as an input and the record says the part
  drives it itself, the rule notes that a "no source" finding from R-CONN-002
  on that net may be a false alarm. R-CONN-002 itself is unchanged.

### R-LIM-001 in detail

- **Direct case.** The pin's net has a declared range. Above the limit's
  maximum, or for an absolute maximum below its minimum, is a failure.
- **The lower end of a recommended range is not judged.** It is where the
  part starts to work, not a stress limit, and a rail that can be off does not
  violate it.
- **One finding per pin and direction.** A pin beyond its absolute maximum is
  not reported again against the recommended range.
- **Pulled-up case.** An `open_drain_output` on a net with no declared voltage
  that reaches a declared rail through a two-pin resistor is judged at that
  rail's maximum, because that is where it sits when released. Fitting by
  variant is not considered (only a part the schematic marks not fitted is
  left out), and other drivers on the net are not examined.
- **Not judged:** transients, sequencing, the unpowered state, a limit that
  applies only in a state, a limit referred to a pin that is not on a 0 V
  net.

### R-CONN-004 in detail

- The pin list comes from the EDIF export's library cells, which list every
  pin of every part. A CSV connectivity report cannot support the rule.
- **Two cases need no record and no pin type**, and are Medium failures. A
  part with no pin on any net is not connected to anything. A two-pin part
  that is not a connector, with one pin on no net, does nothing with one
  terminal open, whatever it is. On the second real board these were an LED
  placed and never wired, and a capacitor with one pin open. A part that is
  on no net by design (a jumper shunt) belongs in
  `ignore_unconnected_prefixes`. Where a record exists it decides instead.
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
  application, `intent.inductor_rms_limit_a` with `reviewed_by`, whose value
  is the one compared. A limit above the part's rated RMS current, or above
  the typical heat figure when no rating is on record, is set aside.
- **A gate-charge maximum bounds the stage only when its conditions cover
  it** (A-85): the gate voltage, drain voltage and drain current it was taken
  at must each be on record and at or above the stage's highest drive
  voltage, maximum input voltage and worst-case peak current. Otherwise Q-2
  is VERIFY and says which condition is missing or short. How gate charge
  changes with temperature is not on record and not judged.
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
