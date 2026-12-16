"""hwreview: the deterministic foundation of the HW design review skill.

Increment 1A. The package turns a typed design file, one BOM per assembly
variant and an independent ECAD connectivity report into:

* check results, each with one of five outcomes (``outcomes.Outcome``);
* a findings register with an explicit lifecycle (``findings``);
* a run manifest that makes every run reproducible (``manifest``);
* a coverage report that says what this tool does not check (``coverage``).

Nothing in this package calls a language model. Every result is computed by
code from the inputs, so identical inputs give identical results.
"""

#: 0.3.0: review round 6 (A-48 to A-50); reports list declarations; manifests carry a code digest.
#: 0.2.0: finding fingerprints, the configuration schema and value parsing changed (ruleset 1A-2026-11-29).
#: 0.4.0: review round 7; the drive analysis assumes nothing (ruleset 1A-2026-11-29-r3).
#: 0.5.0: first real Altium export; reads Protel netlist 2.0 (pin names and types) and XLSX BOMs. Rules unchanged.
#: 0.6.0: reads an Altium EDIF-for-PCB netlist as the independent connectivity report; numbers written
#: without a unit compare exactly and a leading zero makes a value text (ruleset 1A-2026-11-30-r4).
#: 0.7.0: fitting read from a pair of BOMs under a declaration, and Altium's "Standard (No BOM)" kind read
#: as not fitted under a parse-time declaration (ruleset 1A-2026-11-30-r5).
#: 0.8.0: second layer (ratings against declared operating conditions: R-DER-001, R-I2C-001, ruleset
#: 1B-2026-11-30-d1), part parameters kept in the design file, and a trial third layer (calc-buck, parts library).
#: 0.9.0: review round 9 (A-53 to A-63): exact values and identifier comparison, unlisted parts have unknown
#: fitting, EDIF design root resolved, driver supply completeness, parameter conflicts kept, finite numbers
#: only, I2C topology bounds, buck verdict corrections (rulesets 1A-2026-11-30-r6, 1B-2026-11-30-d2).
#: 0.10.0: review round 10 (A-64 to A-70): declared value quantities, unconnected supply candidates, one
#: definition of the EDIF sheet cell, no electrical I2C verdict through series resistance, ripple judged without
#: a sharing model, shunt heating bound, finite parsed ratings, outcome by layer (1A-2026-11-30-r7, 1B d3).
#: 0.11.0: review round 11 (A-71 to A-76): numeric classes keep case and refuse unread values, a part is not
#: powered from its own output, one EDIF net per identifier, and buck verdicts carry the quality of their
#: bounds (ruleset 1A-2026-11-30-r8; the 1B rules are unchanged).
#: 0.12.0: review round 12 (A-77 to A-81) and our own probes of the same patterns: text that may change a
#: value leaves the comparison undecided, a letter that may be a tolerance grade is read both ways, EDIF
#: structure is stated once, a property stated twice with two values is disputed, and a buck bound is used
#: in the arithmetic it governs and set aside when it contradicts its record (ruleset 1A-2026-11-30-r9; the
#: 1B rules are unchanged).
#: 0.13.0: review round 13 (A-82 to A-85) and the three items the reviewer said to build now: the value of a
#: numeric part is a grammar and any other text is unconsumed unless declared descriptive; a grade letter that
#: is also a multiplier is read independently on each side; one EDIF property identifier per display name; a
#: Not Fitted row may carry quantity 0; a resistance without a unit is read on a resistor; the report groups
#: findings by what they are about; an inductor's thermal conclusion needs a limit reviewed for the
#: application, and a gate-charge bound needs its gate voltage, drain voltage and drain current to cover the
#: stage (rulesets 1A-2026-11-30-r10 and 1B-2026-11-30-d4).
#: 0.14.0: reviewed pin records (pinrecords.py) and three draft rules that rest on them: R-PIN-001 (pin
#: function), R-LIM-001 (pin voltage limits against declared rails) and R-CONN-004 (pins on no net); and
#: readers that accept layout directives on a net in raw exports. Draft ruleset 1B-2026-11-30-d5; the frozen
#: rules are unchanged (1A-2026-11-30-r10).
#: 0.15.0: review round 14 (A-86 to A-95), the first external review of the pin records and pin rules. A
#: subject passes only on an approved record matched to an established part, so a draft cannot close a
#: finding; a record is matched on every statement of the part's identity; every key of a record is
#: checked and a sign-off is well formed or refused; observations that contradict no requirement are review
#: leads, not findings; a resistance is read under the value comparison's ambiguity rules; a gate-charge
#: bound needs a bounded current and a reviewed envelope; only a layout rule is read as a layout directive;
#: the report puts High findings first and says what stands behind each. Draft ruleset 1B-2026-11-30-d6;
#: the frozen rules are unchanged (1A-2026-11-30-r10).
#: 0.16.0: review round 15 (A-96 to A-101). A finding is closed only against the requirement it was raised
#: on: a pass names the limit it compared, and a pin counts as connected only when a pin of another part is
#: on its net. A build finding needs a variant established to fit the part. A supply input is judged against
#: the reference pin and the always-applicable minimum its record states. Differing manufacturer parameters
#: leave an identity unresolved; a blank evidence location or a placeholder digest is not evidence. The report
#: separates what a run raised from what the register holds. Draft ruleset 1B-2026-11-30-d7; the frozen rules
#: are unchanged (1A-2026-11-30-r10).
__version__ = "0.16.0"

#: Schema identifier every typed design file must declare.
SCHEMA_DESIGN = "hwreview.design/1"

#: Schema identifier of the findings register file.
SCHEMA_REGISTER = "hwreview.register/1"
