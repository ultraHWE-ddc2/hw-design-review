"""Design-calculation review of a synchronous buck stage.

Run:  python -I scripts/hwreview_cli.py calc-buck --stage stage.json --parts parts_library --out review.md

This is the third layer of the review and a trial: one topology, one
controller family. It is not part of the rule list, writes no findings to the
register and does not affect a run's label.

Two kinds of input, kept apart:

* a **stage description** (board-specific): the design intent, the derating
  limits, and what the netlist shows around the controller. Each value names
  its source (netlist, library parameter, block diagram, or an assumption to
  be replaced);
* **part records** from the parts library (reusable across boards): the
  numbers the checks need from each datasheet, each with the section it came
  from. A record is marked unverified until an engineer has checked it, and
  the review lists the unverified records it used.

All arithmetic is done here. A check returns one of four verdicts:

    FINDING        the numbers break a stated limit or rule
    VERIFY         the numbers are inside the typical case but not the worst
                   case, or the rule depends on something this script cannot see
    OK             inside the stated limit, with the margin shown
    CANNOT JUDGE   a needed input was not available; nothing is assumed

Formulas are the standard continuous-conduction buck relations. Where a rule
comes from the controller datasheet, the check says which section.
Standard library only.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any
from pathlib import Path

from ..jsonio import loads as strict_loads

STAGE_SCHEMA = "hwreview.stage.buck/1"
PART_SCHEMA = "hwreview.part/1"


class StageError(ValueError):
    """The stage description or a part record it names cannot be used."""


def load_stage(stage_path: str | Path, parts_dir: str | Path) -> dict:
    """Read a stage description and fill in every ``{"record": "<MPN>"}`` from the parts library.

    A record's values are merged under the entry that names it; keys the stage
    states itself (``part``, ``refdes``) are kept. The names of the records
    used, with who verified each, are returned under ``_records``.
    """
    try:
        stage = strict_loads(Path(stage_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError: not JSON, or a number that is not finite
        raise StageError(f"{stage_path}: cannot read stage description: {exc}") from exc
    if not isinstance(stage, dict) or stage.get("schema") != STAGE_SCHEMA:
        raise StageError(f"{stage_path}: schema must be {STAGE_SCHEMA!r}")
    records: dict[str, str | None] = {}
    overrides: list[str] = []

    def fill(entry: dict) -> dict:
        name = entry.get("record")
        if name is None:
            return entry
        path = Path(parts_dir) / f"{name}.json"
        try:
            record = strict_loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StageError(f"part record {name!r} not usable ({path}): {exc}") from exc
        if record.get("schema") != PART_SCHEMA or not isinstance(record.get("values"), dict):
            raise StageError(f"part record {name!r}: schema must be {PART_SCHEMA!r} with a values object")
        records[name] = record.get("verified_by")
        # A value the stage states over the record's is an override: it is listed, and it does not
        # carry the record's verification.
        overrides.extend(f"{name}: {key}" for key in entry if key in record["values"])
        return {**record["values"], **entry, "part": entry.get("part", name)}

    for key in ("controller", "inductor", "mosfet"):
        if not isinstance(stage.get(key), dict):
            raise StageError(f"{stage_path}: {key} is required")
        stage[key] = fill(stage[key])
    for key in ("output_capacitors", "input_capacitors"):
        if not isinstance(stage.get(key), dict) or not isinstance(stage[key].get("parts"), list):
            raise StageError(f"{stage_path}: {key}.parts is required")
        stage[key]["parts"] = [fill(part) for part in stage[key]["parts"]]
    stage["_records"] = records
    stage["_overrides"] = overrides
    return stage

FINDING, VERIFY, OK, CANNOT = "FINDING", "VERIFY", "OK", "CANNOT JUDGE"
ORDER = {FINDING: 0, VERIFY: 1, CANNOT: 2, OK: 3}


@dataclass
class Check:
    ident: str
    title: str
    verdict: str
    summary: str
    numbers: list[tuple[str, str]] = field(default_factory=list)  # (quantity, value with unit)
    basis: list[str] = field(default_factory=list)  # formulas and rule sources
    action: str = ""


def val(entry: dict, key: str = "value") -> float:
    return float(entry[key])


def duty(vout: float, vin: float) -> float:
    return vout / vin


def ripple_pp(vout: float, vin: float, inductance: float, fsw: float) -> float:
    """Peak-to-peak inductor ripple current: Vout (1 - D) / (L fsw)."""
    return vout * (1.0 - duty(vout, vin)) / (inductance * fsw)


def fmt(x: float, unit: str, digits: int = 3) -> str:
    return f"{x:.{digits}g} {unit}"


def voltage_limit(policy: dict, kind: str) -> float:
    """The derating limit that applies to one capacitor technology."""
    key = ("mlcc_voltage_ratio_max" if kind == "mlcc" else
           "polymer_voltage_ratio_max" if "polymer" in kind else "electrolytic_voltage_ratio_max")
    return val(policy[key])


def ripple_estimate(parts: list[dict], total_rms: float, fsw: float) -> list[tuple[dict, float, float]]:
    """An ESTIMATE of the ripple current in each capacitor: [(part entry, current in each, its rating)].

    Each capacitor with an ESR, a capacitance and a ripple rating on record is
    taken as a series R-C at the switching frequency, and the total is divided
    by complex admittance. It is not a bound in either direction: harmonics,
    inductance, tolerances and the capacitors left out all move the real
    split, and with inductance a branch can carry more than the total (A-68,
    A-74). It is shown to help the engineer and supports no verdict.
    """
    known = [c for c in parts if c.get("esr_ohm") and c.get("ripple_a_rms") and c.get("c_f")]
    if not known:
        return []
    omega = 2 * math.pi * fsw

    def admittance(c: dict) -> complex:
        return 1 / complex(c["esr_ohm"], -1 / (omega * c["c_f"]))

    total = sum(len(c["refdes"]) * admittance(c) for c in known)
    return [(c, total_rms * abs(admittance(c) / total), c["ripple_a_rms"]) for c in known]


def ripple_check(ident: str, title: str, parts: list[dict], total_rms: float, fsw: float, limit: float,
                 extra_numbers: list[tuple[str, str]], extra_basis: list[str]) -> "Check":
    """Compare capacitor ripple current with ratings, without claiming a bound.

    The current in one capacitor of a parallel bank is not bounded by the
    total: between branches of opposite reactance a circulating current can
    exceed it many times over (A-74). Nothing in the part records rules that
    out, so this check never returns OK. It returns CANNOT JUDGE when ratings
    are missing and VERIFY otherwise, saying how the total compares with the
    smallest rating as a nominal figure.
    """
    unrated = [c for c in parts if not c.get("ripple_a_rms")]
    rated = [c for c in parts if c.get("ripple_a_rms")]
    numbers = [("Ripple current in total, from the converter waveform", f"{total_rms:.2f} A rms")] + extra_numbers
    names = lambda c: ", ".join(c["refdes"][:3]) + (" ..." if len(c["refdes"]) > 3 else "")  # noqa: E731
    if not rated:
        return Check(ident, title, CANNOT,
                     f"The capacitors carry about {total_rms:.1f} A rms in total, and none has a ripple-current rating on record.",
                     numbers, ["Irms from the ideal converter waveform"] + extra_basis,
                     "Needs a ripple-current rating for each capacitor.")
    smallest = min(c["ripple_a_rms"] for c in rated)
    estimate = ripple_estimate(parts, total_rms, fsw)
    numbers.append(("Smallest ripple rating among the rated capacitors", f"{smallest:g} A rms"))
    numbers += [(f"Estimate for each of {names(c)}", f"{each:.2f} A rms against a {rating:g} A rating") for c, each, rating in estimate]
    basis = ["Irms from the ideal converter waveform; other contributors to the rail's ripple are not included",
             "The per-capacitor figures are an estimate (series R-C at the switching frequency, shared by complex "
             "admittance), not a bound: harmonics, inductance, tolerances and capacitors without data are not included, "
             "and a current circulating between capacitors can exceed the total"] + extra_basis
    if unrated:
        return Check(ident, title, CANNOT,
                     f"The capacitors carry about {total_rms:.1f} A rms in total. {sum(len(c['refdes']) for c in unrated)} of "
                     f"{sum(len(c['refdes']) for c in parts)} have no ripple-current rating on record, so they cannot be "
                     "judged, and how the current is shared is not established.", numbers, basis,
                     "Needs a ripple-current rating and impedance data for every capacitor on the rail.")
    nominal = ("within" if total_rms <= limit * smallest else "above")
    return Check(ident, title, VERIFY,
                 f"The total ripple current, about {total_rms:.2f} A rms, is {nominal} {limit:.0%} of the smallest capacitor "
                 f"rating ({smallest:g} A). That is a nominal comparison: the current in one capacitor is not bounded by "
                 "the total, and how the capacitors share it is not established.",
                 numbers, basis, "Establish the current in each capacitor from impedance data over frequency, or by measurement.")


def rejected_bounds(ctrl: dict, ind: dict, net: dict, intent: dict | None = None) -> list[tuple[str, str, str]]:
    """Guaranteed figures that cannot be relied on as bounds: (record, field, reason).

    A figure offered as a guaranteed bound is used only when it is a finite
    positive number on the conservative side of the typical or nominal figure
    the same record carries, and states the conditions it needs. A "lower
    bound" on inductance above the bottom of the tolerance band, a "maximum"
    delay shorter than the single figure on record, or frequency bounds that
    miss what the fitted resistor gives, contradict the record. Using one
    would turn a wrong entry into an OK, so it is set aside and reported
    (round 12: the pattern of A-79 to A-81, found by our own probe).
    """
    out: list[tuple[str, str, str]] = []

    def number(entry: Any, key: str = "value") -> float | None:
        value = entry.get(key) if isinstance(entry, dict) else None
        usable = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0
        return float(value) if usable else None

    def check(record: str, source: dict, name: str, holds, reason) -> None:
        if source.get(name) is None:
            return
        value = number(source[name])
        if value is None:
            out.append((record, name, "is not a finite positive number"))
        elif not holds(value):
            out.append((record, name, reason(value)))

    l_floor = val(ind["l_h"]) * (1 - ind["l_h"]["tol"])
    check("inductor", ind, "l_min_over_current_h", lambda v: v <= l_floor * (1 + 1e-9),
          lambda v: f"{v * 1e6:g} uH is above the bottom of the tolerance band at zero current ({l_floor * 1e6:g} uH); "
                    "inductance does not rise with current")
    # A saturation current means nothing without the inductance drop it is defined at, and it is
    # comparable with a typical figure only when that figure uses the same drop: a bound defined
    # at a 40% drop may properly exceed the typical 30% figure (round 13, point 7).
    sat_entry = ind.get("i_sat_min_over_temperature_a")
    if sat_entry is not None:
        sat_value, drop = number(sat_entry), number(sat_entry, "at_drop_pct")
        if sat_value is None:
            out.append(("inductor", "i_sat_min_over_temperature_a", "is not a finite positive number"))
        elif drop is None or drop >= 100:
            out.append(("inductor", "i_sat_min_over_temperature_a",
                        "does not state the inductance drop it is defined at (at_drop_pct)"))
        else:
            same = {20.0: "i_sat_20pct_a", 30.0: "i_sat_30pct_a"}.get(drop)
            if same and sat_value > val(ind[same]):
                out.append(("inductor", "i_sat_min_over_temperature_a",
                            f"{sat_value:g} A is above the typical 25 C current for the same {drop:g}% drop "
                            f"({val(ind[same]):g} A); a guaranteed minimum over temperature cannot exceed it"))
    for name, typical in (("t_delay_isns_max_s", "t_delay_isns_s"), ("ton_min_max_s", "ton_min_s"), ("toff_min_max_s", "toff_min_s")):
        floor = val(ctrl[typical])
        check("controller", ctrl, name, lambda v, floor=floor: v >= floor,
              lambda v, floor=floor, typical=typical: f"{v * 1e9:g} ns is below the figure on record as {typical} "
                                                      f"({floor * 1e9:g} ns); a maximum cannot be below it")
    rated = ind.get("i_rms_rated_a")
    if rated is not None:
        if number(rated) is None:
            out.append(("inductor", "i_rms_rated_a", "is not a finite positive number"))
        elif not all(isinstance(rated.get(k), (int, float)) and not isinstance(rated.get(k), bool) for k in ("at_ambient_c", "rise_c")):
            out.append(("inductor", "i_rms_rated_a", "does not state the ambient temperature and temperature rise it "
                                                     "applies to (at_ambient_c, rise_c)"))
        elif not (math.isfinite(rated["at_ambient_c"]) and -60 <= rated["at_ambient_c"] <= 200
                  and math.isfinite(rated["rise_c"]) and 0 < rated["rise_c"] <= 200):
            out.append(("inductor", "i_rms_rated_a",
                        f"states an ambient of {rated['at_ambient_c']} C and a rise of {rated['rise_c']} K, which are not "
                        "physically meaningful conditions (A-84)"))
    # The RMS limit for this application: a reviewed figure for this board's ambient, mounting and
    # losses. Only it can carry a thermal conclusion; a datasheet rating cannot (A-84).
    limit = (intent or {}).get("inductor_rms_limit_a")
    if limit is not None:
        usable_rating = number(rated) if rated is not None and not any(n == "i_rms_rated_a" for _r, n, _w in out) else None
        if number(limit) is None:
            out.append(("intent", "inductor_rms_limit_a", "is not a finite positive number"))
        elif not (isinstance(limit.get("reviewed_by"), str) and limit["reviewed_by"].strip()):
            out.append(("intent", "inductor_rms_limit_a", "does not name the engineer who reviewed it (reviewed_by)"))
        elif not all(isinstance(limit.get(k), str) and limit[k].strip() for k in ("evidence", "conditions")):
            # A name beside a number is not a review: the limit says what it rests on and which
            # stage conditions (ambient, mounting, losses) it was reviewed for (round 14, point 6).
            out.append(("intent", "inductor_rms_limit_a", "does not give the review it rests on and the stage conditions "
                                                          "that review covers (evidence, conditions)"))
        elif usable_rating is not None and number(limit) > usable_rating:
            out.append(("intent", "inductor_rms_limit_a",
                        f"{number(limit):g} A is above the part's rated RMS current ({usable_rating:g} A)"))
        elif usable_rating is None and number(limit) > val(ind["i_heat_a"]):
            out.append(("intent", "inductor_rms_limit_a",
                        f"{number(limit):g} A is above the typical heat-rating current ({val(ind['i_heat_a']):g} A) and no "
                        "rated RMS current with its conditions is on record to support it"))
    bounds = ctrl.get("fsw_bounds_hz")
    if bounds is not None:
        lo, mid, hi = (number(bounds, k) for k in ("min", "typ", "max"))
        if lo is None or mid is None or hi is None:
            out.append(("controller", "fsw_bounds_hz", "minimum, typical and maximum are not all finite positive numbers"))
        elif not lo <= mid <= hi:
            out.append(("controller", "fsw_bounds_hz", "minimum, typical and maximum are not in order"))
        else:
            est_lo, _est, est_hi = frequency_bracket(ctrl["rt_points"]["points_ohm_hz"], val(net["r_rt_ohm"]), net["r_rt_ohm"]["tol"])
            if hi < est_lo or lo > est_hi:
                out.append(("controller", "fsw_bounds_hz",
                            f"{lo / 1e3:g} to {hi / 1e3:g} kHz does not overlap the {est_lo / 1e3:.0f} to {est_hi / 1e3:.0f} kHz "
                            "the fitted RT resistor gives by the datasheet's own table"))
    return out


def frequency_bracket(points: list[list[float]], r_rt: float, tol: float) -> tuple[float, float, float]:
    """Bracket the switching frequency from datasheet (RT, fsw) points.

    The three published points give RT x fsw between about 2.09e10 and 2.20e10
    ohm-hertz. The frequency is taken as that product over RT, with the spread
    of the product and the resistor tolerance as the bracket. This is an
    interpolation, not the datasheet equation.
    """
    products = [r * f for r, f in points]
    low = min(products) / (r_rt * (1 + tol))
    high = max(products) / (r_rt * (1 - tol))
    mid = (sum(products) / len(products)) / r_rt
    return low, mid, high


def review(p: dict) -> list[Check]:
    intent, ctrl, net, ind, fet, pol = p["intent"], p["controller"], p["netlist"], p["inductor"], p["mosfet"], p["policy"]
    vin_min, vin_nom, vin_max = val(intent["vin_min_v"]), val(intent["vin_nom_v"]), val(intent["vin_max_v"])
    vout, iout, fsw_intent = val(intent["vout_v"]), val(intent["iout_max_a"]), val(intent["fsw_hz"])
    checks: list[Check] = []

    # ---------------------------------------------------------------- guaranteed figures that cannot be bounds
    rejected = rejected_bounds(ctrl, ind, net, intent)
    if rejected:
        # Set aside, so that every check below falls back to what it does without the figure.
        ctrl = {k: v for k, v in ctrl.items() if ("controller", k) not in {(r, f) for r, f, _why in rejected}}
        ind = {k: v for k, v in ind.items() if ("inductor", k) not in {(r, f) for r, f, _why in rejected}}
        intent = {k: v for k, v in intent.items() if ("intent", k) not in {(r, f) for r, f, _why in rejected}}
        checks.append(Check(
            "R-1", "Guaranteed figures in the part records", CANNOT,
            f"{len(rejected)} figure(s) offered as guaranteed bounds contradict the same record or lack their conditions, "
            "and are not used: " + ", ".join(f"{record}.{name}" for record, name, _why in rejected)
            + ". The checks that would rest on them are judged as if they were absent.",
            [(f"{record}.{name}", why) for record, name, why in rejected],
            ["A guaranteed bound must be a finite positive number on the conservative side of the typical or nominal "
             "figure in the same record, with the conditions it applies to"],
            "Correct the part record or the stage description against the datasheet.",
        ))

    # ---------------------------------------------------------------- output voltage set point
    top, bottom = net["r_fb_top_ohm"], net["r_fb_bottom_ohm"]
    ratio = 1 + val(top) / val(bottom)
    v_typ = ctrl["vref_v"]["typ"] * ratio
    v_lo = ctrl["vref_v"]["min"] * (1 + val(top) * (1 - top["tol"]) / (val(bottom) * (1 + bottom["tol"])))
    v_hi = ctrl["vref_v"]["max"] * (1 + val(top) * (1 + top["tol"]) / (val(bottom) * (1 - bottom["tol"])))
    err = abs(v_typ - vout) / vout
    checks.append(Check(
        "V-1", "Output voltage set point", OK if err < 0.01 else FINDING,
        f"The feedback divider sets {v_typ:.2f} V against an intended {vout:g} V.",
        [("Set point, typical", f"{v_typ:.3f} V"), ("Range with reference and 1% resistors", f"{v_lo:.2f} to {v_hi:.2f} V")],
        ["Vout = Vref x (1 + Rtop / Rbottom)", ctrl["vref_v"]["source"], f"{top['part']}, {bottom['part']}"],
    ))

    # ---------------------------------------------------------------- switching frequency
    f_lo, f_mid, f_hi = frequency_bracket(ctrl["rt_points"]["points_ohm_hz"], val(net["r_rt_ohm"]), net["r_rt_ohm"]["tol"])
    # Bound quality (A-76). The frequency above is an estimate, the saturation and heat figures on
    # record are typical values, and the gate charge is given without its conditions. A check that
    # rests on any of them cannot return a definitive OK, however the arithmetic comes out, unless
    # the part records supply guaranteed figures.
    fsw_guaranteed = bool(ctrl.get("fsw_bounds_hz"))
    if fsw_guaranteed:
        f_lo, f_mid, f_hi = (ctrl["fsw_bounds_hz"][k] for k in ("min", "typ", "max"))
    # Each bound is used in the arithmetic it governs, not only tested for presence (A-79 to A-81):
    #  - i_sat_min_over_temperature_a: guaranteed saturation current, compared with the peak;
    #  - i_rms_rated_a: guaranteed RMS (heating) rating with its ambient and rise conditions;
    #  - l_min_over_current_h: inductance lower bound over the current excursion, which sets the
    #    worst-case ripple, and through it the peak, the current-limit need and the RMS current;
    #  - ton_min_max_s / toff_min_max_s: maximum of the minimum on- and off-times, for D-1.
    sat_bound = ind.get("i_sat_min_over_temperature_a")
    heat_bound = ind.get("i_rms_rated_a")
    l_bound_entry = ind.get("l_min_over_current_h")
    sat_guaranteed = bool(sat_bound)
    heat_guaranteed = bool(heat_bound)
    ripple_bounded = fsw_guaranteed and bool(l_bound_entry)
    ESTIMATED = "This rests on the estimated switching frequency, which is not a guaranteed bound."
    RIPPLE_ESTIMATED = ("The ripple rests on the inductance at the bottom of its tolerance band, a zero-current "
                        "figure, not a bound over the current excursion.")

    def capped(verdict: str, *established: bool) -> str:
        """OK only when every input the check rests on is an established bound; otherwise VERIFY."""
        return VERIFY if verdict == OK and not all(established) else verdict
    inside = f_lo * 0.95 <= fsw_intent <= f_hi * 1.05
    checks.append(Check(
        "F-1", "Switching frequency", VERIFY,
        f"RT = {val(net['r_rt_ohm']) / 1e3:g} k gives about {f_mid / 1e3:.0f} kHz against an intended "
        f"{fsw_intent / 1e3:.0f} kHz. The figure is an estimate, not a guaranteed bound"
        + ("." if inside else "; the intended frequency is outside the estimate, which suggests a mismatch but does not prove one."),
        [("Estimated frequency", f"{f_lo / 1e3:.0f} to {f_hi / 1e3:.0f} kHz")],
        ["Interpolated from the (RT, frequency) rows of the electrical characteristics, because the datasheet's "
         "equation is not in the part record. The spread of those rows is not a tolerance", ctrl["rt_points"]["source"]],
        "Enter the datasheet's RT equation and frequency tolerance in the part record. Every check below that uses "
        "the switching frequency inherits this estimate.",
    ))
    fsw = f_mid  # the calculations below use the frequency the fitted resistor gives

    # ---------------------------------------------------------------- duty cycle limits
    d_min, d_max = duty(vout, vin_max), duty(vout, vin_min)
    t_on_min = d_min / f_hi
    t_off_min = (1 - d_max) / f_hi
    # The datasheet's minimum on- and off-times are typical figures unless the record carries
    # their maximum; the comparison uses the maximum when it is on record, and OK needs it.
    ton_limit = val(ctrl["ton_min_max_s"]) if ctrl.get("ton_min_max_s") else val(ctrl["ton_min_s"])
    toff_limit = val(ctrl["toff_min_max_s"]) if ctrl.get("toff_min_max_s") else val(ctrl["toff_min_s"])
    timing_guaranteed = bool(ctrl.get("ton_min_max_s")) and bool(ctrl.get("toff_min_max_s"))
    vin_dropout = vout / (1 - toff_limit * f_hi)
    ok = t_on_min > 2 * ton_limit and t_off_min > toff_limit
    checks.append(Check(
        "D-1", "Duty cycle against minimum on-time and off-time", capped(OK if ok else FINDING, fsw_guaranteed, timing_guaranteed),
        f"At {vin_max:g} V in, the on-time is {t_on_min * 1e9:.0f} ns against a {ton_limit * 1e9:.0f} ns minimum; "
        f"at {vin_min:g} V in, the off-time is {t_off_min * 1e9:.0f} ns against {toff_limit * 1e9:.0f} ns."
        + ("" if fsw_guaranteed else " " + ESTIMATED)
        + ("" if timing_guaranteed else " The on- and off-time limits on record are typical figures, not maxima."),
        [("Duty cycle", f"{d_min:.3f} to {d_max:.3f}"),
         ("Input below which fixed-frequency regulation is lost", f"{vin_dropout:.1f} V (ideal, no drops)")],
        ["D = Vout / Vin; ton = D / fsw; toff = (1 - D) / fsw", ctrl["ton_min_s"]["source"]],
    ))

    # ---------------------------------------------------------------- inductor ripple
    l_nom = val(ind["l_h"])
    l_low = l_nom * (1 - ind["l_h"]["tol"])
    # The worst-case ripple uses the inductance lower bound over the current excursion when the
    # record has one; the tolerance band at zero current is only an estimate of it (A-80).
    l_worst = val(l_bound_entry) if l_bound_entry else l_low
    di_nom = ripple_pp(vout, vin_nom, l_nom, fsw)
    di_max = ripple_pp(vout, vin_max, l_worst, f_lo)
    r_nom, r_max = di_nom / iout, di_max / iout
    g = ctrl["ripple_ratio_guidance"]
    in_band = g["min"] <= r_nom <= g["max"]
    checks.append(Check(
        "L-1", "Inductance against ripple current (nominal design guidance)", OK if in_band else VERIFY,
        f"Nominally, {l_nom * 1e6:g} uH gives {di_nom:.1f} A of ripple at {vin_nom:g} V in, {r_nom:.0%} of the {iout:g} A load. "
        f"The controller datasheet recommends {g['min']:.0%} to {g['max']:.0%}.",
        [("Ripple at nominal input", f"{di_nom:.2f} A peak to peak ({r_nom:.0%})"),
         (f"Ripple at {vin_max:g} V, inductance at -{ind['l_h']['tol']:.0%}, lowest frequency", f"{di_max:.2f} A ({r_max:.0%})")],
        ["dI = Vout x (1 - D) / (L x fsw)", g["source"], ind["l_h"]["source"]],
    ))

    # ---------------------------------------------------------------- inductor current at full load
    i_peak_load = iout + di_max / 2
    i_rms = math.sqrt(iout ** 2 + di_max ** 2 / 12)
    sat20, sat30, heat = val(ind["i_sat_20pct_a"]), val(ind["i_sat_30pct_a"]), val(ind["i_heat_a"])
    p_dcr = i_rms ** 2 * ind["dcr_ohm"]["max"]
    # Against guaranteed figures the comparison is direct: the peak against the saturation bound
    # over temperature, the RMS against the rated RMS current under its stated conditions (A-79).
    # Against typical figures it is a screening comparison with a fifth to spare, never OK.
    sat_min = val(sat_bound) if sat_bound else None
    rms_rated = val(heat_bound) if heat_bound else None
    # A saturation current is the current at which the inductance has fallen by a stated share.
    # It is the right figure for this design only when that share is one the design permits: a
    # bound defined at a 99% drop is a large number and no protection (round 13, I-2 ruling).
    drop_policy = pol.get("inductance_drop_max_pct")
    sat_drop_permitted = bool(sat_bound and drop_policy and sat_bound["at_drop_pct"] <= val(drop_policy))
    sat_drop_text = ("" if not sat_bound or sat_drop_permitted else
                     (f" The saturation bound is defined at a {sat_bound['at_drop_pct']:g}% drop in inductance, more than the "
                      f"{val(drop_policy):g}% this design's policy permits." if drop_policy else
                      " The policy states no permitted drop in inductance (inductance_drop_max_pct), so the saturation bound's "
                      f"{sat_bound['at_drop_pct']:g}% definition cannot be accepted."))
    # A datasheet RMS rating holds for its own ambient, temperature rise and test mounting. It can
    # show a FINDING (the current is above it) but cannot show that this board is within limits.
    # That needs a limit an engineer has reviewed for this application (A-84).
    limit_entry = intent.get("inductor_rms_limit_a")
    rms_limit = val(limit_entry) if limit_entry else None
    breaks_bound = ((sat_min is not None and i_peak_load > sat_min) or (rms_rated is not None and i_rms > rms_rated)
                    or (rms_limit is not None and i_rms > rms_limit))
    if i_peak_load > sat30 or i_rms > heat or breaks_bound:
        l2_verdict = FINDING
    elif sat_min is not None and rms_limit is not None:
        l2_verdict = capped(OK, ripple_bounded, sat_drop_permitted)
    else:
        l2_verdict = VERIFY  # typical figures or a datasheet rating, whatever the margin: a comparison, not a bound
    bound_text = ((f" Guaranteed: saturation {sat_min:g} A over temperature" if sat_min is not None else "")
                  + (f"; rated RMS {rms_rated:g} A at {heat_bound.get('at_ambient_c', '?')} C ambient, "
                     f"{heat_bound.get('rise_c', '?')} K rise" if rms_rated is not None else "")
                  + (f"; RMS limit for this application {rms_limit:g} A, reviewed by {limit_entry['reviewed_by']}"
                     if rms_limit is not None else "")
                  + ("." if sat_min is not None or rms_rated is not None or rms_limit is not None else ""))
    checks.append(Check(
        "L-2", "Inductor current at full load", l2_verdict,
        f"Peak {i_peak_load:.1f} A against {sat20:g} A saturation (20% drop, typical); RMS {i_rms:.1f} A against a {heat:g} A "
        f"heat rating (typical)." + bound_text
        + ("" if sat_min is not None and rms_limit is not None else
           " The saturation and heat figures are typical values at 25 C"
           + ("" if sat_min is not None else "; a guaranteed saturation current over temperature is not on record")
           + ("" if rms_limit is not None else
              "; no RMS current limit reviewed for this application is on record (a datasheet rating holds for its own "
              "ambient, rise and mounting, not for this board)")
           + ", so this is a comparison, not a guaranteed margin.")
        + sat_drop_text
        + ("" if ripple_bounded else " " + (ESTIMATED if not fsw_guaranteed else RIPPLE_ESTIMATED)),
        [("Peak current at full load, worst ripple", f"{i_peak_load:.1f} A ({i_peak_load / sat20:.0%} of typical saturation current"
          + (f"; {i_peak_load / sat_min:.0%} of the guaranteed bound" if sat_min else "") + ")"),
         ("RMS current", f"{i_rms:.1f} A ({i_rms / heat:.0%} of typical heat rating"
          + (f"; {i_rms / rms_rated:.0%} of the rated RMS current" if rms_rated else "")
          + (f"; {i_rms / rms_limit:.0%} of the limit for this application" if rms_limit else "") + ")"),
         ("Copper loss at maximum DCR, 25 C", f"{p_dcr:.2f} W")],
        ["Ipeak = Iout + dI / 2; Irms = sqrt(Iout^2 + dI^2 / 12)", ind["i_sat_20pct_a"]["source"], ind["i_heat_a"]["source"]]
        + ([sat_bound["source"]] if sat_bound else []) + ([heat_bound["source"]] if heat_bound else [])
        + ([limit_entry["source"]] if limit_entry else []),
    ))

    # ---------------------------------------------------------------- current limit against load and saturation
    rs = net["r_shunt_ohm"]
    th = ctrl["vcs_threshold_v"]
    lim_min = th["min"] / (val(rs) * (1 + rs["tol"]))
    lim_typ = th["typ"] / val(rs)
    lim_max = th["max"] / (val(rs) * (1 - rs["tol"]))
    need = ctrl["current_limit_margin_guidance"]["value"] * i_peak_load
    overshoot = vin_max / l_low * val(ctrl["t_delay_isns_s"])  # output shorted: the whole input is across the inductor
    worst_peak = lim_max + overshoot
    checks.append(Check(
        "I-1", "Current limit against the load", capped(OK if lim_min >= need else FINDING, ripple_bounded),
        f"The limit trips at {lim_min:.1f} A at its lowest; the datasheet asks for at least {need:.1f} A (25% above the full-load peak"
        + (f", with the inductance at its {l_worst * 1e6:.2f} uH lower bound over current" if l_bound_entry else "") + ")."
        + ("" if ripple_bounded else " " + (ESTIMATED if not fsw_guaranteed else RIPPLE_ESTIMATED)),
        [("Peak current limit, min / typ / max", f"{lim_min:.1f} / {lim_typ:.1f} / {lim_max:.1f} A"),
         ("Limit, typical, as a multiple of the rated load", f"{(lim_typ - di_nom / 2) / iout:.1f} x")],
        ["Ilimit = Vcs / Rshunt", th["source"], ctrl["current_limit_margin_guidance"]["source"], rs["part"]],
    ))
    # The saturation figures on record are typical values at 25 C and fall as the core heats, and
    # the delay is a single datasheet figure, not a maximum. A margin does not turn those into
    # bounds, so "within limits" needs a guaranteed saturation current over temperature and a
    # maximum delay in the part records, and a lower bound on inductance over the current
    # excursion; without them the verdict is at best VERIFY.
    guaranteed = (ind.get("i_sat_min_over_temperature_a") and ctrl.get("t_delay_isns_max_s")
                  and ind.get("l_min_over_current_h") and sat_drop_permitted)
    if guaranteed:
        # The inductance that sets the overshoot must be a lower bound over the current excursion,
        # not the tolerance band at zero current.
        worst_peak = lim_max + vin_max / val(ind["l_min_over_current_h"]) * val(ctrl["t_delay_isns_max_s"])
        verdict = OK if worst_peak <= val(ind["i_sat_min_over_temperature_a"]) else FINDING
    elif worst_peak > sat30:
        verdict = FINDING
    else:
        verdict = VERIFY
    checks.append(Check(
        "I-2", "Inductor saturation against the current limit", verdict,
        f"With the threshold at its maximum the inductor can reach {worst_peak:.1f} A before the controller reacts. "
        f"Its inductance has dropped 20% at {sat20:g} A and 30% at {sat30:g} A (25 C)." + sat_drop_text,
        [("Worst-case peak (maximum threshold plus delay overshoot)" if guaranteed
          else "Peak at the maximum threshold plus delay overshoot (an estimate: the delay and inductance on "
               "record are not bounds)", f"{worst_peak:.1f} A"),
         ("Typical peak at the limit", f"{lim_typ + vin_max / l_nom * val(ctrl['t_delay_isns_s']):.1f} A"),
         ("Overshoot during the comparator delay, output shorted", f"{overshoot:.2f} A")],
        ["Ipeak,worst = Vcs,max / Rshunt + (Vin,max / L,min) x tdelay",
         "TI SNVSC00A section 8.2.1.2.4 step 6: choose saturation current above this value across temperature; "
         "section 8.1.1.1: saturation current falls as the core heats",
         ind["i_sat_20pct_a"]["source"], ind["i_sat_30pct_a"]["source"]],
        (f"Either accept it because this inductor type saturates softly, and confirm with a short-circuit test "
         f"hot, or raise the shunt. Keeping the worst-case peak under {sat20:g} A needs at least "
         f"{th['max'] / (sat20 - overshoot) * 1e3:.2f} mohm; the lowest limit would then be "
         f"{th['min'] / (th['max'] / (sat20 - overshoot)):.1f} A against the {need:.1f} A the load needs.")
        if verdict != OK else "",
    ))
    # Heating follows the RMS current. Two cases are judged (A-69, A-75):
    #  - supported full-load operation: largest ripple, resistor at the top of its tolerance;
    #  - held at the current limit: the RMS current cannot exceed the peak, and the peak is the
    #    threshold current PLUS what the inductor current gains during the comparator delay. That
    #    is bounded only when the part records give a maximum delay and a lower bound on
    #    inductance over the current excursion (the condition I-2 uses: the inductance at the
    #    bottom of its tolerance band is a zero-current figure and falls as the core saturates).
    #    With the figures on record it is an estimate.
    p_rating = rs["power_rating_w"]
    p_limit_ratio = val(pol["resistor_power_ratio_max"])
    p_shunt_load = i_rms ** 2 * val(rs) * (1 + rs["tol"])
    delay_max = ctrl.get("t_delay_isns_max_s")
    l_bound = ind.get("l_min_over_current_h")
    not_on_record = ([] if delay_max else ["a maximum comparator delay"]) + (
        [] if l_bound else ["a lower bound on inductance over the current excursion"])
    bounded = not not_on_record
    over = (vin_max / (val(l_bound) if l_bound else l_low)
            * (val(delay_max) if delay_max else val(ctrl["t_delay_isns_s"])))
    r_min, r_max = val(rs) * (1 - rs["tol"]), val(rs) * (1 + rs["tol"])
    p_shunt_limit = th["max"] ** 2 / r_min + 2 * th["max"] * over + over ** 2 * r_max
    if p_shunt_load > p_rating:
        verdict = FINDING
    elif p_shunt_load > p_limit_ratio * p_rating or p_shunt_limit > p_limit_ratio * p_rating or not bounded:
        verdict = VERIFY
    else:
        verdict = capped(OK, ripple_bounded)
    checks.append(Check(
        "I-3", "Shunt resistor power", verdict,
        f"{p_shunt_load:.2f} W at full load and "
        + (f"at most {p_shunt_limit:.2f} W" if bounded
           else f"about {p_shunt_limit:.2f} W (an estimate; not on record: {', '.join(not_on_record)})")
        + f" held at the current limit, in a {p_rating:g} W part with a limit of {p_limit_ratio:.0%}."
        + (f" Full load is above the limit set by the current limit ({lim_min:.1f} A at its lowest), so that operating point "
           "is not reachable (see I-1)." if i_peak_load > lim_min else ""),
        [("Dissipation at full load", f"{p_shunt_load:.2f} W ({p_shunt_load / p_rating:.0%} of rating)"),
         ("Dissipation held at the current limit" + (", upper bound" if bounded else ", estimate"),
          f"{p_shunt_limit:.2f} W ({p_shunt_limit / p_rating:.0%} of rating)")],
        ["Full load: P = Irms^2 x R with Irms^2 = Iout^2 + dI^2 / 12 at the largest ripple and R at +tolerance",
         "Current limit: P <= Ipeak^2 x R with Ipeak = Vcs,max / R + (Vin,max / L,min) x tdelay, taken at the worse end "
         "of the resistor tolerance for each term; the RMS current cannot exceed the peak",
         "That bound holds when the delay covers the whole interval from the threshold being crossed to the switch "
         "turning off, the inductance bound covers that current excursion, and no more than Vin,max is across the "
         "inductor. It bounds electrical power; it is not a thermal qualification of the resistor",
         "The power limit is a placeholder policy value, to be replaced with one that states its temperature and "
         "mounting basis", rs["part"]],
        ("Needs " + (", ".join(not_on_record) + " in the part records, and " if not_on_record else "")
         + "a resistor derating policy.") if verdict == VERIFY else "",
    ))

    # ---------------------------------------------------------------- pins against absolute maximum
    low_max = val(ctrl["low_voltage_pin_abs_max_v"])
    pg = net["pg_pullup"]
    checks.append(Check(
        "P-1", "Power-good pin voltage", FINDING if pg["rail_v"] > low_max else OK,
        f"The power-good pin is pulled up to {pg['rail_v']:g} V by {pg['part']}. Its absolute maximum is {low_max:g} V.",
        [("Voltage on the pin when power is good", f"{pg['rail_v']:g} V"), ("Absolute maximum", f"{low_max:g} V")],
        [pg["source"], ctrl["low_voltage_pin_abs_max_v"]["source"],
         "The pin is an open-collector output that is high impedance when the output is in regulation, so it sits at the pull-up rail"],
        f"Pull the pin up to a rail of {low_max:g} V or less, or add a divider or clamp, keeping whatever it drives "
        "above its threshold." if pg["rail_v"] > low_max else "",
    ))
    vccx = val(net["vccx_rail_v"])
    if vccx == 0:
        checks.append(Check("P-2", "VCCX bias input", OK, "VCCX is not used.", [], [net["vccx_rail_v"]["source"]]))
    else:
        checks.append(Check(
            "P-2", "VCCX bias input", FINDING if vccx > low_max else VERIFY,
            f"VCCX is fed from a {vccx:g} V rail; its absolute maximum is {low_max:g} V.",
            [("VCCX in normal operation", f"{vccx:g} V"), ("Absolute maximum", f"{low_max:g} V")],
            [net["vccx_rail_v"]["source"], ctrl["vccx_guidance"]["source"]],
            "Confirm the bias rail cannot stay up while the input collapses, and that a fault on the bias rail cannot "
            f"lift VCCX above {low_max:g} V.",
        ))
    # Each pin against its own limit: above the absolute maximum is a finding, within a tenth of it
    # is to be verified (A-61).
    pin_limits = [("VIN", vin_max, val(ctrl["vin_abs_max_v"]), ctrl["vin_abs_max_v"]["source"]),
                  ("VOUT and ISNS+", v_hi, val(ctrl["vout_pin_abs_max_v"]), ctrl["vout_pin_abs_max_v"]["source"])]
    over = [name for name, seen, limit, _src in pin_limits if seen > limit]
    close = [name for name, seen, limit, _src in pin_limits if 0.9 * limit < seen <= limit]
    checks.append(Check(
        "P-3", "Input and output pin voltage", FINDING if over else VERIFY if close else OK,
        "; ".join(f"{name} sees up to {seen:g} V against a {limit:g} V absolute maximum" for name, seen, limit, _src in pin_limits)
        + (f". Above the absolute maximum: {', '.join(over)}." if over else
           f". Within a tenth of the absolute maximum: {', '.join(close)}." if close else "."),
        [(f"{name} margin to absolute maximum", f"{limit - seen:g} V") for name, seen, limit, _src in pin_limits],
        [src for _n, _s, _l, src in pin_limits],
        "Reduce the voltage on the pin or protect it; an absolute maximum is not an operating limit." if over else "",
    ))

    # ---------------------------------------------------------------- mode strap
    straps = net["mode_straps"]
    meaning = ctrl["mode_strap_meaning"]
    both, neither, lines = [], [], []
    for build, fitted in straps["fitted_by_build"].items():
        up, down = straps["to_vdda"] in fitted, straps["to_gnd"] in fitted
        if up and down:
            both.append(build)
        elif not up and not down:
            neither.append(build)
        lines.append((build, "both fitted: VDDA shorted to ground" if up and down else
                      "neither fitted: pin floating" if not (up or down) else
                      meaning["vdda"] if up else meaning["gnd"]))
    checks.append(Check(
        "M-1", "Mode strap", FINDING if both else VERIFY if neither else OK,
        (f"{straps['to_vdda']} ties the mode pin to VDDA and {straps['to_gnd']} ties it to ground. "
         + (f"Both are fitted in {', '.join(both)}, which shorts VDDA to ground." if both else
            f"Neither is fitted in {', '.join(neither)}, which leaves the pin floating." if neither else
            "Exactly one is fitted in every build.")),
        lines, [straps["source"], meaning["source"]],
        "Fit exactly one of the two in every build, and declare the pair as an option group so the variant check covers it."
        if both or neither else "",
    ))

    # ---------------------------------------------------------------- MOSFETs
    vds = val(fet["vds_max_v"])
    ratio_vds = vin_max / vds
    checks.append(Check(
        "Q-1", "MOSFET voltage", OK if ratio_vds <= val(pol["mosfet_vds_ratio_max"]) else FINDING,
        f"{vin_max:g} V on {vds:g} V parts is {ratio_vds:.0%} of rating, before switch-node ringing.",
        [("Drain-source stress, steady state", f"{ratio_vds:.0%} of rating"), ("Room for ringing", f"{vds - vin_max:g} V")],
        [fet["vds_max_v"]["source"], "Limit used: placeholder policy value, to be replaced"],
    ))
    qg_max = fet["qg_c"].get("max")
    qg_usable = isinstance(qg_max, (int, float)) and not isinstance(qg_max, bool) and math.isfinite(qg_max) and qg_max > 0
    i_gate = 2 * qg_max * f_hi if qg_usable else float("nan")
    # Gate charge rises with gate voltage, so a Qg figure bounds the drive current only when it was
    # taken at a gate voltage at or above the highest the drive can reach: the VCC regulator's
    # maximum, or the bias rail when VCCX is powered. A populated condition field is not enough;
    # its value is compared with the drive (A-81).
    # The same holds for the drain voltage and the drain current the charge was taken at: the
    # Miller charge grows with the voltage switched, and the plateau with the current. So the
    # maximum on record bounds this stage only when all three conditions are on record and each
    # is at or above what the stage applies (A-85). Temperature is not on record and not judged.
    drive_max = vccx if vccx else ctrl["vcc_v"]["max"]
    qg_vgs = fet["qg_c"].get("at_vgs_v")
    qg_gaps: list[str] = [] if qg_usable else ["the maximum gate charge on record is not a finite positive number"]
    for key, need, what, unit in (("at_vgs_v", drive_max, "gate voltage", "V"), ("at_vds_v", vin_max, "drain voltage", "V"),
                                  ("at_id_a", i_peak_load, "drain current", "A")):
        have = fet["qg_c"].get(key)
        if not (isinstance(have, (int, float)) and not isinstance(have, bool) and math.isfinite(have)):
            qg_gaps.append(f"the {what} it was taken at is not on record")
        elif have < need:
            qg_gaps.append(f"it was taken at a {what} of {have:g} {unit}, below the {need:g} {unit} of this stage")
    # The drain current the charge must cover is this stage's peak current. When that peak is an
    # estimate (no guaranteed frequency, or no inductance bound over the current excursion), a
    # test current above the estimate establishes nothing: the check inherits the uncertainty of
    # the figure it is compared with (A-92).
    if not ripple_bounded:
        qg_gaps.append(f"the peak drain current of this stage ({i_peak_load:.1f} A) is an estimate, not a bound, so the "
                       "current the gate charge must cover is not established")
    # Three test conditions at or above the stage's do not make a guaranteed envelope: the
    # charge also moves with temperature, and whether the maximum on record is guaranteed over
    # the stage's range is a statement only the part's manufacturer evidence supports. OK needs
    # that statement reviewed and on record; without it the check stays at VERIFY (round 14).
    # The statement belongs to the stage, not to the part record, and says what it covers in
    # numbers: a gate voltage, drain voltage, drain current and junction temperature range. Each
    # is compared with this stage, so a stage that changes beyond the reviewed envelope loses the
    # OK instead of reusing an approval given for other conditions (round 15, point 10).
    envelope = intent.get("gate_charge_envelope")
    stage_tj = intent.get("junction_temperature_c")

    def finite(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    if not (isinstance(envelope, dict) and all(isinstance(envelope.get(k), str) and envelope[k].strip()
                                               for k in ("reviewed_by", "evidence"))):
        qg_gaps.append("no reviewed gate-charge envelope for this stage is on record (intent.gate_charge_envelope: "
                       "reviewed_by, evidence, vgs_v, vds_v, id_a, tj_min_c, tj_max_c)")
    else:
        for key, need, what, unit in (("vgs_v", drive_max, "gate voltage", "V"), ("vds_v", vin_max, "drain voltage", "V"),
                                      ("id_a", i_peak_load, "drain current", "A")):
            have = envelope.get(key)
            if not finite(have):
                qg_gaps.append(f"the reviewed envelope does not state the {what} it covers")
            elif have < need:
                qg_gaps.append(f"the reviewed envelope covers a {what} of {have:g} {unit}, below the {need:g} {unit} of this stage")
        low, high = envelope.get("tj_min_c"), envelope.get("tj_max_c")
        if not (finite(low) and finite(high) and low < high):
            qg_gaps.append("the reviewed envelope does not state the junction temperature range it covers")
        elif not (isinstance(stage_tj, dict) and finite(stage_tj.get("min")) and finite(stage_tj.get("max"))
                  and stage_tj["min"] < stage_tj["max"]):
            qg_gaps.append("the stage's junction temperature range is not declared (intent.junction_temperature_c), so "
                           "whether the reviewed envelope covers it is not established")
        elif low > stage_tj["min"] or high < stage_tj["max"]:
            qg_gaps.append(f"the reviewed envelope covers {low:g} to {high:g} C, not the stage's {stage_tj['min']:g} to "
                           f"{stage_tj['max']:g} C")
    qg_applicable = not qg_gaps
    checks.append(Check(
        "Q-2", "Gate-drive current",
        capped(OK if i_gate <= 0.8 * val(ctrl["ivcc_max_a"]) else VERIFY, fsw_guaranteed, qg_applicable),
        f"Two MOSFETs at {f_hi / 1e3:.0f} kHz draw about {i_gate * 1e3:.0f} mA of gate current; the VCC regulator is specified to "
        f"{val(ctrl['ivcc_max_a']) * 1e3:.0f} mA."
        + ("" if fsw_guaranteed else " The frequency is an estimate.")
        + ("" if qg_applicable else
           " The gate-charge maximum is not established as an upper bound for this stage: " + "; ".join(qg_gaps) + ".")
        + (" With VCCX powered, this current comes from the bias rail instead." if vccx else ""),
        [("Gate current, from the figures on record", f"{i_gate * 1e3:.0f} mA"),
         ("Highest gate-drive voltage", f"{drive_max:g} V" + (f"; Qg specified at {qg_vgs:g} V" if qg_vgs is not None else "")),
         ("Conditions the gate charge must cover", f"{drive_max:g} V gate, {vin_max:g} V drain, {i_peak_load:.1f} A drain current")],
        ["Igate = 2 x Qg x fsw, with the maximum gate charge on record",
         "The maximum bounds this stage when it was taken at a gate voltage, drain voltage and drain current each at or "
         "above the stage's bounded figures, and the stage carries a reviewed envelope whose gate voltage, drain "
         "voltage, drain current and junction temperature range each cover this stage",
         fet["qg_c"]["source"], ctrl["ivcc_max_a"]["source"],
         ctrl["vcc_v"]["source"] if not vccx else net["vccx_rail_v"]["source"]],
    ))
    rds = fet["rds_on_4v5_ohm"]["max"]
    p_low = i_rms ** 2 * (1 - d_min) * rds
    p_high = i_rms ** 2 * d_max * rds
    checks.append(Check(
        "Q-3", "MOSFET loss and temperature", CANNOT,
        f"Conduction loss is about {p_low:.2f} W in the low-side device at {vin_max:g} V in and {p_high:.2f} W in the high-side "
        f"device at {vin_min:g} V in (25 C on-resistance). Switching loss and junction temperature were not estimated.",
        [("Low side, conduction only", f"{p_low:.2f} W"), ("High side, conduction only", f"{p_high:.2f} W")],
        ["P = Irms^2 x duty x RDS(on); gate drive is 5 V, so the 4.5 V on-resistance is used", fet["rds_on_4v5_ohm"]["source"]],
        "Needs the switching-loss parameters, the thermal resistance as mounted and the ambient temperature.",
    ))

    # ---------------------------------------------------------------- output capacitors
    out_parts = p["output_capacitors"]["parts"]
    i_out_rms = di_max / math.sqrt(12)
    rated_out = [c for c in out_parts if c["kind"] != "mlcc"]
    extra = []
    c_bulk = sum(c["c_f"] * len(c["refdes"]) for c in rated_out)
    if c_bulk:
        load_dump = math.sqrt(vout ** 2 + l_nom * i_peak_load ** 2 / c_bulk) - vout
        extra.append(("Overshoot on a full-load dump, bulk capacitance only", f"{load_dump * 1e3:.0f} mV"))
    # Ceramic parts are left to C-3; this check is about the capacitors that carry a ripple rating.
    checks.append(ripple_check("C-1", "Output capacitor ripple current", rated_out, i_out_rms, fsw,
                               val(pol["ripple_current_ratio_max"]), extra,
                               ["Irms,total = dI / sqrt(12)", "Ceramic output capacitors are not judged here (see C-3)"]))
    stressed_out = [c for c in out_parts if v_hi / c["v_rated"] > voltage_limit(pol, c["kind"])]
    checks.append(Check(
        "C-2", "Output capacitor voltage derating", FINDING if stressed_out else OK,
        ("; ".join(f"{', '.join(c['refdes'])} is a {c['v_rated']:g} V {c['kind']} part at {v_hi / c['v_rated']:.0%} of rating "
                   f"(limit {voltage_limit(pol, c['kind']):.0%})" for c in stressed_out) + f" at the highest set point, {v_hi:.2f} V."
         if stressed_out else
         f"Every output capacitor is within the limit for its technology at the highest set point, {v_hi:.2f} V."),
        [(f"{', '.join(c['refdes'][:3])}{' ...' if len(c['refdes']) > 3 else ''} ({c['kind']}, {c['v_rated']:g} V)",
          f"{v_hi / c['v_rated']:.0%} of rating, limit {voltage_limit(pol, c['kind']):.0%}") for c in out_parts],
        ["Stress = highest set point (reference and divider tolerances) / rated voltage; transients are not included",
         "Limits used: placeholder policy values per capacitor technology, to be replaced"],
    ))
    ceramics = [c for c in out_parts if c["kind"] == "mlcc" and not c.get("dc_bias")]
    if ceramics:
        checks.append(Check(
            "C-3", "Effective ceramic capacitance on the output", CANNOT,
            "No DC-bias data is on record for the ceramic output capacitors ("
            + "; ".join(f"{len(c['refdes'])} x {c['part']}" for c in ceramics)
            + "), so the high-frequency ripple and the loop crossover cannot be computed.",
            [("Nominal ceramic capacitance", f"{sum(c['c_f'] * len(c['refdes']) for c in ceramics) * 1e6:.0f} uF")],
            [ceramics[0]["source"]],
            "Needs the DC-bias curves from the manufacturer and the board's maximum ambient temperature.",
        ))

    # ---------------------------------------------------------------- input capacitors
    in_caps = p["input_capacitors"]
    in_parts = in_caps["parts"]
    d_worst = min(max(0.5, d_min), d_max)  # D(1 - D) peaks at 0.5 when that is inside the range
    vin_worst = vout / d_worst
    i_in_rms = iout * math.sqrt(d_worst * (1 - d_worst))
    i_in_rms_max_vin = iout * math.sqrt(d_min * (1 - d_min))
    local = [r for c in in_parts if c.get("on_buck_sheet") for r in c["refdes"]]
    checks.append(ripple_check(
        "C-4", "Input capacitor ripple current", in_parts, i_in_rms, fsw, val(pol["ripple_current_ratio_max"]),
        [("Operating point of the largest input ripple", f"{vin_worst:g} V in, D = {d_worst:.2f}"),
         ("Capacitors drawn at this stage", ", ".join(local) or "none")],
        ["Irms = Iout x sqrt(D x (1 - D)), inductor ripple neglected",
         f"The rail {in_caps['rail']} is shared with {in_caps['shared_with']}; ripple from other converters is not included",
         "Layout is not judged: the netlist cannot say how close the capacitors are to the high-side switch"]))
    stressed = [c for c in in_parts if vin_max / c["v_rated"] > voltage_limit(pol, c["kind"])]
    checks.append(Check(
        "C-5", "Input capacitor voltage derating", FINDING if stressed else OK,
        ("; ".join(f"{', '.join(c['refdes'])} is a {c['v_rated']:g} V {c['kind']} part at {vin_max / c['v_rated']:.0%} of rating"
                   for c in stressed) + f" when the rail is at {vin_max:g} V." if stressed else
         f"Every capacitor on the input rail is at or below the limit at {vin_max:g} V."),
        [(f"{', '.join(c['refdes'][:3])}{' ...' if len(c['refdes']) > 3 else ''} ({c['kind']}, {c['v_rated']:g} V)",
          f"{vin_max / c['v_rated']:.0%} of rating") for c in in_parts],
        ["Stress = Vin,max / rated voltage", "Limit used: placeholder policy value, to be replaced by the approved derating policy",
         intent["vin_max_v"]["source"]],
        "Confirm the highest voltage the rail really reaches, and check it against your derating policy for that "
        "capacitor technology." if stressed else "",
    ))

    # ---------------------------------------------------------------- pins and networks that need no arithmetic
    nc = net["nc_pins_unconnected"]
    if nc["pins"]:
        checks.append(Check(
            "N-1", "Unused controller pins", VERIFY,
            f"Pins {', '.join(nc['pins'])} of the controller are on no net. {ctrl['nc_pin_guidance']['value']}",
            [], [nc["source"], ctrl["nc_pin_guidance"]["source"]], "Tie them as the datasheet says, or record why not.",
        ))
    en = net["en_network"]
    th_en = ctrl["en_threshold_v"]
    if en.get("r_bottom_ohm"):
        turn_on = th_en["typ"] * (1 + en["r_top_ohm"] / en["r_bottom_ohm"])
        tol = en.get("tol")
        # The latest turn-on: highest threshold, top resistor high, bottom resistor low.
        worst_on = th_en["max"] * (1 + en["r_top_ohm"] * (1 + tol) / (en["r_bottom_ohm"] * (1 - tol))) if tol is not None else None
        if turn_on > vin_min or (worst_on is not None and worst_on > vin_min):
            verdict = FINDING if turn_on > vin_min else VERIFY
        else:
            verdict = OK if worst_on is not None else VERIFY
        checks.append(Check(
            "N-2", "Enable and input under-voltage lockout", verdict,
            f"The EN divider turns the stage on at {turn_on:.1f} V typical"
            + (f" and {worst_on:.1f} V at the latest" if worst_on is not None else "; the resistor tolerance is not stated, so the latest turn-on is not known")
            + f". The lowest operating input is {vin_min:g} V.",
            [("Turn-on input voltage, typical", f"{turn_on:.1f} V")]
            + ([("Turn-on input voltage, latest", f"{worst_on:.1f} V")] if worst_on is not None else []),
            ["Vin,on = Ven x (1 + Rtop / Rbottom); latest with the maximum threshold and resistor tolerance", en["source"], th_en["source"]],
        ))
    else:
        tau = (en.get("r_top_ohm") or 0) * (en.get("c_f") or 0)
        checks.append(Check(
            "N-2", "Enable and input under-voltage lockout", VERIFY,
            f"EN has a pull-up to the input and no resistor to ground, so the stage starts once EN passes {th_en['typ']:g} V and has "
            f"no under-voltage lockout of its own. Below about {vin_dropout:.1f} V in it runs in dropout.",
            [("Enable delay time constant", f"{tau * 1e3:.0f} ms")] if tau else [],
            [en["source"], th_en["source"]],
            "Confirm that something upstream keeps this stage off at low input.",
        ))
    checks.append(Check(
        "N-3", "Loop compensation", CANNOT,
        "The compensation network" + (f" ({net['compensation']['description']})" if net.get("compensation") else "")
        + " was not evaluated: the loop equations are not in the controller's part record, and the effective output capacitance is unknown.",
        [], [ctrl["compensation_guidance"]["source"]], "Needs the loop equations entered in the part record and the DC-bias data.",
    ))
    return sorted(checks, key=lambda c: (ORDER[c.verdict], c.ident))


def to_markdown(p: dict, checks: list[Check]) -> str:
    counts = {v: sum(1 for c in checks if c.verdict == v) for v in (FINDING, VERIFY, CANNOT, OK)}
    out = [f"# Design-calculation review (trial): {p['circuit']}", "",
           "This is a trial of the third layer of the review. The netlist and BOM checks ask whether the files "
           "agree; this works out whether the parts are the right size for the job. All arithmetic is done by "
           "`hwreview/calc/buck.py` from a stage description and the parts library, where every input names its source.", "",
           f"**{counts[FINDING]} findings, {counts[VERIFY]} to verify, {counts[CANNOT]} could not be judged, {counts[OK]} within limits.**", "",
           "## Design intent used", "", "| Quantity | Value | Where it came from |", "| --- | --- | --- |"]
    for key, label in (("vin_min_v", "Input voltage, minimum"), ("vin_nom_v", "Input voltage, nominal"), ("vin_max_v", "Input voltage, maximum"),
                       ("vout_v", "Output voltage"), ("iout_max_a", "Load current, maximum"), ("fsw_hz", "Switching frequency")):
        e = p["intent"][key]
        shown = f"{e['value'] / 1e3:g} kHz" if key == "fsw_hz" else f"{e['value']:g} {'A' if key.startswith('iout') else 'V'}"
        out.append(f"| {label} | {shown} | {e['basis']}: {e['source']} |")
    out += ["", "The derating limits are placeholders (80% of rated voltage and of rated ripple current). Replace them with your policy.", ""]
    records = p.get("_records", {})
    if records:
        out += ["## Part records used", "", "| Record | Verified by |", "| --- | --- |"]
        out += [f"| {name} | {who or 'NOT VERIFIED: extracted by a model from the datasheet'} |" for name, who in sorted(records.items())]
        out += [""]
    for verdict, heading in ((FINDING, "Findings"), (VERIFY, "To verify"), (CANNOT, "Could not be judged")):
        group = [c for c in checks if c.verdict == verdict]
        if not group:
            continue
        out += [f"## {heading} ({len(group)})", ""]
        for c in group:
            out += [f"### {c.ident}: {c.title}", "", c.summary, ""]
            if c.numbers:
                out += ["| Quantity | Value |", "| --- | --- |"] + [f"| {q} | {v} |" for q, v in c.numbers] + [""]
            if c.action:
                out += [f"**What to do:** {c.action}", ""]
            out += ["Basis: " + "; ".join(c.basis) + ".", ""]
    good = [c for c in checks if c.verdict == OK]
    unverified = sorted(name for name, who in p.get("_records", {}).items() if not who)
    out += [f"## Within limits ({len(good)})", "",
            "An OK here is a static or nominal comparison on the stated inputs. It is not a guarantee over tolerance, "
            "temperature or transients; checks that rest on an estimate or a typical figure are under "
            "\"To verify\" instead.", ""]
    if unverified or p.get("_overrides"):
        out += ["**Conditional.** These results are arithmetic on inputs that have not all been verified: "
                + (f"unverified part records ({', '.join(unverified)})" if unverified else "")
                + ("; " if unverified and p.get("_overrides") else "")
                + (f"values the stage states over a part record ({', '.join(p['_overrides'])})" if p.get("_overrides") else "")
                + ". They hold only if those inputs are right.", ""]
    out += ["| Check | Result |", "| --- | --- |"]
    out += [f"| {c.ident}: {c.title} | {c.summary} |" for c in good]
    out += ["", "## Not covered by this trial", "",
            "- Loop stability and transient response.", "- MOSFET switching loss and junction temperature.",
            "- Slope compensation against the inductance (the datasheet's equation 9 could not be read).",
            "- Layout: placement of the input capacitors, Kelvin sensing of the shunt, switch-node ringing.",
            "- EMI filtering and conducted emissions.", "- Component temperature and lifetime.", ""]
    return "\n".join(out)


def run(stage_path: str | Path, parts_dir: str | Path, out_path: str | Path, out=None) -> list[Check]:
    """Review one stage and write the Markdown report and its JSON twin next to it."""
    p = load_stage(stage_path, parts_dir)
    checks = review(p)
    out_path = Path(out_path)
    out_path.write_text(to_markdown(p, checks), encoding="utf-8", newline="\n")
    out_path.with_suffix(".json").write_text(json.dumps([c.__dict__ for c in checks], indent=2), encoding="utf-8",
                                             newline="\n")
    for c in checks:
        print(f"{c.verdict:13} {c.ident:4} {c.title}", file=out)
    return checks
