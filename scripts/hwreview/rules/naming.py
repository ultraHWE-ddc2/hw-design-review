"""Net-name and hierarchy rules: R-NAME-001 and R-PORT-001."""

from __future__ import annotations

import re
from itertools import combinations

from ..capability import Capability
from ..design import Design, Net
from ..evidence import EvidenceKind
from ..outcomes import PAIR_SEPARATOR, Outcome, Severity
from .base import ReviewInputs, Rule, RuleEvaluation, netlist_evidence

_VOLTAGE = re.compile(r"(?<![A-Z0-9])(\d+)[.P](\d+)V(?![A-Z0-9])")


def split_net_name(net: Net, hierarchical: bool) -> tuple[str | None, str]:
    """Return (scope, leaf). Scope is the sheet path for local nets, None for global ones.

    Scope is read from the net's sheet, or from a '/sheet/name' path, only
    when the export carries hierarchy. Without it every net is treated as
    global and its whole name is the leaf (Astra round 3, judgment call 2).
    """
    name = net.name.strip()
    if not hierarchical:
        return None, name
    if net.sheet:
        leaf = name[len(net.sheet) :] if name.startswith(net.sheet) else name.rsplit("/", 1)[-1]
        return net.sheet, leaf
    if name.startswith("/") and "/" in name[1:]:
        cut = name.rfind("/")
        return name[: cut + 1], name[cut + 1 :]
    return None, name.lstrip("/")


def normalize_net_leaf(leaf: str) -> str:
    """Canonical form for near-duplicate comparison.

    Upper case; a leading '+' dropped (rail notation) but a leading '-' kept
    as NEG, so -5V and +5V stay distinct (Astra A-39); 3.3V, 3P3V and 3V3 all
    become 3V3; a trailing '+' or '-' kept as PLUS/MINUS so differential
    halves stay distinct; spaces, underscores, hyphens and dots removed.
    """
    s = leaf.strip().upper()
    if s.startswith("-"):
        s = "NEG" + s[1:]
    s = s.lstrip("+")
    s = re.sub(r"\+$", "PLUS", s)
    s = re.sub(r"-$", "MINUS", s)
    s = _VOLTAGE.sub(r"\1V\2", s)
    return re.sub(r"[\s_\-.]", "", s)


def _digit_inserted_mid(short: str, long: str) -> bool:
    """True when ``long`` is ``short`` with one standalone digit inserted mid-name.

    I2C_SDA / I2C1_SDA qualifies. Bus members do not: ADDR1 / ADDR11 and
    DATA1_N / DATA11_N only extend an existing number, which is how numbered
    buses are named. Every position the digit could have been inserted at is
    checked, because inserting '1' before a final '1' equals appending one.
    """
    if len(long) != len(short) + 1 or len(short) < 4:
        return False
    positions = [i for i in range(len(long)) if long[:i] + long[i + 1 :] == short]
    if not positions:
        return False
    for i in positions:
        if not long[i].isdigit() or i == len(long) - 1:
            return False
        if (i > 0 and long[i - 1].isdigit()) or (i + 1 < len(long) and long[i + 1].isdigit()):
            return False
    return True


