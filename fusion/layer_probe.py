"""Quick probe: multi-layer / doped ablator variants of each wavelength's best design (coarse, parallel).

python -m fusion.layer_probe     -> prints the table, records runs in runs/fusion.db as campaign layers<wl>, proposer human
"""
import json
import sqlite3
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "runs" / "fusion.db"
BEST = {351: 1524, 527: 1554, 1053: 1480}


def variants(p):
    w, be = float(p["pusher_um"]), float(p["ablator_um"])
    base = {k: v for k, v in p.items() if k not in ("pusher_um", "pusher_material", "ablator_um", "ablator_material")}
    stacks = {
        "baseline W/Be": [("W", w), ("Be", be)],
        "W/Be/doped-Be skin": [("W", w), ("Be", be * 0.75), ("Mix", be * 0.25)],
        "W/doped-Be": [("W", w), ("Mix", be)],
        "Be/W/Be sandwich": [("Be", be * 0.25), ("W", w), ("Be", be * 0.75)],
        "W/Be/W/Be double": [("W", w / 2), ("Be", be * 0.4), ("W", w / 2), ("Be", be * 0.6)],
        "doped-Be/W/Be": [("Mix", be * 0.25), ("W", w), ("Be", be * 0.75)],
    }
    return {name: {**base, "ablator_layers": [(m, round(t, 3)) for m, t in st]} for name, st in stacks.items()}


def _eval(d, wd):
    from fusion import runner
    return runner.evaluate(d, "coarse", wd)


def main():
    con = sqlite3.connect(DB, timeout=120)
    jobs = []
    for wl, rid in BEST.items():
        p = json.loads(con.execute("SELECT params FROM runs WHERE id=?", (rid,)).fetchone()[0])
        for name, d in variants(p).items():
            cur = con.execute("INSERT INTO runs (campaign, wavelength_nm, proposer, fidelity, params, status, created_at, "
                              "parent_id) VALUES (?,?,?,?,?,?,?,?)", (f"layers{wl}", wl, "human", "coarse", json.dumps(d),
                              "pending", datetime.now(timezone.utc).isoformat(timespec="seconds"), rid))
            con.commit()
            jobs.append((cur.lastrowid, wl, name, d))
    res = {}
    with ProcessPoolExecutor(12) as ex:
        futs = {ex.submit(_eval, d, str(ROOT / "runs" / f"layers{wl}" / str(r))): (r, wl, name) for r, wl, name, d in jobs}
        for f in as_completed(futs):
            r, wl, name = futs[f]
            out = f.result()
            for attempt in range(60):
                try:
                    con.execute("UPDATE runs SET status=?, score=?, violations=?, metrics=?, runtime_s=? WHERE id=?",
                                (out["status"], out.get("score"), json.dumps(out["violations"]),
                                 json.dumps(out["metrics"], default=str), float(out.get("runtime_s") or 0), r))
                    con.commit()
                    break
                except sqlite3.OperationalError:
                    con.rollback()
            res[(wl, name)] = (out["status"], out.get("score"), r)
    for wl in BEST:
        print(f"== {wl} nm")
        for (w, name), (st, sc, r) in sorted(res.items(), key=lambda x: -(x[1][1] or 0)):
            if w == wl:
                print(f"   {name:22s} {st:7s} {sc if sc is None else round(sc, 4)}  (run {r})")


if __name__ == "__main__":
    main()
