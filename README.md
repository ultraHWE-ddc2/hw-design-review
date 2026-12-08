# hw-design-review

A Claude skill that runs a pre-layout review of a schematic netlist and BOM
and manages its findings. Three layers in one tool: consistency rules
(connectivity, net naming, netlist-to-BOM agreement, DNP and assembly
variants, option groups), draft rules for ratings against declared operating
conditions and for pin checks from reviewed pin records (capacitor voltage
derating, I2C pull-ups, pin-record contradictions, pin voltage limits, pins
on no net), and design calculations from a parts library (buck converter
stage sizing). Findings lead; confirmations follow. Python standard library
only.

Status: a pilot under external review. The consistency rules are a frozen
baseline; the draft rules and the calculations are exploratory, and a result
that rests on an unsigned pin record is never a pass. `SKILL.md` says what
each layer may and may not claim.

The contract is in [`SKILL.md`](SKILL.md). Start there.

## Install (Claude Code)

```bash
git clone https://github.com/ultraHWE-ddc2/hw-design-review.git "$HOME/.claude/skills/hw-design-review"
```

PowerShell: same command with `"$env:USERPROFILE\.claude\skills\hw-design-review"` as the path.

Update later with `git -C "$HOME/.claude/skills/hw-design-review" pull`.

## Tests

```bash
python -I scripts/tests/run_tests.py
```

## Related

[`hw-ds-authoring`](https://github.com/ultraHWE-ddc2/hw-ds-authoring) — the
Hardware Design Specification skill; its DS is one source of design intent
for this review.
