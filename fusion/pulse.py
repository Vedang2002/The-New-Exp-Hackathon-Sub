"""Laser pulse builder: design parameters -> MULTI pulse table (ns, TW), always inside the rules.

3-step pulse (after Shiroto 2026, solid-sphere implosions): a low step P1 for t1_ns, a middle step P2 for t2_ns,
then the main step at p_peak_TW. The main step lasts exactly as long as needed to deliver budget*margin.
Because 1-2 MJ under a 330 TW cap needs >= 3-6 ns at peak, peak power is a design knob, not a derived value.
A design may instead give an explicit table ("pulse_t_ns", "pulse_p_TW"); it is checked, never rescaled.
"""
from __future__ import annotations

import math


def energy_kJ(t, p):
    """Trapezoid integral of a linear-interpolated table; TW*ns = kJ."""
    return sum(0.5 * (p[i] + p[i + 1]) * (t[i + 1] - t[i]) for i in range(len(t) - 1))


def check_table(t, p, rules, budget_kJ):
    """All pulse rules from the brief. Returns a list of violations (empty = legal)."""
    v = []
    lo, hi = rules["pulse_window_ns"]
    if len(t) != len(p) or len(t) < 2:
        return ["pulse table malformed"]
    if len(t) > rules["max_table_points"]:
        v.append(f"pulse has {len(t)} points > {rules['max_table_points']} allowed by MULTI")
    if p[0] != 0 or p[-1] != 0:
        v.append("pulse must start and end at P = 0")
    if t[0] < lo - 1e-12 or t[-1] > hi + 1e-12:
        v.append(f"pulse ends at {t[-1]:.2f} ns, outside window {lo}-{hi} ns")
    gaps = [t[i + 1] - t[i] for i in range(len(t) - 1)]
    if min(gaps) < rules["min_point_spacing_ns"] - 1e-9:
        v.append(f"point spacing {min(gaps):.3f} ns < {rules['min_point_spacing_ns']} ns")
    if max(p) > rules["p_max_TW"] + 1e-9:
        v.append(f"peak power {max(p):.1f} TW > {rules['p_max_TW']} TW")
    if min(p) < 0:
        v.append("negative power")
    e = energy_kJ(t, p)
    if e > budget_kJ * (1 + 1e-9):
        v.append(f"pulse energy {e:.1f} kJ > budget {budget_kJ:.0f} kJ")
    return v


def build(design: dict, rules: dict) -> dict:
    """Return {"t_ns", "p_TW", "energy_kJ", "peak_TW", "t_end_ns", "violations", "notes"}."""
    lam = str(int(design["wavelength_nm"]))
    # energy_override_kJ: ANALYSIS ONLY (energy scans for the efficiency question), never submittable
    budget = float(design.get("energy_override_kJ") or rules["lasers"][lam]["energy_kJ"])
    dmin = rules["min_point_spacing_ns"]
    notes: list[str] = []

    def result(t, p, viol):
        return {"t_ns": t, "p_TW": p, "energy_kJ": energy_kJ(t, p) if len(t) > 1 else 0.0,
                "peak_TW": max(p) if p else 0.0, "t_end_ns": t[-1] if t else 0.0, "violations": viol, "notes": notes}

    if "pulse_t_ns" in design:  # explicit table from a human or another optimiser
        t = [float(x) for x in design["pulse_t_ns"]]
        p = [float(x) for x in design["pulse_p_TW"]]
        return result(t, p, check_table(t, p, rules, budget))

    if design.get("pulse_family") == "ramp":
        return _ramp(design, rules, budget, result, notes)

    pk = float(design["p_peak_TW"])
    p1, p2 = float(design["p1_frac"]) * pk, float(design["p2_frac"]) * pk
    t1, t2 = float(design["t1_ns"]), float(design["t2_ns"])
    rise = float(design.get("rise_ns", 0.2))
    if pk > rules["p_max_TW"] + 1e-9:
        return result([], [], [f"peak power {pk:.0f} TW > {rules['p_max_TW']:.0f} TW"])
    if min(t1, t2) < 2 * dmin:
        return result([], [], [f"step durations must be >= {2 * dmin} ns"])
    r = max(dmin, min(rise, t1 - dmin, t2 - dmin))
    if abs(r - rise) > 1e-9:
        notes.append(f"rise_ns clipped {rise:.3f} -> {r:.3f}")
    target = budget * rules["energy_margin"]
    foot = 0.5 * p1 * r + p1 * (t1 - r) + 0.5 * (p1 + p2) * r + p2 * (t2 - r)
    ramps = 0.5 * (p2 + pk) * r + 0.5 * pk * r
    flat = (target - foot - ramps) / pk
    if flat < dmin:
        return result([], [], [f"foot alone uses {foot:.0f} kJ of the {target:.0f} kJ budget: main step too short"])
    ta = t1 + t2
    t = [0.0, r, t1, t1 + r, ta, ta + r, ta + r + flat, ta + 2 * r + flat]
    p = [0.0, p1, p1, p2, p2, pk, pk, 0.0]
    t = [round(x, 4) for x in t]
    p = [round(x, 4) for x in p]
    viol = check_table(t, p, rules, budget)
    return result(t, p, viol)


def _ramp(design, rules, budget, result, notes):
    """Kidder-type continuous ramp: P(t) = p0 / (1 - (t/tc)^2)^beta until p_peak, then hold p_peak until the energy
    budget is used, then a 0.2 ns fall. A smoothly rising pressure keeps the fuel colder than discrete steps."""
    dmin = rules["min_point_spacing_ns"]
    p0, pk = float(design["p0_TW"]), float(design["p_peak_TW"])
    tc, beta = float(design["tc_ns"]), float(design["beta"])
    if pk > rules["p_max_TW"] + 1e-9:
        return result([], [], [f"peak power {pk:.0f} TW > {rules['p_max_TW']:.0f} TW"])
    if p0 >= pk:
        return result([], [], ["ramp start power must be below the peak power"])
    t_hit = tc * math.sqrt(1.0 - (p0 / pk) ** (1.0 / beta))  # time the ramp reaches p_peak
    t, p = [0.0, dmin], [0.0, p0]
    n = 40  # ramp points, equally spaced in log(power), then thinned to >= dmin spacing
    for k in range(1, n + 1):
        pw = p0 * (pk / p0) ** (k / n)
        tk = tc * math.sqrt(max(0.0, 1.0 - (p0 / pw) ** (1.0 / beta)))
        tk = max(tk, dmin)
        if tk - t[-1] >= dmin - 1e-12:
            t.append(tk), p.append(pw)
        elif k == n:  # always land exactly on the peak
            t[-1], p[-1] = max(t[-1], t[-2] + dmin), pk
    if p[-1] != pk:
        t.append(max(t_hit, t[-1] + dmin)), p.append(pk)
    fall = 0.2
    target = budget * rules["energy_margin"]
    used = energy_kJ(t, p)
    hold = (target - used - 0.5 * pk * fall) / pk
    if hold < dmin:
        return result([], [], [f"ramp alone uses {used:.0f} kJ of the {target:.0f} kJ budget: lower p0 or tc"])
    t += [t[-1] + hold, t[-1] + hold + fall]
    p += [pk, 0.0]
    t = [round(x, 4) for x in t]
    p = [round(x, 4) for x in p]
    return result(t, p, check_table(t, p, rules, budget))
