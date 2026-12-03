# hw-design-review

A Claude skill that runs a pre-layout review of a schematic netlist and BOM
and manages its findings. Three layers in one tool: consistency rules
(connectivity, net naming, netlist-to-BOM agreement, DNP and assembly
variants, option groups), ratings against declared operating conditions
(capacitor voltage derating, I2C pull-ups), and design calculations from a
parts library (buck converter stage sizing). Findings lead; confirmations
follow. Python standard library only.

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
