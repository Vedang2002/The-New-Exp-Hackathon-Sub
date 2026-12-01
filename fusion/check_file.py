"""Check ANY MULTI-IFE input file (e.g. a teammate's): re-zone to the organisers' scoring grid, run the standard build,
score with the brief's formula, and run every rule check. Nothing in the file is trusted.

python -m fusion.check_file path/to/fort.12 --wavelength 351 [--tables DIR] [--no-rezone]

--tables: folder with the tables the file references (default: ours, plus the folder next to the file).
Flags: CH (polystyrene table 75901/75902, banned), diamond-like carbon (50001001/2, close to banned HDC),
20/30 radiation-group mixing, and every rule in fusion.submit.check_input.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import multi_io, score as score_mod, submit
from .runner import MULTI_HOME, TABLE_DIRS


def rezone(text: str) -> str:
    """Set the DT layer to 400 uniform cells and every other layer to cells <= 0.15 um; nfuel = 400."""
    out, first = [], True
    for block in re.split(r"(?=&layer)", text):
        if block.startswith("&layer"):
            th = float(re.search(r"thick\s*=\s*([0-9.eEdD+-]+)", block).group(1).lower().replace("d", "e"))
            nc = 400 if first else max(1, math.ceil(th * 1e4 / 0.15 - 1e-9))
            block = re.sub(r"nc\s*=\s*\d+", f"nc = {nc}", block, count=1)
            block = re.sub(r"zonpar\s*=\s*[0-9.eE+-]+", "zonpar = 1.0", block, count=1) if first else block
            first = False
        out.append(block)
    text = "".join(out)
    return re.sub(r"nfuel\s*=\s*\d+", "nfuel = 400", text, count=1)


def flags(text: str) -> list[str]:
    f = []
    if re.search(r"\b7590[12]\b", text):
        f.append("BANNED: uses the polystyrene (CH) equation of state 75901/75902")
    if re.search(r"\b5000100[12]\b", text):
        f.append("RISK: uses the diamond-like-carbon EOS 50001001/2 (very close to the banned HDC)")
    g30 = bool(re.search(r"20keV|Tungsten2015", text))
    g20 = bool(re.search(r"planck_id\s*=\s*(10003000|50003000|2701)\b|CPC88", text))
    if g30 and g20:
        f.append("RISK: mixes 30-group (DT20keV/Be20keV/Tungsten2015) and 20-group opacity tables")
    return f


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--wavelength", type=int, required=True)
    ap.add_argument("--tables")
    ap.add_argument("--no-rezone", action="store_true")
    a = ap.parse_args()
    src = Path(a.file)
    text = src.read_text(errors="replace")
    if not a.no_rezone:
        text = rezone(text)
    report = {"file": str(src), "flags": flags(text), "rules": submit.check_input(text, a.wavelength)}
    wd = Path(tempfile.mkdtemp(prefix="check_"))
    (wd / "fort.12").write_text(text, newline="\n")
    (wd / "tables").mkdir()
    dirs = ([Path(a.tables)] if a.tables else []) + [src.parent / "tables", src.parent] + TABLE_DIRS
    for name in sorted(set(re.findall(r"tables/([\w.\-]+)", text))):
        hit = next((d / name for d in dirs if (d / name).is_file()), None)
        if hit is None:
            report["flags"].append(f"MISSING TABLE: {name}")
        else:
            shutil.copyfile(hit, wd / "tables" / name)
    blocks = submit.parse_namelists(text)
    dt = next(b for n, b in blocks if n == "layer")
    info = {"n_dt": int(dt["nc"]), "m_dt_g": 4 / 3 * math.pi * float(dt["thick"]) ** 3 * float(dt["r0"])}
    t0 = time.time()
    with open(wd / "screen.txt", "w") as so:
        rc = subprocess.run([str(MULTI_HOME / "bin" / "multi_std.exe")], cwd=wd, stdout=so,
                            stderr=subprocess.STDOUT, timeout=7200).returncode
    report["runtime_s"] = round(time.time() - t0)
    try:
        res = score_mod.score_run(multi_io.read_fort10(wd / "fort.10"), info)
        res.pop("series", None)
        report["result"] = res
        budget = submit.rules_mod.load()["lasers"][str(a.wavelength)]["energy_kJ"]
        if res["laser_kJ"] > budget:
            report["flags"].append(f"ENERGY: MULTI reports {res['laser_kJ']:.1f} kJ > {budget:.0f} kJ")
        if res["t_end_sim_ns"] < 99.9:
            report["flags"].append(f"simulation stopped at {res['t_end_sim_ns']:.1f} ns (exit {rc})")
    except Exception as e:
        report["result"] = {"error": f"could not score (exit {rc}): {e}"}
    report["rezoned_input"] = str(wd / "fort.12")
    print(json.dumps(report, indent=1, default=str))


if __name__ == "__main__":
    main()
