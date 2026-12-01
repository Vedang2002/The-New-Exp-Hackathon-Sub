"""'What matters' map: which design knobs drive rhoR, per wavelength, from runs we already have (no new simulations).

Random-forest model of score vs knobs on all valid coarse runs of the winning design family at each wavelength,
then permutation importance (how much the model's accuracy drops when one knob is shuffled), normalised to 100%.
Log-scaled knobs (ablator_um, pusher_um, power fractions, p0_TW) enter as log10.

python -m fusion.importance            -> prints the table, writes runs/importance.json
"""
from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path

import numpy as np
from sklearn.ensemble import RandomForestRegressor
from sklearn.inspection import permutation_importance
from sklearn.model_selection import cross_val_score

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "runs" / "fusion.db"
LOG = {"ablator_um", "pusher_um", "p1_frac", "p2_frac", "p0_TW"}
WORDS = {"r_fuel_um": "fuel radius", "ablator_um": "Be shell thickness", "pusher_um": "tungsten thickness",
         "p_peak_TW": "peak power", "p1_frac": "step-1 power", "p2_frac": "step-2 power", "t1_ns": "step-1 duration",
         "t2_ns": "step-2 duration", "rise_ns": "rise time", "p0_TW": "ramp start power", "tc_ns": "ramp timescale",
         "beta": "ramp steepness"}
GROUPS = {351: ("ramp + tungsten", ("rp351", "rp351b")),
          527: ("3-step + tungsten", ("pw527",)),
          1053: ("3-step + tungsten", ("pw1053",))}


def analyse(wl: int, campaigns: tuple[str, ...], seed: int = 0) -> dict:
    con = sqlite3.connect(DB, timeout=60)
    q = "SELECT params, score FROM runs WHERE status='ok' AND fidelity='coarse' AND campaign IN (%s)" % \
        ",".join("?" * len(campaigns))
    rows = [(json.loads(p), s) for p, s in con.execute(q, campaigns)]
    keys = [k for k in WORDS if all(k in p and isinstance(p[k], (int, float)) for p, _ in rows)]
    keys = [k for k in keys if len({round(p[k], 6) for p, _ in rows}) > 3]  # drop fixed knobs
    X = np.array([[math.log10(p[k]) if k in LOG else p[k] for k in keys] for p, _ in rows], float)
    y = np.array([s for _, s in rows], float)
    rf = RandomForestRegressor(n_estimators=300, min_samples_leaf=2, random_state=seed, n_jobs=1)
    r2 = float(cross_val_score(rf, X, y, cv=5, scoring="r2").mean())
    rf.fit(X, y)
    pi = permutation_importance(rf, X, y, n_repeats=10, random_state=seed, n_jobs=1)
    imp = np.clip(pi.importances_mean, 0, None)
    share = imp / imp.sum() if imp.sum() > 0 else imp
    order = np.argsort(-share)
    return {"wavelength_nm": wl, "runs": len(y), "model_cv_r2": round(r2, 3),
            "knobs": [{"knob": keys[i], "words": WORDS[keys[i]], "share_pct": round(100 * float(share[i]), 1)}
                      for i in order]}


def main():
    out = []
    for wl, (fam, camps) in GROUPS.items():
        r = analyse(wl, camps)
        r["family"] = fam
        out.append(r)
        print(f"\n{wl} nm · {fam} · {r['runs']} runs · model fit R² = {r['model_cv_r2']}")
        for k in r["knobs"]:
            print(f"   {k['words']:20s} {k['share_pct']:5.1f}%  " + "█" * int(round(k["share_pct"] / 2.5)))
    (ROOT / "runs" / "importance.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
