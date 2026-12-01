"""Make a submission: final MULTI-IFE input at the organisers' scoring zoning, re-run it with the standard build,
and check the input file independently (parsing it back like an organiser would).

python -m fusion.submit --campaign w351 --run-id 42          # export + verify a run from runs/fusion.db
python -m fusion.submit --design d.json                       # export + verify a design file
python -m fusion.submit --check submission/351nm/design_351nm.input
"""
from __future__ import annotations

import json
import math
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from . import multi_io, pulse as pulse_mod, rules as rules_mod, runner

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = ("polystyrene", "ch", "hdc", "diamond", "plastic")


def parse_namelists(text: str) -> list[tuple[str, dict]]:
    """Minimal Fortran namelist reader for our own files: [(block, {key: value or [values]})]."""
    clean = "\n".join(line.split("!")[0] for line in text.splitlines())
    out = []
    for name, body in re.findall(r"&(\w+)(.*?)\n\s*/", clean, flags=re.S):
        kv = {}
        for key, val in re.findall(r"(\w+)\s*=\s*(.*?)(?=,\s*\w+\s*=|,?\s*$)", body.strip(), flags=re.S):
            items = [v.strip().strip("'\"") for v in val.replace("\n", " ").split(",") if v.strip()]
            conv = []
            for v in items:
                try:
                    conv.append(float(v.lower().replace("d", "e")))
                except ValueError:
                    conv.append(v)
            kv[key.lower()] = conv if len(conv) > 1 else conv[0]
        out.append((name.lower(), kv))
    return out


def check_input(text: str, wavelength_nm: int) -> dict:
    """Every rule from the brief we can check from the input file alone."""
    rules = rules_mod.load()
    v, info = [], {}
    blocks = parse_namelists(text)
    par = next(b for n, b in blocks if n == "parameters")
    layers = [b for n, b in blocks if n == "layer"]
    mats = [b for n, b in blocks if n == "material"]
    p3d = next(b for n, b in blocks if n == "pulse_3d")
    shp = next(b for n, b in blocks if n == "pulse_shape")
    for k, want in rules["fixed_parameters"].items():
        if abs(float(par.get(k, -999)) - want) > 1e-12:
            v.append(f"parameters.{k} = {par.get(k)} (must be {want})")
    if float(par.get("betar", 0)) != 0 or float(par.get("trad", 0)) != 0:
        v.append("radiation bath must be off (betar = trad = 0)")
    if abs(float(par["texit"]) * 1e9 - rules["texit_ns"]) > 1e-6:
        v.append(f"texit = {par['texit']} (must be 100 ns)")
    # target: solid DT sphere at the centre, then ablators; no gas, no gaps, no material inside the DT
    if not layers or layers[0]["material"] != "DT":
        v.append("first (central) layer must be DT")
    if any(l["material"] == "DT" for l in layers[1:]):
        v.append("DT must be one solid sphere (single central layer)")
    if layers and abs(float(layers[0]["r0"]) - rules["dt_density"]) > 1e-6:
        v.append(f"DT density {layers[0]['r0']} is not cryogenic ice {rules['dt_density']}")
    for m in mats:
        if any(f == str(m.get("name", "")).lower() for f in FORBIDDEN) or "75901" in json.dumps(m):
            v.append(f"forbidden ablator material {m.get('name')}")
    n_dt = int(layers[0]["nc"])
    if n_dt != rules["scoring_zoning"]["n_dt"] or float(layers[0].get("zonpar", 1)) != 1.0:
        v.append(f"DT zoning {n_dt} cells / zonpar {layers[0].get('zonpar')} (scoring: 400 uniform)")
    if int(par.get("nfuel", -1)) != n_dt:
        v.append("nfuel must equal the number of DT cells")
    for l in layers[1:]:
        cell_um = float(l["thick"]) * 1e4 / int(l["nc"])
        if cell_um > rules["scoring_zoning"]["ablator_cell_um_max"] + 1e-9:
            v.append(f"ablator {l['material']} cells {cell_um:.3f} um > 0.15 um")
    R0 = sum(float(l["thick"]) for l in layers)
    info["R0_um"] = R0 * 1e4
    info["r_dt_um"] = float(layers[0]["thick"]) * 1e4
    info["layers"] = [(l["material"], round(float(l["thick"]) * 1e4, 3)) for l in layers]
    beam = rules["beam"]
    for k, want in (("itype", 4), ("nr", beam["nr"]), ("bexp", beam["bexp"]), ("pimax", 1e19), ("pitime", 1e-9)):
        if abs(float(p3d.get(k, -1)) - want) > 1e-9 * max(1, abs(want)):
            v.append(f"pulse_3d.{k} = {p3d.get(k)} (must be {want})")
    for k, ratio in (("fwhm", beam["fwhm_over_R0"]), ("rmax", beam["rmax_over_R0"])):
        if abs(float(p3d[k]) - ratio * R0) > 1e-6 * R0:
            v.append(f"pulse_3d.{k} = {p3d[k]} cm (must be {ratio} * R0 = {ratio * R0:.6e})")
    wl = rules["lasers"][str(wavelength_nm)]["wl_cm"]
    if abs(float(p3d["wl"]) - wl) > 1e-12:
        v.append(f"wavelength {p3d['wl']} cm != {wl}")
    if int(shp.get("mtab", 0)) != 1 or float(shp.get("expo", 0)) != 1:
        v.append("pulse interpolation must be linear (mtab = 1, expo = 1)")
    t = [float(x) for x in shp["ttab"]]
    p = [float(x) for x in shp["ptab"]]
    if int(shp["ntab"]) != len(t):
        v.append("ntab does not match the table length")
    budget = rules["lasers"][str(wavelength_nm)]["energy_kJ"]
    v += pulse_mod.check_table(t, p, rules, budget)
    info.update({"pulse_energy_kJ": pulse_mod.energy_kJ(t, p), "peak_TW": max(p), "pulse_end_ns": t[-1],
                 "budget_kJ": budget})
    return {"violations": v, "info": info}


