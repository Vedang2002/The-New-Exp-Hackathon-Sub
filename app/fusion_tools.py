"""Fusion design search, seen from the app: read the campaign database, launch campaigns in the background.

The search engine lives in fusion/ (campaign.py writes runs/fusion.db). Here we only READ that database and
start `python -m fusion.campaign ...` as detached processes. All numbers are computed in Python.
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from .tools import tool

ROOT = Path(__file__).resolve().parent.parent
RUNS = Path(os.getenv("FUSION_RUNS_DIR", ROOT / "runs"))
DB = Path(os.getenv("FUSION_DB", RUNS / "fusion.db"))
SIM = os.getenv("FUSION_SIM", "real")          # mock for offline demos / tests
WORKERS = int(os.getenv("FUSION_WORKERS", "4"))
APPROVAL_ABOVE_RUNS = int(os.getenv("FUSION_APPROVAL_ABOVE_RUNS", "20"))
EXPLORE = ("sobol", "bo", "random", "human", "warm")
PROPOSER_WORDS = {"sobol": "space-filling start", "bo": "model's pick", "random": "random", "human": "physicist",
                  "warm": "from other wavelength", "robustness": "robustness check", "rerun": "exact re-run"}


# ----------------------------------------------------------------------------------- reading
def _rows(sql: str, args: tuple = ()) -> list[dict]:
    if not DB.exists():
        return []
    with sqlite3.connect(DB, timeout=10) as c:
        c.row_factory = sqlite3.Row
        out = []
        for r in c.execute(sql, args).fetchall():
            r = dict(r)
            for k in ("params", "violations", "metrics"):
                if k in r:
                    r[k] = json.loads(r[k]) if r[k] else ([] if k == "violations" else {})
            out.append(r)
        return out


def _active(campaign: str, rows: list[dict]) -> bool:
    """Running = simulations in flight, or the campaign log was written in the last 2 minutes."""
    if any(r["status"] == "pending" for r in rows):
        return True
    log = RUNS / f"{campaign}.log"
    return log.exists() and time.time() - log.stat().st_mtime < 120


def campaigns() -> list[dict]:
    names = [r["campaign"] for r in _rows("SELECT DISTINCT campaign FROM runs ORDER BY campaign")]
    out = []
    for name in names:
        rows = _rows("SELECT id, wavelength_nm, proposer, fidelity, status, score, runtime_s, created_at "
                     "FROM runs WHERE campaign=? ORDER BY id", (name,))
        counts = {s: sum(r["status"] == s for r in rows) for s in ("ok", "invalid", "failed", "pending")}
        explore = [r for r in rows if r["fidelity"] == "coarse" and r["proposer"] in EXPLORE and r["status"] != "pending"]
        curve, best = [], None
        for i, r in enumerate(explore, 1):
            if r["status"] == "ok" and (best is None or r["score"] > best):
                best = r["score"]
            curve.append([i, best])
        ok = [r for r in rows if r["status"] == "ok"]
        top = max(ok, key=lambda r: r["score"]) if ok else None
        scoring = [r for r in ok if r["fidelity"] == "scoring"]
        done_rt = [r["runtime_s"] for r in rows if r["status"] in ("ok", "failed") and r["runtime_s"]]
        props = {r["proposer"] for r in rows}
        out.append({
            "campaign": name, "wavelength_nm": rows[0]["wavelength_nm"] if rows else None,
            "method": "random" if "random" in props and "bo" not in props else "bayesian",
            "runs": len(rows), "counts": counts, "explored": len(explore),
            "valid_fraction": round((counts["ok"] + counts["failed"]) / max(1, len(rows) - counts["pending"]), 3),
            "best_score": top["score"] if top else None, "best_run": top["id"] if top else None,
            "best_fidelity": top["fidelity"] if top else None,
            "best_scoring": max((r["score"] for r in scoring), default=None),
            "median_runtime_s": round(sorted(done_rt)[len(done_rt) // 2], 1) if done_rt else None,
            "last_update": rows[-1]["created_at"] if rows else None,
            "running": _active(name, rows), "curve": curve})
    return out


def runs(campaign: str | None = None, limit: int = 50, order: str = "score", wavelength: int | None = None) -> list[dict]:
    where, args = [], []
    if campaign:
        where.append("campaign=?")
        args.append(campaign)
    if wavelength:
        where.append("wavelength_nm=?")
        args.append(int(wavelength))
    sql = "SELECT * FROM runs" + (" WHERE " + " AND ".join(where) if where else "")
    sql += " ORDER BY (score IS NULL), score DESC, id DESC" if order == "score" else " ORDER BY id DESC"
    out = []
    for r in _rows(sql + " LIMIT ?", (*args, int(limit))):
        m = r["metrics"]
        out.append({"id": r["id"], "campaign": r["campaign"], "wavelength_nm": r["wavelength_nm"],
                    "proposer": r["proposer"], "proposed_by": PROPOSER_WORDS.get(r["proposer"], r["proposer"]),
                    "fidelity": r["fidelity"], "status": r["status"], "score": r["score"],
                    "runtime_s": r["runtime_s"], "created_at": r["created_at"], "params": r["params"],
                    "violations": r["violations"],
                    "key_metrics": {k: m.get(k) for k in ("t_peak_ns", "absorbed_fraction", "rho_max_g_cc",
                                                          "adiabat_at_peak", "v_implo_max_kms") if k in m},
                    "warnings": m.get("warnings", [])})
    return out


def _pulse_table(t: list, p: list) -> dict:
    """Piecewise-linear pulse -> segments with energy (1 TW x 1 ns = 1 kJ)."""
    segs, total = [], 0.0
    for i in range(len(t) - 1):
        e = 0.5 * (p[i] + p[i + 1]) * (t[i + 1] - t[i])
        total += e
        segs.append({"from_ns": round(t[i], 4), "to_ns": round(t[i + 1], 4), "p_start_TW": round(p[i], 4),
                     "p_end_TW": round(p[i + 1], 4), "energy_kJ": round(e, 2)})
    return {"segments": segs, "total_energy_kJ": round(total, 1), "end_ns": t[-1] if t else None,
            "peak_TW": max(p) if p else None}


def run_detail(run_id: int, campaign: str | None = None, max_points: int = 400) -> dict | None:
    rows = _rows("SELECT * FROM runs WHERE id=?" + (" AND campaign=?" if campaign else ""),
                 (int(run_id), campaign) if campaign else (int(run_id),))
    if not rows:
        return None
    r = rows[0]
    m = dict(r["metrics"])
    summ = RUNS / r["campaign"] / str(r["id"]) / "summary.json"
    series = None
    if summ.exists():
        s = json.loads(summ.read_text(encoding="utf-8"))
        m = {**s.get("metrics", {}), **m}
        sr = s.get("series") or {}
        t, rr = sr.get("t_ns") or [], sr.get("rhoR") or []
        if t and rr:
            step = max(1, len(t) // max_points)
            i_pk = max(range(len(rr)), key=rr.__getitem__)
            series = {"t_ns": t[::step], "rhoR": rr[::step], "peak_rhoR": rr[i_pk], "t_at_peak_ns": t[i_pk]}
    t, p = m.pop("pulse_t_ns", None), m.pop("pulse_p_TW", None)
    return {"id": r["id"], "campaign": r["campaign"], "wavelength_nm": r["wavelength_nm"],
            "proposer": r["proposer"], "proposed_by": PROPOSER_WORDS.get(r["proposer"], r["proposer"]),
            "fidelity": r["fidelity"], "status": r["status"], "score": r["score"], "runtime_s": r["runtime_s"],
            "params": r["params"], "violations": r["violations"], "warnings": m.pop("warnings", []),
            "metrics": m, "pulse": ({"t_ns": t, "p_TW": p, **_pulse_table(t, p)} if t and p else None),
            "rhoR_series": series, "parent_id": r.get("parent_id")}


def family(campaign: str) -> str:
    """Plain-language design family from the campaign naming used today."""
    if campaign.startswith("rp"):
        return "ramp + tungsten"
    if campaign.startswith(("pw", "pusher")):
        return "3-step + tungsten"
    if campaign.startswith("al"):
        return "aluminium ablator"
    if "ramp" in campaign:
        return "ramp pulse"
    return "3-step pulse"


def journey() -> dict:
    """Per wavelength: every coarse simulation in the order it ran (all campaigns), the best rhoR so far, and the
    moments a new design family took the lead (for annotations)."""
    out = {}
    rows = _rows("SELECT id, campaign, wavelength_nm, status, score FROM runs "
                 "WHERE fidelity='coarse' AND status != 'pending' ORDER BY id")
    for wl in (351, 527, 1053):
        n, best, fam, xs, ys, marks = 0, None, None, [], [], []
        for r in (r for r in rows if r["wavelength_nm"] == wl):
            n += 1
            if r["status"] == "ok" and r["score"] is not None and (best is None or r["score"] > best):
                f = family(r["campaign"])
                if fam is not None and f != fam and best is not None:
                    marks.append({"n": n, "best": round(r["score"], 4), "family": f, "from": round(best, 4)})
                best, fam = r["score"], f
            if best is not None:
                xs.append(n)
                ys.append(round(best, 4))
        out[str(wl)] = {"n": xs, "best": ys, "milestones": marks, "family": fam, "final": ys[-1] if ys else None,
                        "simulations": n}
    return out


def benchmark() -> dict | None:
    """runs/benchmark.csv (mock test function: Bayesian optimisation vs random search)."""
    path = RUNS / "benchmark.csv"
    if not path.exists():
        return None
    import pandas as pd
    df = pd.read_csv(path)
    mean = df.groupby(["method", "n_runs"])["best_so_far"].agg(["mean", "min", "max"]).reset_index()
    curves = {m: {"n_runs": g["n_runs"].tolist(), "mean": g["mean"].round(4).tolist(),
                  "min": g["min"].round(4).tolist(), "max": g["max"].round(4).tolist()}
              for m, g in mean.groupby("method")}
    last = int(df["n_runs"].max())
    final = {m: round(float(g[g.n_runs == last]["best_so_far"].mean()), 4) for m, g in df.groupby("method")}
    return {"note": "mock test function, not physics", "seeds": int(df["seed"].nunique()), "budget": last,
            "curves": curves, "final_mean_best": final}


# ----------------------------------------------------------------------------------- launching
def _check_name(campaign: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", campaign or ""):
        raise ValueError("campaign name: 1-40 letters, digits, _ or -")
    return campaign


def _explored(campaign: str) -> int:
    return len([r for r in _rows("SELECT proposer, fidelity, status FROM runs WHERE campaign=?", (campaign,))
                if r["fidelity"] == "coarse" and r["proposer"] in EXPLORE and r["status"] != "pending"])


def _busy(campaign: str) -> bool:
    return _active(campaign, _rows("SELECT status FROM runs WHERE campaign=?", (campaign,)))


SPACES = {"steps": "fusion/space.json", "ramp": "fusion/space_ramp.json", "pusher": "fusion/space_pusher.json",
          "ramp_pusher": "fusion/space_ramp_pusher.json"}


def _launch(campaign: str, args: list[str], run_id: int, pulse_family: str = "steps") -> dict:
    cmd = [sys.executable, "-m", "fusion.campaign", "--campaign", campaign, "--db", str(DB), *args]
    RUNS.mkdir(parents=True, exist_ok=True)
    log = RUNS / f"{campaign}.log"
    flags = {}
    if os.name == "nt":
        flags["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        flags["start_new_session"] = True
    with open(log, "a", encoding="utf-8") as f:
        p = subprocess.Popen(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             env={**os.environ, "PYTHONUTF8": "1", "FUSION_SPACE": str(ROOT / SPACES[pulse_family])},
                             **flags)
    shown = f"[{pulse_family}] " + " ".join(cmd[1:])
    return {"started": True, "pid": p.pid, "campaign": campaign, "command": shown, "log": str(log.relative_to(ROOT))
            if log.is_relative_to(ROOT) else str(log), "launched_by_agent_run": run_id,
            "note": "Runs in the background. Check progress with fusion_leaderboard; coarse runs take ~15-30 s each."}


def _space_args(wavelength: int, fix: list | None, bounds: list | None, free: list | None,
                pulse_family: str = "steps") -> list[str]:
    from fusion.space import Space, load_config, parse_overrides
    if pulse_family not in SPACES:
        raise ValueError(f"pulse_family must be one of {list(SPACES)}")
    # validates names and bounds against the chosen pulse family's search space before launching
    Space(int(wavelength), parse_overrides(fix, bounds, free), config=load_config(ROOT / SPACES[pulse_family]))
    out = []
    for flag, vals in (("--fix", fix), ("--bounds", bounds), ("--free", free)):
        for v in vals or []:
            out += [flag, str(v)]
    return out


# ----------------------------------------------------------------------------------- agent tools
@tool("Fusion leaderboard: the best simulated designs (rhoR in g/cm^2, higher = more compression) and, per "
      "campaign, runs done, valid/invalid/crashed counts, best score and whether it is still running. "
      "Optionally filter by wavelength (351, 527, 1053) or campaign.",
      {"properties": {"wavelength": {"type": "integer", "enum": [351, 527, 1053]},
                      "campaign": {"type": "string"}, "k": {"type": "integer", "description": "top designs (default 8)"}}})
def fusion_leaderboard(run_id, wavelength: int | None = None, campaign: str | None = None, k: int = 8):
    cs = [c for c in campaigns() if (not wavelength or c["wavelength_nm"] == int(wavelength))
          and (not campaign or c["campaign"] == campaign)]
    for c in cs:
        c["best_so_far_at"] = {n: v for n, v in c.pop("curve") if n in (10, 20, 40, 60, 100, 150) or n == c["explored"]}
    top = [r for r in runs(campaign, int(k), "score", wavelength) if r["status"] == "ok"]
    for r in top:
        r.pop("created_at", None)
    return {"campaigns": cs, "top_designs": top, "units": {"score": "rhoR g/cm^2", "params": "um, TW, ns"}}


@tool("Full detail of one simulated design: parameters, laser pulse table (segments with energy), physics "
      "metrics (peak time, radius at peak, absorbed fraction, adiabat, max density, implosion velocity), "
      "rhoR(t) peak and the simulator's physics warnings.",
      {"properties": {"design_id": {"type": "integer", "description": "run id from the leaderboard"}},
       "required": ["design_id"]})
def fusion_run_details(run_id, design_id):
    d = run_detail(int(design_id))
    if not d:
        return {"error": f"no simulated design with id {design_id}"}
    if d["rhoR_series"]:  # the model gets the peak, not 400 points
        s = d.pop("rhoR_series")
        d["rhoR_peak"] = {"rhoR": s["peak_rhoR"], "t_ns": s["t_at_peak_ns"]}
    if d["pulse"]:
        d["pulse"] = {k: v for k, v in d["pulse"].items() if k not in ("t_ns", "p_TW")}
    return d


@tool("Start a design-search campaign in the background (Bayesian optimisation by default) at one wavelength. "
      "Turn the hypothesis into settings: fix (e.g. ['ablator_material=Be']), bounds (e.g. "
      "['ablator_um=40:120', 'p1_frac=0.005:0.03']), free (un-fix a default, e.g. ['ablator_material']). "
      "Budget = total simulations for this campaign (resumes if it exists). pulse_family picks the laser pulse "
      "shape: 'steps' (3-step: p_peak_TW, p1_frac, p2_frac, t1_ns, t2_ns, rise_ns), 'ramp' (smooth Kidder-type "
      "ramp P=p0/(1-(t/tc)^2)^beta: p0_TW, tc_ns, beta, p_peak_TW) or 'pusher' (3-step plus a tungsten layer "
      "pusher_um between fuel and ablator) or 'ramp_pusher' (ramp pulse plus the tungsten pusher_um layer). Common: r_fuel_um, ablator_material, ablator_um. "
      "warm_from only works between campaigns of the same pulse_family.",
      {"properties": {"wavelength": {"type": "integer", "enum": [351, 527, 1053]},
                      "pulse_family": {"type": "string", "enum": ["steps", "ramp", "pusher", "ramp_pusher"]},
                      "budget": {"type": "integer"}, "campaign": {"type": "string", "description": "short name, e.g. h527_gentle_foot"},
                      "mode": {"type": "string", "enum": ["bo", "random"]},
                      "fix": {"type": "array", "items": {"type": "string"}},
                      "bounds": {"type": "array", "items": {"type": "string"}},
                      "free": {"type": "array", "items": {"type": "string"}},
                      "warm_from": {"type": "string", "description": "campaign whose best designs seed this one"},
                      "reason": {"type": "string", "description": "the hypothesis being tested, for the approver"}},
       "required": ["wavelength", "budget", "campaign", "reason"]},
      needs_approval=lambda a: int(a.get("budget", 0)) > APPROVAL_ABOVE_RUNS)
def fusion_start_campaign(run_id, wavelength, budget, campaign, mode="bo", fix=None, bounds=None, free=None,
                          warm_from=None, reason="", pulse_family="steps"):
    _check_name(campaign)
    if _busy(campaign):
        return {"error": f"campaign {campaign} is still running; pick a new name or wait"}
    args = ["--wavelength", str(int(wavelength)), "--budget", str(int(budget)), "--workers", str(WORKERS),
            "--sim", SIM, "--mode", mode, *_space_args(wavelength, fix, bounds, free, pulse_family)]
    if warm_from:
        args += ["--warm", warm_from]
    return {**_launch(campaign, args, run_id, pulse_family), "already_done": _explored(campaign),
            "budget": int(budget), "pulse_family": pulse_family}


@tool("Simulate specific designs a physicist wrote down (each a dict; missing parameters take the middle of "
      "the search space). Checks the laser rules first without simulating and reports any broken rule.",
      {"properties": {"wavelength": {"type": "integer", "enum": [351, 527, 1053]},
                      "designs": {"type": "array", "items": {"type": "object"}},
                      "campaign": {"type": "string", "description": "default: physicist_<wavelength>"},
                      "reason": {"type": "string"}},
       "required": ["wavelength", "designs", "reason"]},
      needs_approval=lambda a: len(a.get("designs") or []) > APPROVAL_ABOVE_RUNS)
def fusion_run_designs(run_id, wavelength, designs, campaign=None, reason=""):
    campaign = _check_name(campaign or f"physicist_{int(wavelength)}")
    if _busy(campaign):
        return {"error": f"campaign {campaign} is still running; wait or use another name"}
    from fusion.space import Space
    sp = Space(int(wavelength))
    try:
        from fusion.runner import precheck
    except ImportError:
        precheck = None
    checked, keep = [], []
    for d in designs:
        full = {**sp.decode([0.5] * sp.dim), **d, "wavelength_nm": int(wavelength)}
        broken = precheck(full) if precheck else []
        checked.append({"design": full, "rules_broken": broken})
        if not broken:
            keep.append(d)
    if not keep:
        return {"started": False, "checked": checked, "note": "every design breaks a rule; nothing simulated"}
    path = RUNS / "human" / f"{campaign}_{int(time.time())}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(keep, indent=1), encoding="utf-8")
    args = ["--wavelength", str(int(wavelength)), "--budget", str(_explored(campaign) + len(keep)),
            "--workers", str(WORKERS), "--sim", SIM, "--human", str(path)]
    return {**_launch(campaign, args, run_id), "checked": checked, "simulating": len(keep)}


@tool("Robustness check of one design: re-simulate it n times with laser powers and timings jittered by "
      "+-rel (default 5%) and report how much rhoR moves. A design whose score collapses is not trustworthy.",
      {"properties": {"design_id": {"type": "integer", "description": "run id from the leaderboard"},
                      "rel": {"type": "number"}, "n": {"type": "integer"}}, "required": ["design_id"]},
      needs_approval=lambda a: int(a.get("n", 8)) > APPROVAL_ABOVE_RUNS)
def fusion_robustness(run_id, design_id, rel=0.05, n=8):
    d = _rows("SELECT campaign, wavelength_nm, status FROM runs WHERE id=?", (int(design_id),))
    if not d:
        return {"error": f"no simulated design with id {design_id}"}
    if d[0]["status"] != "ok":
        return {"error": f"design {design_id} has status {d[0]['status']}; only valid designs can be checked"}
    return _launch(d[0]["campaign"], ["--wavelength", str(d[0]["wavelength_nm"]), "--workers", str(WORKERS),
                                      "--sim", SIM, "--robustness", str(int(design_id)), "--rel", str(float(rel)),
                                      "--n-robust", str(int(n))], run_id)


@tool("Re-run the k best designs of a campaign at the organisers' exact scoring resolution (~90 s each). "
      "Use before claiming a final design.",
      {"properties": {"campaign": {"type": "string"}, "k": {"type": "integer"},
                      "reason": {"type": "string"}}, "required": ["campaign", "reason"]},
      needs_approval=True)
def fusion_rerun_top(run_id, campaign, k=3, reason=""):
    _check_name(campaign)
    wl = _rows("SELECT wavelength_nm FROM runs WHERE campaign=? LIMIT 1", (campaign,))
    if not wl:
        return {"error": f"no campaign {campaign}"}
    return _launch(campaign, ["--wavelength", str(wl[0]["wavelength_nm"]), "--workers", str(WORKERS),
                              "--sim", SIM, "--rerun-top", str(int(k)), "--fidelity", "scoring"], run_id)
