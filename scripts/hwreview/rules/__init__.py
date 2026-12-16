"""The frozen 1A rule list.

``RULES_1A`` is the executable rule list frozen at 1A kickoff (Astra round 2,
question 4). Adding, removing or changing a rule means a new ``RULESET_ID`` and
an entry in ``references/rules_1A.md``; the ruleset id and every rule version
are written into each run manifest.
"""

from __future__ import annotations

from .base import ReviewInputs, Rule, RuleEvaluation
from .bom_rules import DnpAgreement, FootprintAgreement, PartNumberPresent, QuantityMatches, RefdesAgreement, ValueAgreement
from .connectivity import SinglePinNets, UnconnectedPins, UndrivenInputs
from .naming import NearDuplicateNetNames, OneSidedPorts
from .pins import PinFunction, PinsOnNoNet, PinVoltageLimits
from .ratings import CapacitorVoltageDerating, I2cPullUps
from .validation import ParserConnectivityValidation
from .variants import DriverLostAfterDnp, OptionGroupFitting, SinglePinAfterDnp

#: Superseding baseline. r4: the first run on a real Altium export showed two false passes in the
#: value comparison (F-11, F-12). r5: fitting can be read from BOMs that list fitted parts only.
#: r6: review round 9 (A-53 to A-57 and two rulings). r7: review round 10 (A-64 to A-66 and
#: rulings 6 and 7). r8: review round 11 (A-71 to A-73). See references/rules_1A.md.
RULESET_ID = "1A-2026-11-30-r10"

RULES_1A: tuple[Rule, ...] = (
    ParserConnectivityValidation(),
    SinglePinNets(),
    UndrivenInputs(),
    UnconnectedPins(),
    NearDuplicateNetNames(),
    OneSidedPorts(),
    RefdesAgreement(),
    QuantityMatches(),
    ValueAgreement(),
    FootprintAgreement(),
    DnpAgreement(),
    PartNumberPresent(),
    SinglePinAfterDnp(),
    DriverLostAfterDnp(),
    OptionGroupFitting(),
)


#: First rules of the second layer: sizing and rating against declared operating conditions.
#: Draft, not yet reviewed externally. See references/rules_1B.md.
#: d5 adds the three rules that rest on reviewed pin records (rules/pins.py).
#: d6 revises those three after their first external review (round 14, A-86 to A-95).
#: d7 revises them again after round 15 (A-96 to A-101).
RULESET_1B_ID = "1B-2026-11-30-d7"

RULES_1B: tuple[Rule, ...] = (
    CapacitorVoltageDerating(),
    I2cPullUps(),
    PinFunction(),
    PinVoltageLimits(),
    PinsOnNoNet(),
)

#: Everything a run executes, and the identifier written into its manifest.
RULES: tuple[Rule, ...] = RULES_1A + RULES_1B
RULESET_RUN_ID = f"{RULESET_ID}+{RULESET_1B_ID}"


def rule_by_id(rule_id: str) -> Rule:
    for rule in RULES:
        if rule.rule_id == rule_id:
            return rule
    raise KeyError(rule_id)


__all__ = ["RULES", "RULES_1A", "RULES_1B", "RULESET_1B_ID", "RULESET_ID", "RULESET_RUN_ID", "ReviewInputs", "Rule",
           "RuleEvaluation", "rule_by_id"]
