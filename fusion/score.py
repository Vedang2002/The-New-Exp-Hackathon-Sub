"""The organisers' objective, computed exactly as the brief defines it.

rhoR(R, t) = 3 M(R) / (4 pi R^2), M(R) = DT mass inside radius R,
with R <= DT radius and M(R) >= 50% of the DT mass. Score = max over R and t.
MULTI is Lagrangian: interface j always encloses the same mass CMI[j]; its radius at time t is X[t, j].
"""
from __future__ import annotations

import numpy as np


def rhor_series(X: np.ndarray, cmi: np.ndarray, ni: np.ndarray, n_dt: int, m_dt: float):
    """Per frame: best rhoR and the interface that gives it. X: [Nt, m] radii (cm) of saved interfaces."""
    ok = (ni <= n_dt + 1) & (cmi >= 0.5 * m_dt * (1 - 1e-9)) & (cmi > 0)
    if not ok.any():
        raise ValueError("no saved interface inside the DT encloses >= 50% of its mass")
    Xs, ms, idx = X[:, ok], cmi[ok], np.flatnonzero(ok)
    with np.errstate(divide="ignore", invalid="ignore"):
        val = 3.0 * ms[None, :] / (4.0 * np.pi * Xs ** 2)
    val[~np.isfinite(val)] = -np.inf
    j = np.argmax(val, axis=1)
    return val[np.arange(len(j)), j], idx[j]


def score_run(out: dict, info: dict) -> dict:
    """out = multi_io.read_fort10(...), info = multi_io.write_input(...)[1]."""
    X = out["vectors"]["X"]
    st = out["static"]
    cmi, ni = st["CMI"], st["NI"].astype(int)
    t_ns = out["scalars"]["TIME"] * 1e9
    series, jbest = rhor_series(X, cmi, ni, info["n_dt"], info["m_dt_g"])
    k = int(np.argmax(series))
    rho = out["vectors"].get("R")
    laser_kJ = float(out["scalars"]["LASER"][-1]) * 1e-10   # erg -> kJ
    absorbed_kJ = float(out["scalars"]["DELAS"][-1]) * 1e-10
    res = {
        "score": float(series[k]),
        "t_peak_ns": float(t_ns[k]),
        "R_at_peak_um": float(X[k, jbest[k]] * 1e4),
        "mass_fraction_at_peak": float(cmi[jbest[k]] / info["m_dt_g"]),
        "laser_kJ": laser_kJ,
        "absorbed_kJ": absorbed_kJ,
        "absorbed_fraction": absorbed_kJ / laser_kJ if laser_kJ > 0 else None,
        "t_end_sim_ns": float(t_ns[-1]),
        "frames": int(out["frames"]),
        "rho_max_g_cc": float(np.nanmax(rho[k])) if rho is not None else None,
        "peak_at_last_frame": bool(k == len(series) - 1),
    }
    if "RHORDT" in out["scalars"]:
        res["line_rhor_at_peak"] = float(out["scalars"]["RHORDT"][k])
    if "ALPHA" in out["scalars"]:
        res["adiabat_at_peak"] = float(out["scalars"]["ALPHA"][k])
    if "VIMPLO" in out["scalars"]:
        res["v_implo_max_kms"] = float(np.nanmax(np.abs(out["scalars"]["VIMPLO"])) * 1e-5)
    # compact time series for plots (<= 400 points)
    step = max(1, len(t_ns) // 400)
    res["series"] = {"t_ns": t_ns[::step].round(4).tolist(), "rhoR": series[::step].round(5).tolist()}
    return res
