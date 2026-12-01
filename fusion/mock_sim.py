"""MOCK SIMULATOR -- FOR TESTING THE SEARCH ENGINE ONLY. NOT PHYSICS. NEVER USE FOR RESULTS.

Same contract as fusion.runner.evaluate (+ precheck). A cheap smooth, multimodal fake "rhoR" with:
- 3-step pulse: foot p1*p_peak for t1_ns, step p2*p_peak for t2_ns, main step p_peak whose duration is
  derived so the pulse energy = budget * energy_fraction (crude stand-in for fusion/pulse.py),
- "invalid" if the foot already uses the whole budget, t_end > 15 ns, or p_peak > 330 TW,
- an interior optimum per wavelength (longer main step at lower peak = gentler compression),
  interactions (best r_fuel grows with t_end), a secondary local optimum,
- ~5% deterministic random crashes ("failed"), small deterministic noise, coarse vs scoring differ,
- optional sleep: env FUSION_MOCK_SLEEP="0.2" (seconds) or "0.1:0.5" (range).
"""
import hashlib
import json
import math
import os
import time

from fusion.space import load_config

_CFG = load_config()
# fake optimum per wavelength: (p_peak_TW, amplitude); foot/step optimum shared; all valid (t_end ~11-14 ns)
_OPT = {351: (200.0, 3.0), 527: (230.0, 2.4), 1053: (260.0, 1.6)}
_MAT = {"Be": (40.0, 1.0), "C": (30.0, 0.92), "Al": (15.0, 0.8)}  # (best ablator um, gain)
FAIL_RATE = 0.05


def _hash_u(design: dict, salt: str) -> float:
    key = json.dumps({k: (round(v, 6) if isinstance(v, float) else v) for k, v in sorted(design.items())}) + salt
    return int(hashlib.sha256(key.encode()).hexdigest()[:12], 16) / 16**12


def pulse(d: dict) -> tuple[float, float]:
    """MOCK pulse: (main-step duration ns, t_end ns). 1 TW * 1 ns = 1 kJ."""
    e_kj = _CFG["wavelengths"][str(int(d["wavelength_nm"]))]["energy_MJ"] * 1e3 * _CFG["limits"]["energy_fraction"]
    foot_kj = d["p_peak_TW"] * (d["p1_frac"] * d["t1_ns"] + d["p2_frac"] * d["t2_ns"])
    t3 = (e_kj - foot_kj) / d["p_peak_TW"]
    return t3, d["t1_ns"] + d["t2_ns"] + max(t3, 0.0)


def precheck(design: dict) -> list[str]:
    """MOCK cheap rule check (no simulation): the violations evaluate() reports as 'invalid'."""
    lim = _CFG["limits"]
    t3, t_end = pulse(design)
    out = []
    if design["p_peak_TW"] > lim["max_power_TW"]:
        out.append(f"p_peak {design['p_peak_TW']:.0f} TW > {lim['max_power_TW']} TW")
    if t3 <= 0:
        out.append("foot + step use the whole energy budget (no main step)")
    if t_end > lim["laser_window_ns"][1]:
        out.append(f"t_end {t_end:.2f} ns > {lim['laser_window_ns'][1]} ns")
    return out


def true_score(d: dict) -> float:
    pk_o, amp = _OPT[int(d["wavelength_nm"])]
    ab_o, gain = _MAT[d["ablator_material"]]
    t3, te = pulse(d)
    r, pk = d["r_fuel_um"], d["p_peak_TW"]
    r_o = 400 + 110 * te  # interaction: longer pulse -> bigger optimal sphere
    q = (((pk - pk_o) / 60) ** 2 + ((r - r_o) / 350) ** 2 + (math.log(d["ablator_um"] / ab_o) / 0.6) ** 2
         + (math.log(d["p1_frac"] / 0.03) / 0.9) ** 2 + (math.log(d["p2_frac"] / 0.15) / 0.7) ** 2
         + ((d["t1_ns"] - 4.0) / 1.5) ** 2 + ((d["t2_ns"] - 2.5) / 1.2) ** 2 + ((d["rise_ns"] - 0.35) / 0.4) ** 2)
    main = amp * gain / (1 + 0.5 * q) ** 1.5  # heavy tails: degrades gradually away from the optimum
    q2 = (((pk - 320) / 25) ** 2 + ((r - 700) / 200) ** 2 + (math.log(d["p2_frac"] / 0.4) / 0.4) ** 2
          + ((d["t1_ns"] - 8) / 1.0) ** 2)
    second = 0.6 * amp * gain * math.exp(-0.5 * q2)
    ripple = 1 + 0.03 * math.sin(r / 90) * math.cos(te * 1.7)
    return (main + second) * ripple + 0.05


def _sleep():
    s = os.environ.get("FUSION_MOCK_SLEEP", "")
    if s:
        lo, _, hi = s.partition(":")
        lo = float(lo)
        hi = float(hi) if hi else lo
        time.sleep(lo + (hi - lo) * (time.time() % 1))


def evaluate(design: dict, fidelity: str = "coarse", workdir: str | None = None) -> dict:
    """MOCK evaluate. Same return contract as fusion.runner.evaluate."""
    t0 = time.time()
    d = dict(design)
    res = {"status": "ok", "score": None, "violations": precheck(d), "metrics": {"mock": True}, "runtime_s": 0.0}
    if res["violations"]:
        res["status"] = "invalid"  # returned instantly, like the real runner
    else:
        _sleep()
        if _hash_u(d, "fail" + fidelity) < FAIL_RATE:
            res["status"], res["violations"] = "failed", ["MOCK: simulated crash"]
        else:
            s = true_score(d) * (1 + 0.01 * (2 * _hash_u(d, "noise" + fidelity) - 1))
            if fidelity == "coarse":  # coarse grid: slightly biased, mildly distorted
                s = 0.96 * s + 0.02 * math.sin(d["r_fuel_um"] / 300)
            t3, te = pulse(d)
            res["score"] = float(s)
            res["metrics"].update({"absorbed_fraction": {351: 0.85, 527: 0.7, 1053: 0.45}[int(d["wavelength_nm"])],
                                   "t_end_ns": te, "t_main_ns": t3, "t_peak_ns": te + 0.4, "rho_max": 100 * s})
    if workdir:
        os.makedirs(workdir, exist_ok=True)
        with open(os.path.join(workdir, "mock_result.json"), "w", encoding="utf-8") as f:
            json.dump({"design": d, "fidelity": fidelity, **res}, f)
    res["runtime_s"] = time.time() - t0
    return res