class NearDuplicateNetNames(Rule):
    rule_id = "R-NAME-001"
    version = "1.2.0"
    title = "Near-duplicate net names"
    description = (
        "Two labels that should be one net but differ by a character silently create two nets. A match is a "
        "suspicion to check, not proof the nets must join. Identical names after normalization in the same "
        "scope are HIGH; a local net that shadows a global name is MEDIUM; names differing by one standalone "
        "digit inserted mid-name (I2C_SDA / I2C1_SDA) are LOW. Local nets on different sheets are not "
        "compared, and scope is used only when the export carries hierarchy. A pair in net_name_allowlist "
        "(with a reason and an approver) is exempted: listed in the report, never counted as passed."
    )
    severity = Severity.HIGH
    evidence_kinds = frozenset({EvidenceKind.NETLIST})
    config_keys = ("net_name_allowlist",)

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design, config = inputs.design, inputs.config
        hierarchical = design.capabilities.has(Capability.HIERARCHY)
        ev = RuleEvaluation()
        entries = []
        for name in sorted(design.nets):
            scope, leaf = split_net_name(design.nets[name], hierarchical)
            entries.append((name, scope, normalize_net_leaf(leaf)))
            ev.evaluated.add(f"net:{name}")

        by_key: dict[str, list[tuple[str, str | None]]] = {}
        for name, scope, key in entries:
            by_key.setdefault(key, []).append((name, scope))
        for key, group in sorted(by_key.items()):
            for (a, sa), (b, sb) in combinations(sorted(group), 2):
                if sa == sb:
                    self._flag(ev, design, a, b, Severity.HIGH, "same name after normalization, same scope", config)
                elif sa is None or sb is None:
                    self._flag(ev, design, a, b, Severity.MEDIUM, "a local net shadows a global net name", config)

        by_len: dict[int, list[tuple[str, str | None, str]]] = {}
        for entry in entries:
            by_len.setdefault(len(entry[2]), []).append(entry)
        for length, shorts in sorted(by_len.items()):
            for a, sa, ka in shorts:
                for b, sb, kb in by_len.get(length + 1, []):
                    if sa == sb and _digit_inserted_mid(ka, kb):
                        self._flag(ev, design, a, b, Severity.LOW, "names differ by one inserted digit", config)
        return ev

    def _flag(self, ev: RuleEvaluation, design: Design, a: str, b: str, severity: Severity, why: str, config) -> None:
        first, second = sorted((a, b))
        subject = f"netpair:{first}{PAIR_SEPARATOR}{second}"
        allowed = config.allowed_pair(a, b)
        if allowed is not None:
            # An exemption is not a pass: it is shown in the report and cannot close a finding.
            ev.exempt(subject, f"nets {first!r} and {second!r} ({why}) are exempted by net_name_allowlist: "
                               f"{allowed.reason} (approved by {allowed.approved_by})")
            return

        def members(net_name: str) -> list[str]:
            return sorted(n.label for n in design.nets[net_name].nodes)

        ev.fail(
            subject,
            f"nets {first!r} and {second!r} may be one net split in two ({why}); check whether they should join",
            severity,
            [
                netlist_evidence(design, f"net {first}", "nodes: " + ", ".join(members(first))),
                netlist_evidence(design, f"net {second}", "nodes: " + ", ".join(members(second))),
            ],
            {"why": why, first: members(first), second: members(second),
             "kinds": [design.nets[first].kind, design.nets[second].kind]},
        )


class OneSidedPorts(Rule):
    rule_id = "R-PORT-001"
    version = "1.1.0"
    title = "Ports that connect to nothing outside their sheet"
    description = (
        "A hierarchical port, off-sheet connector or global label whose net never leaves its own sheet is "
        "the usual sign of a broken connection between sheets."
    )
    severity = Severity.HIGH
    required_capabilities = frozenset({Capability.HIERARCHY})
    evidence_kinds = frozenset({EvidenceKind.NETLIST})

    def evaluate(self, inputs: ReviewInputs) -> RuleEvaluation:
        design = inputs.design
        ev = RuleEvaluation()
        if not design.ports:
            return ev.set_level(Outcome.NOT_APPLICABLE, "the design declares no ports")
        for port in sorted(design.ports, key=lambda p: (p.sheet, p.name, p.net)):
            subject = f"port:{port.sheet}{port.name}"
            net = design.nets[port.net]
            comp_sheets = [design.components[n.refdes].sheet for n in net.nodes]
            if any(s is None for s in comp_sheets):
                ev.indeterminate(
                    subject,
                    f"port {port.name} on {port.sheet}: some parts on net {port.net} have no sheet",
                    [netlist_evidence(design, f"net {port.net}", "component sheet not exported for every node")],
                )
                continue
            ev.evaluated.add(subject)
            other_ports = {p.sheet for p in design.ports if p.net == port.net and p is not port}
            reach = set(comp_sheets) | other_ports
            if reach - {port.sheet}:
                continue
            ev.fail(
                subject,
                f"{port.kind} port {port.name} on {port.sheet} connects to nothing outside its sheet",
                self.severity,
                [netlist_evidence(design, f"net {port.net}", f"all {len(net.nodes)} nodes are on {port.sheet}: "
                                  + ", ".join(sorted(n.label for n in net.nodes)))],
                {"net": port.net, "sheets": sorted(s for s in reach if s), "kind": port.kind,
                 "nodes": sorted(n.label for n in net.nodes)},
            )
        return ev

