"""Finalists: re-run the top distinct designs of a wavelength (all campaigns) at the organisers' exact zoning.

python -m fusion.finalists --wavelength 1053 --k 3 [--max-intensity 3e15] [--workers 3]
python -m fusion.finalists --report            # table of all exact re-runs so far

Intensity = peak power / (4 pi R0^2), R0 = initial outer radius (the brief fixes no limit; MULTI has no
laser-plasma instabilities, so a cap is our plausibility choice). Results go into runs/fusion.db as
proposer='rerun', fidelity='scoring', parent_id = coarse run, so the cockpit shows the exact numbers.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "runs" / "fusion.db"


def intensity(m: dict) -> float | None:
    if not m.get("R0_um") or not m.get("peak_TW"):
        return None
    return m["peak_TW"] * 1e12 / (4 * math.pi * (m["R0_um"] * 1e-4) ** 2)


def candidates(wl: int, k: int, cap: float | None = None, db: Path = DB) -> list[dict]:
    con = sqlite3.connect(db, timeout=120)
    con.row_factory = sqlite3.Row
    seen, out = set(), []
    for r in con.execute("SELECT * FROM runs WHERE wavelength_nm=? AND status='ok' AND fidelity='coarse' "
                         "ORDER BY score DESC", (wl,)):
        m, p = json.loads(r["metrics"] or "{}"), json.loads(r["params"])
        i = intensity(m)
        if cap and (i is None or i > cap):
            continue
        key = json.dumps({a: (round(b, 3) if isinstance(b, float) else b) for a, b in p.items()}, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        out.append({"id": r["id"], "campaign": r["campaign"], "score": r["score"], "intensity": i, "params": p})
        if len(out) >= k:
            break
    return out


def _exact(design: dict, workdir: str) -> dict:
    from fusion import runner
    return runner.evaluate(design, "scoring", workdir)


def _write(con, sql, args):
    for attempt in range(60):
        try:
            cur = con.execute(sql, args)
            con.commit()
            return cur
        except sqlite3.OperationalError as e:
            if "locked" not in str(e):
                raise
            con.rollback()
            time.sleep(min(5, 0.3 * (attempt + 1)))
    raise RuntimeError("database stayed locked")


def run(wl: int, k: int, cap: float | None, workers: int, db: Path = DB) -> list[dict]:
    cands = candidates(wl, k, cap, db)
    con = sqlite3.connect(db, timeout=120)
    todo = []
    for c in cands:
        rid = _write(con, "INSERT INTO runs (campaign, wavelength_nm, proposer, fidelity, params, status, created_at, "
                     "parent_id) VALUES (?,?,?,?,?,?,?,?)",
                     (c["campaign"], wl, "rerun", "scoring", json.dumps(c["params"]), "pending",
                      datetime.now(timezone.utc).isoformat(timespec="seconds"), c["id"])).lastrowid
        todo.append((rid, c))
        print(f"[final {wl}] exact re-run of #{c['id']} ({c['campaign']}) coarse {c['score']:.4f} "
              f"I={c['intensity']:.2e} W/cm2 -> row {rid}", flush=True)
    results = []
    with ProcessPoolExecutor(max(1, workers)) as ex:
        futs = {ex.submit(_exact, c["params"], str(ROOT / "runs" / c["campaign"] / str(rid))): (rid, c)
                for rid, c in todo}
        for f in as_completed(futs):
            rid, c = futs[f]
            res = f.result()
            _write(con, "UPDATE runs SET status=?, score=?, violations=?, metrics=?, runtime_s=? WHERE id=?",
                   (res["status"], res.get("score"), json.dumps(res["violations"]),
                    json.dumps(res["metrics"], default=str), float(res.get("runtime_s") or 0), rid))
            exact = res.get("score") if res.get("score") is not None else res["metrics"].get("score")
            results.append({**c, "row": rid, "status": res["status"], "exact": exact,
                            "laser_kJ": res["metrics"].get("laser_kJ"), "violations": res["violations"]})
            print(f"[final {wl}] #{c['id']} coarse {c['score']:.4f} -> EXACT {exact} ({res['status']}, "
                  f"{res['metrics'].get('laser_kJ')} kJ, {res['runtime_s']:.0f}s) {res['violations'][:1]}", flush=True)
    return results


def report(db: Path = DB):
    con = sqlite3.connect(db, timeout=120)
    con.row_factory = sqlite3.Row
    print("wl    coarse#  campaign      coarse   exact   status   laser_kJ  I(W/cm2)")
    for r in con.execute("SELECT r.*, c.score AS cscore, c.metrics AS cmetrics FROM runs r JOIN runs c ON r.parent_id=c.id "
                         "WHERE r.proposer='rerun' AND r.fidelity='scoring' ORDER BY r.wavelength_nm, r.id"):
        m = json.loads(r["metrics"] or "{}")
        ex = r["score"] if r["score"] is not None else m.get("score")
        i = intensity(json.loads(r["cmetrics"] or "{}"))
        print(f"{r['wavelength_nm']:<5} {r['parent_id']:<8} {r['campaign']:<12} {r['cscore']:.4f}  "
              f"{(ex if ex is not None else float('nan')):.4f}  {r['status']:<8} {m.get('laser_kJ', '-')!s:<9} "
              f"{(i or 0):.2e}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--wavelength", type=int)
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--max-intensity", type=float, default=None)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    if a.report:
        report()
    else:
        run(a.wavelength, a.k, a.max_intensity, a.workers)
