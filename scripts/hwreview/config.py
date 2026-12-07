"""Review configuration.

The configuration holds the design facts a deterministic rule cannot infer.
Each is an explicit engineering declaration, recorded (by hash) in every run
manifest and in the fingerprint of every finding that depends on it:

* ``supply_nets``: the approved supply and ground rails, each with how it is
  powered (review round 5, A-45): either the parts that source it,
  ``{"net": "+3V3", "sources": ["U1"], "reason": ...}``, or an external supply,
  ``{"net": "VIN", "external": true, "reason": ...}``, optionally limited to
  some variants (``"variants": ["BASE"]``). A rail is available in a variant
  only while one of its sources is fitted *and that source's own input rails
  are available*. Input rails are read from the source part's power pins, or
  stated with ``"supplied_from": [rails]``. A source must have a pin on the
  rail. A supply *load* (power pin) is never a source.
* ``declared_sources``: tagged, reasoned declarations that a pin or net is
  actively driven, ``{"kind": "pin", "refdes": "J1", "pin": "3", "reason": ...}``
  or ``{"kind": "net", "net": "EXT.SIG", "reason": ...}``, with optional
  ``"depends_on": [parts]`` naming assembled parts the drive relies on, so a
  declaration never erases a fitting dependency (round 5, point 5).
* which reference-designator prefixes mean resistors or connectors;
* ``net_name_allowlist``: near-duplicate net names that are distinct on
  purpose, ``{"nets": [A, B], "reason": ..., "approved_by": NAME}``. An
  exemption is an invisible waiver unless it is named and shown, so each one
  needs a reason and an approver and is listed in every report;
* option groups, for example two 0-ohm links where exactly one is fitted;
* parts whose value is legitimately absent (``no_value_prefixes``);
* ``passive_value_prefixes``: the parts whose value is a number that may use
  a letter as the decimal point (4k7, 4n7). On every other part such a token
  is a part name ("4N25") and is compared as text;
* where fitting is decided (``schematic_dnp_authority``).

Option groups are tri-state: absent means "not declared" (R-VAR-003 is
indeterminate); an empty list means "this design has none". Every target a
declaration names must exist; ``validate_against_design`` refuses anything else.
``references/default_config.json`` is a starting point.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from .jsonio import loads as strict_loads
from typing import Any, Iterable, Mapping

OPTION_RULES = frozenset({"exactly_one", "at_most_one"})
DNP_AUTHORITIES = frozenset({"schematic", "variants_only"})
RETIRED_KEYS = {
    "external_sources": "external_sources was replaced by declared_sources: tagged entries with a reason, for "
                        'example {"kind": "pin", "refdes": "J1", "pin": "3", "reason": "UART RX from host"}',
}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class OptionGroup:
    name: str
    members: tuple[str, ...]
    rule: str  # "exactly_one" | "at_most_one"


@dataclass(frozen=True)
class AllowedPair:
    """Two net names declared distinct on purpose (an exemption from R-NAME-001)."""

    nets: frozenset[str]
    reason: str
    approved_by: str

    def to_dict(self) -> dict[str, Any]:
        return {"nets": sorted(self.nets), "reason": self.reason, "approved_by": self.approved_by}


@dataclass(frozen=True)
class SupplyNet:
    """A declared rail and how it is powered."""

    net: str
    reason: str
    sources: tuple[str, ...] = ()  # parts whose fitting the rail depends on
    external: bool = False  # supplied from off the board
    variants: tuple[str, ...] | None = None  # external supply only in these variants; None = all
    #: Rails the sources need in order to deliver this one. None = read them from each source
    #: part's power pins; an explicit list (possibly empty) overrides that.
    supplied_from: tuple[str, ...] | None = None

    def available_in(self, variant: str | None) -> bool:
        return variant is None or self.variants is None or variant in self.variants

    def to_dict(self) -> dict[str, Any]:
        return {"net": self.net, "reason": self.reason, "sources": list(self.sources), "external": self.external,
                "variants": None if self.variants is None else list(self.variants),
                "supplied_from": None if self.supplied_from is None else list(self.supplied_from)}


@dataclass(frozen=True)
class DeclaredSource:
    kind: str  # "pin" | "net"
    reason: str
    net: str | None = None
    refdes: str | None = None
    pin: str | None = None
    depends_on: tuple[str, ...] = ()  # assembled parts the declared drive relies on

    @property
    def label(self) -> str:
        return f"{self.refdes}.{self.pin}" if self.kind == "pin" else f"net {self.net}"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind, "reason": self.reason, "depends_on": list(self.depends_on)}
        if self.kind == "pin":
            data.update(refdes=self.refdes, pin=self.pin)
        else:
            data["net"] = self.net
        return data


#: Units a value can be declared in, as the value parser names them.
VALUE_UNIT_NAMES = frozenset({"ohm", "F", "H", "V", "A", "W", "Hz"})
DEFAULT_VALUE_UNITS = {"R": "ohm", "RN": "ohm", "RA": "ohm", "RP": "ohm", "C": "F", "L": "H"}


@dataclass(frozen=True)
class RailVoltage:
    net: str
    min_v: float
    max_v: float
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"net": self.net, "min_v": self.min_v, "max_v": self.max_v, "note": self.note}


@dataclass(frozen=True)
class RailVoltages:
    """The lowest and highest voltage each listed net can reach, stated by the engineer."""

    declared_by: str
    rails: tuple[RailVoltage, ...]

    @property
    def by_net(self) -> dict[str, RailVoltage]:
        return {r.net: r for r in self.rails}

    def to_dict(self) -> dict[str, Any]:
        return {"declared_by": self.declared_by, "rails": [r.to_dict() for r in sorted(self.rails, key=lambda r: r.net)]}


@dataclass(frozen=True)
class DeratingPolicy:
    """The limits ratings are compared with. ``reference`` names the approved policy document."""

    declared_by: str
    reference: str
    capacitor_voltage_ratio_max: float

    def to_dict(self) -> dict[str, Any]:
        return {"declared_by": self.declared_by, "reference": self.reference,
                "capacitor_voltage_ratio_max": self.capacitor_voltage_ratio_max}


I2C_MODE_NAMES = ("standard", "fast", "fast_plus")


@dataclass(frozen=True)
class I2cBus:
    """One I2C bus: every net of each line (series resistors split a line into several nets)."""

    name: str
    scl: tuple[str, ...]
    sda: tuple[str, ...]
    mode: str
    capacitance_pf: float | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "scl": list(self.scl), "sda": list(self.sda), "mode": self.mode,
                "capacitance_pf": self.capacitance_pf, "note": self.note}


@dataclass(frozen=True)
class FittingFromBoms:
    """Declaration that BOMs list fitted parts only, so fitting is read by comparing them.

    ``full_bom`` names the BOM of the design with no variation applied. A part
    on it and absent from another BOM is not fitted in that variant.
    """

    full_bom: str
    declared_by: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {"full_bom": self.full_bom, "declared_by": self.declared_by, "reason": self.reason}


@dataclass(frozen=True)
class ReviewConfig:
    resistor_prefixes: frozenset[str] = frozenset({"R", "RN", "RA", "RP"})
    connector_prefixes: frozenset[str] = frozenset({"J", "P", "CN", "X"})
    non_bom_prefixes: frozenset[str] = frozenset({"FID", "LOGO", "MH", "H"})
    ignore_unconnected_prefixes: frozenset[str] = frozenset({"MH", "H", "FID"})
    no_value_prefixes: frozenset[str] = frozenset()
    passive_value_prefixes: frozenset[str] = frozenset({"R", "RN", "RA", "RP", "C", "L"})
    capacitor_prefixes: frozenset[str] = frozenset({"C"})
    #: The physical quantity of the value of each numeric part class, by prefix. An omitted unit
    #: is read as this one, and an explicit unit of another dimension is a mismatch (A-64).
    value_units: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_VALUE_UNITS))
    #: Texts the engineer declares as descriptive in the value field of a numeric part (a package
    #: code such as "0402", a mark such as "AEC-Q200"), casefolded. Any other text after a value
    #: leaves the value comparison undecided (A-82).
    value_metadata_tokens: frozenset[str] = frozenset()
    #: Parts that can never source a signal. A passive pin of any other part gives no direction
    #: and may drive; it cannot prove "no source".
    non_driving_prefixes: frozenset[str] = frozenset({"C", "TP"})
    supply_nets: tuple[SupplyNet, ...] = ()
    declared_sources: tuple[DeclaredSource, ...] = ()
    net_name_allowlist: tuple[AllowedPair, ...] = ()
    option_groups: tuple[OptionGroup, ...] | None = None
    dnp_in_value: bool = False
    schematic_dnp_variant: str | None = None
    schematic_dnp_authority: str = "schematic"
    schematic_dnp_authority_approved_by: str | None = None
    fitting_from_boms: FittingFromBoms | None = None
    rail_voltages: RailVoltages | None = None
    derating_policy: DeratingPolicy | None = None
    i2c_buses: tuple[I2cBus, ...] | None = None  # None: not declared; (): declared as none
    i2c_buses_declared_by: str | None = None
    report_ignore_net_regex: str = r"^(unconnected|n/?c)([-_(]|$)"
    bom_columns: Mapping[str, str] = field(default_factory=dict)
    source: str = "built-in defaults"

    @property
    def supply_by_net(self) -> dict[str, SupplyNet]:
        return {s.net: s for s in self.supply_nets}

    def allowed_pair(self, a: str, b: str) -> AllowedPair | None:
        wanted = frozenset({a, b})
        return next((p for p in self.net_name_allowlist if p.nets == wanted), None)

    def to_canonical_dict(self) -> dict[str, Any]:
        """A stable, sorted representation used for hashing and reporting."""
        return {
            "resistor_prefixes": sorted(self.resistor_prefixes),
            "connector_prefixes": sorted(self.connector_prefixes),
            "non_bom_prefixes": sorted(self.non_bom_prefixes),
            "ignore_unconnected_prefixes": sorted(self.ignore_unconnected_prefixes),
            "no_value_prefixes": sorted(self.no_value_prefixes),
            "passive_value_prefixes": sorted(self.passive_value_prefixes),
            "capacitor_prefixes": sorted(self.capacitor_prefixes),
            "value_units": dict(sorted(self.value_units.items())),
            "value_metadata_tokens": sorted(self.value_metadata_tokens),
            "non_driving_prefixes": sorted(self.non_driving_prefixes),
            "supply_nets": sorted((s.to_dict() for s in self.supply_nets), key=lambda d: d["net"]),
            "declared_sources": sorted((s.to_dict() for s in self.declared_sources),
                                       key=lambda d: json.dumps(d, sort_keys=True)),
            "net_name_allowlist": sorted((p.to_dict() for p in self.net_name_allowlist), key=lambda d: d["nets"]),
            "option_groups": None
            if self.option_groups is None
            else [
                {"name": g.name, "members": list(g.members), "rule": g.rule}
                for g in sorted(self.option_groups, key=lambda g: g.name)
            ],
            "dnp_in_value": self.dnp_in_value,
            "schematic_dnp_variant": self.schematic_dnp_variant,
            "schematic_dnp_authority": self.schematic_dnp_authority,
            "schematic_dnp_authority_approved_by": self.schematic_dnp_authority_approved_by,
            "fitting_from_boms": self.fitting_from_boms.to_dict() if self.fitting_from_boms else None,
            "rail_voltages": self.rail_voltages.to_dict() if self.rail_voltages else None,
            "derating_policy": self.derating_policy.to_dict() if self.derating_policy else None,
            "i2c_buses": None if self.i2c_buses is None
            else {"declared_by": self.i2c_buses_declared_by,
                  "buses": [b.to_dict() for b in sorted(self.i2c_buses, key=lambda b: b.name)]},
            "report_ignore_net_regex": self.report_ignore_net_regex,
            "bom_columns": dict(sorted(self.bom_columns.items())),
        }

    def sha256(self) -> str:
        return _digest(self.to_canonical_dict())

    def digest_of(self, keys: Iterable[str]) -> str:
        """Hash of the configuration values one rule depends on (for finding fingerprints)."""
        full = self.to_canonical_dict()
        return _digest({k: full[k] for k in sorted(keys)})


def _digest(data: Any) -> str:
    text = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


#: Text written only with what a value is written with: digits, signs, multipliers, prefixes, units.
_NOTATION_ONLY = re.compile(r"^[\d.,+\-*/xX\u00d7\u00f7():@%eEpnu\u00b5\u03bcmkKMGPNURr\u03a9\u2126OoHhSsZzFfVvAaWw]+$")
#: A group of four or more digits: what a package code looks like. The one notation-only text
#: an engineer may declare as descriptive.
_DIGIT_GROUP = re.compile(r"^\d{4,}$")

_KNOWN_KEYS = {
    "resistor_prefixes",
    "connector_prefixes",
    "non_bom_prefixes",
    "ignore_unconnected_prefixes",
    "no_value_prefixes",
    "passive_value_prefixes",
    "capacitor_prefixes",
    "value_units",
    "value_metadata_tokens",
    "non_driving_prefixes",
    "rail_voltages",
    "derating_policy",
    "i2c_buses",
    "supply_nets",
    "declared_sources",
    "net_name_allowlist",
    "option_groups",
    "dnp_in_value",
    "schematic_dnp_variant",
    "schematic_dnp_authority",
    "schematic_dnp_authority_approved_by",
    "fitting_from_boms",
    "report_ignore_net_regex",
    "bom_columns",
    "_comment",
}


def load_config(path: str | Path | None) -> ReviewConfig:
    """Load a review configuration; ``None`` gives the built-in defaults."""
    if path is None:
        return ReviewConfig()
    try:
        data = strict_loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as exc:  # includes json.JSONDecodeError and non-finite numbers
        raise ConfigError(f"{path}: not valid JSON: {exc}") from exc
    return config_from_dict(data, source=str(path))


def config_from_dict(data: Any, source: str = "inline") -> ReviewConfig:
    if not isinstance(data, dict):
        raise ConfigError("configuration must be a JSON object")
    for key, message in RETIRED_KEYS.items():  # before the generic check, so the pointer is reachable (A-47)
        if key in data:
            raise ConfigError(message)
    unknown = set(data) - _KNOWN_KEYS
    if unknown:
        raise ConfigError(f"unknown configuration keys: {sorted(unknown)}")
    kwargs: dict[str, Any] = {"source": source}
    for key in ("resistor_prefixes", "connector_prefixes", "non_bom_prefixes", "ignore_unconnected_prefixes",
                "no_value_prefixes", "passive_value_prefixes", "capacitor_prefixes", "non_driving_prefixes"):
        if key in data:
            kwargs[key] = frozenset(_str_list(data[key], key, upper=True))
    if "value_metadata_tokens" in data:
        tokens = _str_list(data["value_metadata_tokens"], "value_metadata_tokens")
        if any(" " in t or "\t" in t for t in tokens):
            raise ConfigError("value_metadata_tokens must be single words: a value field is read word by word")
        numeric = [t for t in tokens if _NOTATION_ONLY.fullmatch(t) and not _DIGIT_GROUP.fullmatch(t)]
        if numeric:
            # A declaration must not be a way to hide what the notation means: "5", "k5", "5k",
            # "x2", "2Ohm" or a bare prefix or unit can each change the value they follow.
            raise ConfigError(f"value_metadata_tokens cannot hold text written only with the characters of a number, "
                              f"multiplier, prefix or unit ({', '.join(numeric)}); only a group of four or more digits, "
                              "such as a package code, may be declared from that set")
        kwargs["value_metadata_tokens"] = frozenset(t.casefold() for t in tokens)
    if "supply_nets" in data:
        kwargs["supply_nets"] = _supply_nets(data["supply_nets"])
    if "declared_sources" in data:
        kwargs["declared_sources"] = _declared_sources(data["declared_sources"])
    if "net_name_allowlist" in data:
        kwargs["net_name_allowlist"] = _allowlist(data["net_name_allowlist"])
    if "option_groups" in data:
        kwargs["option_groups"] = _option_groups(data["option_groups"])
    if "dnp_in_value" in data:
        if not isinstance(data["dnp_in_value"], bool):
            raise ConfigError("dnp_in_value must be true or false")
        kwargs["dnp_in_value"] = data["dnp_in_value"]
    for key in ("schematic_dnp_variant", "schematic_dnp_authority_approved_by"):
        if key in data:
            value = data[key]
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ConfigError(f"{key} must be a non-empty string or null")
            kwargs[key] = value.strip() if isinstance(value, str) else None
    if "schematic_dnp_authority" in data:
        value = data["schematic_dnp_authority"]
        if value not in DNP_AUTHORITIES:
            raise ConfigError(f"schematic_dnp_authority must be one of {sorted(DNP_AUTHORITIES)}")
        kwargs["schematic_dnp_authority"] = value
    if kwargs.get("schematic_dnp_authority") == "variants_only" and not kwargs.get("schematic_dnp_authority_approved_by"):
        raise ConfigError("schematic_dnp_authority 'variants_only' needs schematic_dnp_authority_approved_by (a name)")
    if "value_units" in data:
        units = data["value_units"]
        if not isinstance(units, dict) or not all(isinstance(k, str) and k.strip() and v in VALUE_UNIT_NAMES
                                                  for k, v in units.items()):
            raise ConfigError(f"value_units must map a designator prefix to one of {sorted(VALUE_UNIT_NAMES)}")
        kwargs["value_units"] = {k.strip().upper(): v for k, v in units.items()}
    if data.get("rail_voltages") is not None:
        kwargs["rail_voltages"] = _rail_voltages(data["rail_voltages"])
    if data.get("derating_policy") is not None:
        kwargs["derating_policy"] = _derating_policy(data["derating_policy"])
    if data.get("i2c_buses") is not None:
        kwargs["i2c_buses_declared_by"], kwargs["i2c_buses"] = _i2c_buses(data["i2c_buses"])
    if data.get("fitting_from_boms") is not None:
        entry = data["fitting_from_boms"]
        if not isinstance(entry, dict) or set(entry) - {"full_bom", "declared_by", "reason"}:
            raise ConfigError("fitting_from_boms must be an object with full_bom, declared_by and reason")
        fields = {}
        for key in ("full_bom", "declared_by", "reason"):
            value = entry.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ConfigError(f"fitting_from_boms.{key} is required (a non-empty string)")
            fields[key] = value.strip()
        kwargs["fitting_from_boms"] = FittingFromBoms(**fields)
    if "report_ignore_net_regex" in data:
        value = data["report_ignore_net_regex"]
        if not isinstance(value, str):
            raise ConfigError("report_ignore_net_regex must be a string")
        try:
            re.compile(value)
        except re.error as exc:
            raise ConfigError(f"report_ignore_net_regex is not a valid regex: {exc}") from exc
        kwargs["report_ignore_net_regex"] = value
    if "bom_columns" in data:
        cols = data["bom_columns"]
        if not isinstance(cols, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in cols.items()):
            raise ConfigError("bom_columns must map field names to header text")
        kwargs["bom_columns"] = dict(cols)
    return ReviewConfig(**kwargs)


def _reason(entry: dict, where: str) -> str:
    reason = entry.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ConfigError(f"{where}: a reason is required")
    return reason.strip()


def _allowlist(value: Any) -> tuple[AllowedPair, ...]:
    if not isinstance(value, list):
        raise ConfigError("net_name_allowlist must be a list")
    out: list[AllowedPair] = []
    for i, entry in enumerate(value):
        where = f"net_name_allowlist[{i}]"
        if not isinstance(entry, dict) or set(entry) - {"nets", "reason", "approved_by"}:
            raise ConfigError(f'{where}: each entry is {{"nets": [A, B], "reason": ..., "approved_by": NAME}}; an '
                              "exemption needs a reason and an approver")
        nets = entry.get("nets")
        well_formed = isinstance(nets, list) and len(nets) == 2 and all(isinstance(n, str) and n.strip() for n in nets)
        if not well_formed or nets[0] == nets[1]:
            raise ConfigError(f"{where}: nets must be two different net names")
        approver = entry.get("approved_by")
        if not isinstance(approver, str) or not approver.strip():
            raise ConfigError(f"{where}: approved_by (a name) is required")
        out.append(AllowedPair(frozenset(n.strip() for n in nets), _reason(entry, where), approver.strip()))
    keys = [p.nets for p in out]
    if len(set(keys)) != len(keys):
        raise ConfigError("net_name_allowlist lists a pair more than once")
    return tuple(out)


def _supply_nets(value: Any) -> tuple[SupplyNet, ...]:
    if not isinstance(value, list):
        raise ConfigError("supply_nets must be a list")
    out: list[SupplyNet] = []
    for i, entry in enumerate(value):
        where = f"supply_nets[{i}]"
        if not isinstance(entry, dict):
            raise ConfigError(f'{where}: each rail is {{"net": NAME, "sources": [parts] or "external": true, '
                              '"reason": ...}; a bare name does not say how the rail is powered')
        extra = set(entry) - {"net", "sources", "external", "variants", "supplied_from", "reason"}
        if extra:
            raise ConfigError(f"{where}: unknown keys {sorted(extra)}")
        net = entry.get("net")
        if not isinstance(net, str) or not net.strip():
            raise ConfigError(f"{where}: net is required")
        reason = _reason(entry, where)
        external = entry.get("external", False)
        if not isinstance(external, bool):
            raise ConfigError(f"{where}: external must be true or false")
        sources = tuple(_str_list(entry["sources"], f"{where}.sources", upper=True)) if "sources" in entry else ()
        if external == bool(sources):
            raise ConfigError(f"{where}: give either non-empty sources or external: true")
        variants = None
        if "variants" in entry:
            if not external:
                raise ConfigError(f"{where}: variants applies only to an external supply")
            variants = tuple(_str_list(entry["variants"], f"{where}.variants"))
        supplied_from = None
        if "supplied_from" in entry:
            if external:
                raise ConfigError(f"{where}: supplied_from applies only to a rail with sources")
            raw = entry["supplied_from"]
            supplied_from = () if raw == [] else tuple(_str_list(raw, f"{where}.supplied_from"))
            if net.strip() in supplied_from:
                raise ConfigError(f"{where}: a rail cannot be supplied from itself")
        out.append(SupplyNet(net.strip(), reason, sources, external, variants, supplied_from))
    nets = [s.net for s in out]
    duplicates = sorted({n for n in nets if nets.count(n) > 1})
    if duplicates:
        raise ConfigError(f"supply_nets lists {', '.join(duplicates)} more than once")
    return tuple(out)


def _declared_sources(value: Any) -> tuple[DeclaredSource, ...]:
    if not isinstance(value, list):
        raise ConfigError("declared_sources must be a list")
    out: list[DeclaredSource] = []
    for i, entry in enumerate(value):
        where = f"declared_sources[{i}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be an object")
        kind = entry.get("kind")
        reason = _reason(entry, where)
        depends = tuple(_str_list(entry["depends_on"], f"{where}.depends_on", upper=True)) if "depends_on" in entry else ()
        if kind == "net":
            net = entry.get("net")
            if not isinstance(net, str) or not net.strip() or set(entry) - {"kind", "net", "reason", "depends_on"}:
                raise ConfigError(f'{where}: a net declaration is {{"kind": "net", "net": NAME, "reason": ..., '
                                  '"depends_on": [parts]}}')
            out.append(DeclaredSource("net", reason, net=net.strip(), depends_on=depends))
        elif kind == "pin":
            refdes, pin = entry.get("refdes"), entry.get("pin")
            if not (isinstance(refdes, str) and refdes.strip() and isinstance(pin, (str, int))) or \
                    set(entry) - {"kind", "refdes", "pin", "reason", "depends_on"}:
                raise ConfigError(f'{where}: a pin declaration is {{"kind": "pin", "refdes": R, "pin": P, "reason": ...}}')
            out.append(DeclaredSource("pin", reason, refdes=refdes.strip().upper(), pin=str(pin).strip(),
                                      depends_on=depends))
        else:
            raise ConfigError(f"{where}: kind must be 'pin' or 'net'")
    labels = [s.label for s in out]
    duplicates = sorted({x for x in labels if labels.count(x) > 1})
    if duplicates:
        raise ConfigError(f"declared_sources lists {', '.join(duplicates)} more than once")
    return tuple(out)


def validate_against_design(config: ReviewConfig, design: Any, variants: Iterable[str] = ()) -> list[str]:
    """Every declaration must name something that exists and is connected as declared (A-44, A-45).

    ``design`` is a ``design.Design``: its nets, components and pin-to-net map are used.
    """
    nets, refdes, variants = set(design.nets), set(design.components), list(variants)
    pins = {(c.refdes, p.number) for c in design.components.values() for p in c.pins}
    parts_on_net = {name: {n.refdes for n in net.nodes} for name, net in design.nets.items()}
    declared_rails = {s.net for s in config.supply_nets}
    problems: list[str] = []
    for s in config.supply_nets:
        if s.net not in nets:
            problems.append(f"supply_nets names net {s.net!r}, which is not in the design")
        for part in s.sources:
            if part not in refdes:
                problems.append(f"supply_nets {s.net!r} names source {part}, which is not in the design")
            elif s.net in nets and part not in parts_on_net[s.net]:
                problems.append(f"supply_nets {s.net!r} names source {part}, which has no pin on {s.net}")
        for rail in s.supplied_from or ():
            if rail not in declared_rails:
                problems.append(f"supply_nets {s.net!r} is supplied from {rail!r}, which is not a declared supply net")
        for v in s.variants or ():
            if variants and v not in variants:
                problems.append(f"supply_nets {s.net!r} names variant {v!r}, which is not one of the BOMs supplied")
    for s in config.declared_sources:
        if s.kind == "net" and s.net not in nets:
            problems.append(f"declared_sources names net {s.net!r}, which is not in the design")
        if s.kind == "pin" and (s.refdes, s.pin) not in pins:
            problems.append(f"declared_sources names pin {s.refdes}.{s.pin}, which is not in the design")
        for part in s.depends_on:
            if part not in refdes:
                problems.append(f"declared_sources {s.label} depends on {part}, which is not in the design")
    for pair in config.net_name_allowlist:
        for net in sorted(pair.nets - nets):
            problems.append(f"net_name_allowlist names net {net!r}, which is not in the design")
    for group in config.option_groups or ():
        missing = [m for m in group.members if m not in refdes]
        if missing:
            problems.append(f"option group {group.name!r} names parts not in the design: {', '.join(missing)}")
    for rail in (config.rail_voltages.rails if config.rail_voltages else ()):
        if rail.net not in nets:
            problems.append(f"rail_voltages names net {rail.net!r}, which is not in the design")
    for bus in config.i2c_buses or ():
        for net in (*bus.scl, *bus.sda):
            if net not in nets:
                problems.append(f"i2c_buses {bus.name!r} names net {net!r}, which is not in the design")
    if config.fitting_from_boms and config.fitting_from_boms.full_bom not in variants:
        problems.append(f"fitting_from_boms names full BOM {config.fitting_from_boms.full_bom!r}, which is not one "
                        f"of the BOMs supplied: {', '.join(variants) or 'none'}")
    if config.schematic_dnp_variant and variants and config.schematic_dnp_variant not in variants:
        problems.append(f"schematic_dnp_variant {config.schematic_dnp_variant!r} is not one of the BOMs supplied: "
                        f"{', '.join(variants)}")
    return problems


def _name(entry: dict, key: str, where: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}.{key} is required (a non-empty string)")
    return value.strip()


def _number(entry: dict, key: str, where: str) -> float:
    value = entry.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ConfigError(f"{where}.{key} is required (a finite number)")
    return float(value)


def _rail_voltages(value: Any) -> RailVoltages:
    if not isinstance(value, dict) or set(value) - {"declared_by", "rails"} or not isinstance(value.get("rails"), list):
        raise ConfigError("rail_voltages must be an object with declared_by and rails (a list)")
    rails: list[RailVoltage] = []
    seen: set[str] = set()
    for i, entry in enumerate(value["rails"]):
        where = f"rail_voltages.rails[{i}]"
        if not isinstance(entry, dict) or set(entry) - {"net", "min_v", "max_v", "note"}:
            raise ConfigError(f"{where} must be an object with net, min_v, max_v and an optional note")
        net, low, high = _name(entry, "net", where), _number(entry, "min_v", where), _number(entry, "max_v", where)
        if low > high:
            raise ConfigError(f"{where}: min_v {low:g} is above max_v {high:g}")
        if net in seen:
            raise ConfigError(f"rail_voltages lists net {net!r} twice")
        seen.add(net)
        rails.append(RailVoltage(net, low, high, str(entry.get("note") or "").strip()))
    return RailVoltages(_name(value, "declared_by", "rail_voltages"), tuple(rails))


def _derating_policy(value: Any) -> DeratingPolicy:
    if not isinstance(value, dict) or set(value) - {"declared_by", "reference", "capacitor_voltage_ratio_max"}:
        raise ConfigError("derating_policy must be an object with declared_by, reference and capacitor_voltage_ratio_max")
    ratio = _number(value, "capacitor_voltage_ratio_max", "derating_policy")
    if not 0 < ratio <= 1:
        raise ConfigError("derating_policy.capacitor_voltage_ratio_max must be above 0 and at most 1")
    return DeratingPolicy(_name(value, "declared_by", "derating_policy"), _name(value, "reference", "derating_policy"), ratio)


def _i2c_buses(value: Any) -> tuple[str, tuple[I2cBus, ...]]:
    if not isinstance(value, dict) or set(value) - {"declared_by", "buses"} or not isinstance(value.get("buses"), list):
        raise ConfigError("i2c_buses must be an object with declared_by and buses (a list; [] declares that the "
                          "design has none)")
    declared_by = _name(value, "declared_by", "i2c_buses")
    buses: list[I2cBus] = []
    names: set[str] = set()
    for i, entry in enumerate(value["buses"]):
        where = f"i2c_buses.buses[{i}]"
        if not isinstance(entry, dict) or set(entry) - {"name", "scl", "sda", "mode", "capacitance_pf", "note"}:
            raise ConfigError(f"{where} must be an object with name, scl, sda, mode and optional capacitance_pf, note")
        name = _name(entry, "name", where)
        if name in names:
            raise ConfigError(f"i2c bus {name!r} is declared twice")
        names.add(name)
        mode = entry.get("mode")
        if mode not in I2C_MODE_NAMES:
            raise ConfigError(f"{where}.mode must be one of {list(I2C_MODE_NAMES)}")
        capacitance = entry.get("capacitance_pf")
        if capacitance is not None:
            capacitance = _number(entry, "capacitance_pf", where)
            if capacitance <= 0:
                raise ConfigError(f"{where}.capacitance_pf must be above 0")
        scl, sda = _str_list(entry.get("scl"), f"{where}.scl"), _str_list(entry.get("sda"), f"{where}.sda")
        if not scl or not sda or set(scl) & set(sda):
            raise ConfigError(f"{where}: scl and sda must each list at least one net and share none")
        buses.append(I2cBus(name, tuple(scl), tuple(sda), mode, capacitance, str(entry.get("note") or "").strip()))
    return declared_by, tuple(buses)


def _str_list(value: Any, key: str, upper: bool = False) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ConfigError(f"{key} must be a list of non-empty strings")
    return [v.strip().upper() if upper else v.strip() for v in value]


def _option_groups(value: Any) -> tuple[OptionGroup, ...]:
    if not isinstance(value, list):
        raise ConfigError("option_groups must be a list ([] declares that the design has none)")
    groups: list[OptionGroup] = []
    names: set[str] = set()
    for i, entry in enumerate(value):
        if not isinstance(entry, dict):
            raise ConfigError(f"option_groups[{i}] must be an object")
        name = entry.get("name")
        members = entry.get("members")
        rule = entry.get("rule", "exactly_one")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"option_groups[{i}].name is required")
        if name in names:
            raise ConfigError(f"option group {name!r} is declared twice")
        names.add(name)
        if rule not in OPTION_RULES:
            raise ConfigError(f"option group {name!r}: rule must be one of {sorted(OPTION_RULES)}")
        member_list = _str_list(members, f"option group {name!r} members", upper=True)
        if len(member_list) < 2:
            raise ConfigError(f"option group {name!r} needs at least two members")
        groups.append(OptionGroup(name=name, members=tuple(member_list), rule=rule))
    return tuple(groups)


_PREFIX = re.compile(r"^([A-Za-z_]+)")


def refdes_prefix(refdes: str) -> str:
    """Letter prefix of a reference designator: 'R12' -> 'R', 'RN3' -> 'RN'."""
    match = _PREFIX.match(refdes)
    return match.group(1).upper() if match else ""


def natural_key(refdes: str) -> tuple[str, int, str]:
    """Sort key so that R2 sorts before R10."""
    match = re.match(r"^([A-Za-z_]*)(\d*)(.*)$", refdes)
    assert match is not None
    prefix, number, rest = match.groups()
    return (prefix.upper(), int(number) if number else -1, rest)