def trim_energy(design: dict, max_iter: int = 3) -> tuple[dict, dict]:
    """Scale the pulse until MULTI's own reported energy (scoring run) is just under budget. Returns (design, result)."""
    rules = rules_mod.load()
    budget = rules["lasers"][str(int(design["wavelength_nm"]))]["energy_kJ"]
    d = dict(design)
    res = {}
    for _ in range(max_iter):
        wd = Path(tempfile.mkdtemp(prefix="trim_"))
        res = runner.evaluate(d, "scoring", str(wd))
        rep = res["metrics"].get("laser_kJ")
        if rep is None or rep <= budget * 0.9998:
            break
        f = budget * 0.999 / rep
        pl = pulse_mod.build(d, rules)
        d = {k: v for k, v in d.items() if k not in ("pulse_t_ns", "pulse_p_TW")}
        d.update(pulse_t_ns=pl["t_ns"], pulse_p_TW=[round(x * f, 4) for x in pl["p_TW"]],
                 trimmed_from=design.get("id"), trim_factor=round(f * design.get("trim_factor", 1.0), 6))
    return d, res


def export(design: dict, outdir: Path | None = None, rerun: bool = True) -> dict:
    lam = int(design["wavelength_nm"])
    if rerun:
        design, _ = trim_energy(design)
    outdir = outdir or ROOT / "submission" / f"{lam}nm"
    if outdir.exists():
        shutil.rmtree(outdir)
    pulse, info, fid = runner.prepare(design, "scoring", outdir)
    text = (outdir / "fort.12").read_text()
    (outdir / f"design_{lam}nm.input").write_text(text, newline="\n")
    (outdir / "design.json").write_text(json.dumps(design, indent=1))
    report = {"wavelength_nm": lam, "check": check_input(text, lam)}
    if rerun:
        res = runner.evaluate(design, "scoring", str(outdir / "verify_run"), keep_output=False)
        report["scoring_run"] = {k: res[k] for k in ("status", "score", "violations", "runtime_s")}
        report["scoring_run"]["metrics"] = {k: v for k, v in res["metrics"].items()
                                            if k not in ("pulse_t_ns", "pulse_p_TW")}
        if res["metrics"].get("laser_kJ", 0) > report["check"]["info"]["budget_kJ"]:
            report["check"]["violations"].append("MULTI-reported energy exceeds the budget")
    report["valid"] = not report["check"]["violations"] and report.get("scoring_run", {}).get("status", "ok") == "ok"
    (outdir / "report.json").write_text(json.dumps(report, indent=1))
    return report


def design_from_db(campaign: str, run_id: int, db: Path = ROOT / "runs" / "fusion.db") -> dict:
    con = sqlite3.connect(db)
    row = con.execute("select params from runs where campaign=? and id=?", (campaign, run_id)).fetchone()
    if not row:
        raise SystemExit(f"run {run_id} not found in campaign {campaign}")
    return json.loads(row[0])


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--campaign")
    ap.add_argument("--run-id", type=int)
    ap.add_argument("--design")
    ap.add_argument("--check")
    ap.add_argument("--wavelength", type=int)
    ap.add_argument("--no-rerun", action="store_true")
    a = ap.parse_args()
    if a.check:
        txt = Path(a.check).read_text()
        lam = a.wavelength or int(re.search(r"(\d+)nm", a.check).group(1))
        print(json.dumps(check_input(txt, lam), indent=1))
        sys.exit(0)
    d = json.loads(Path(a.design).read_text()) if a.design else design_from_db(a.campaign, a.run_id)
    rep = export(d, rerun=not a.no_rerun)
    print(json.dumps(rep, indent=1))
    sys.exit(0 if rep["valid"] else 1)
