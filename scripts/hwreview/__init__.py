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
__version__ = "0.12.0"

#: Schema identifier every typed design file must declare.
SCHEMA_DESIGN = "hwreview.design/1"

#: Schema identifier of the findings register file.
SCHEMA_REGISTER = "hwreview.register/1"
