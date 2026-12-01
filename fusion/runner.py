"""Run one design through MULTI-IFE and score it. Contract used by fusion/campaign.py:

evaluate(design, fidelity="coarse", workdir=None) -> {"status": "ok"|"invalid"|"failed", "score", "violations",
                                                      "metrics", "runtime_s"}
precheck(design) -> list[str]   (rule violations, no simulation)

CLI:  python -m fusion.runner design.json [--fidelity coarse|medium|scoring] [--workdir DIR] [--keep]
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import multi_io, pulse as pulse_mod, rules as rules_mod, score as score_mod

MULTI_HOME = Path(os.getenv("MULTI_HOME", Path(__file__).resolve().parents[2] / "multi-ife"))
TABLE_DIRS = [MULTI_HOME / "standalone" / "tables", MULTI_HOME / "tables_extra"]


def precheck(design: dict) -> list[str]:
    rules = rules_mod.load()
    v = rules_mod.design_violations(design, rules)
    if v:
        return v
    return pulse_mod.build(design, rules)["violations"]


def _find_table(name: str) -> Path:
    for d in TABLE_DIRS:
        if (d / name).exists():
            return d / name
    raise FileNotFoundError(f"table {name} not found in {TABLE_DIRS}")


def prepare(design: dict, fidelity: str, workdir: Path) -> tuple[dict, dict, dict]:
    """Write fort.12 and copy tables into workdir. Returns (pulse, info, fid)."""
    rules = rules_mod.load()
    fid = rules["fidelities"][fidelity]
    pulse = pulse_mod.build(design, rules)
    text, info = multi_io.write_input(design, pulse, rules, fid)
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "fort.12").write_text(text, encoding="ascii", newline="\n")
    (workdir / "tables").mkdir(exist_ok=True)
    for name in multi_io.table_files(design):
        dst = workdir / "tables" / name
        if not dst.exists():
            shutil.copyfile(_find_table(name), dst)
    return pulse, info, fid


def evaluate(design: dict, fidelity: str = "coarse", workdir: str | None = None, keep_output: bool = False) -> dict:
    t0 = time.time()
    rules = rules_mod.load()
    out = {"status": "invalid", "score": None, "violations": [], "metrics": {}, "runtime_s": 0.0}
    viol = precheck(design)
    if viol:
        out["violations"] = viol
        return out
    wd = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="multi_"))
    pulse, info, fid = prepare(design, fidelity, wd)
    m = out["metrics"]
    m.update({"fidelity": fidelity, "n_cells": info["n_total"], "nreduce": info["nreduce"],
              "peak_TW": pulse["peak_TW"], "pulse_end_ns": pulse["t_end_ns"], "pulse_energy_kJ": pulse["energy_kJ"],
              "R0_um": info["R0_cm"] * 1e4, "m_dt_mg": info["m_dt_g"] * 1e3, "pulse_t_ns": pulse["t_ns"],
              "pulse_p_TW": pulse["p_TW"], "notes": pulse["notes"]})
    m["warnings"] = rules_mod.physics_warnings(design, pulse, info, rules)
    exe = MULTI_HOME / fid["binary"]
    try:
        with open(wd / "screen.txt", "w") as so:
            proc = subprocess.run([str(exe)], cwd=wd, stdout=so, stderr=subprocess.STDOUT,
                                  timeout=fid["timeout_s"])
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        rc = "timeout"
    out["runtime_s"] = round(time.time() - t0, 2)
    f10 = wd / "fort.10"
    if not f10.exists() or f10.stat().st_size == 0:
        out["status"] = "failed"
        out["violations"] = [f"MULTI produced no output (exit {rc}): " + _tail(wd / "screen.txt")]
        return out
    try:
        res = score_mod.score_run(multi_io.read_fort10(f10), info)
    except Exception as e:  # malformed / partial output
        out["status"] = "failed"
        out["violations"] = [f"could not score output (exit {rc}): {e}"]
        return out
    series = res.pop("series")
    m.update(res)
    budget = float(design.get("energy_override_kJ") or rules["lasers"][str(int(design["wavelength_nm"]))]["energy_kJ"])
    if design.get("energy_override_kJ"):
        m["analysis_only"] = True
    if res["laser_kJ"] > budget * (1 + 1e-6):
        # MULTI integrates energy as power*dt, which overshoots on steep ramps by a few 0.1%. During the search a
        # <1% overshoot is kept (submit.py trims the pulse until MULTI's own number is under budget); never at scoring.
        msg = f"MULTI reports {res['laser_kJ']:.1f} kJ > budget {budget:.0f} kJ"
        if fidelity != "scoring" and res["laser_kJ"] <= budget * 1.01:
            m["warnings"].append(msg + " (trim needed before submission)")
        else:
            out["violations"].append(msg)
    if rc != 0 or res["t_end_sim_ns"] < rules["texit_ns"] * 0.999:
        out["status"] = "failed"
        out["violations"].append(f"simulation stopped at {res['t_end_sim_ns']:.2f} ns (exit {rc}): "
                                 + _tail(wd / "screen.txt"))
        m["partial_score"] = res["score"]
    elif out["violations"]:
        out["status"] = "invalid"
    else:
        out["status"] = "ok"
        out["score"] = res["score"]
    (wd / "summary.json").write_text(json.dumps({"design": design, **out, "series": series}, indent=1))
    if not keep_output:
        f10.unlink(missing_ok=True)
        (wd / "fort.11").unlink(missing_ok=True)
        shutil.rmtree(wd / "tables", ignore_errors=True)
    out["runtime_s"] = round(time.time() - t0, 2)
    return out


def _tail(p: Path, n: int = 3) -> str:
    try:
        return " | ".join(p.read_text(errors="replace").strip().splitlines()[-n:])
    except OSError:
        return ""


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("design")
    ap.add_argument("--fidelity", default="coarse")
    ap.add_argument("--workdir")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    d = json.loads(Path(a.design).read_text())
    r = evaluate(d, a.fidelity, a.workdir, keep_output=a.keep)
    r["metrics"].pop("pulse_t_ns", None), r["metrics"].pop("pulse_p_TW", None)
    print(json.dumps(r, indent=1))
    sys.exit(0 if r["status"] == "ok" else 1)
