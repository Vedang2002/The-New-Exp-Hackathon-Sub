"""Final local polish around the best design of a campaign: a (1+lambda) evolution strategy in the unit cube.

Each generation samples `workers` designs around the incumbent with step sigma (per dimension, unit-cube units),
keeps the best, and adapts sigma with the 1/5 success rule (grow on success, shrink on failure). Runs are recorded in
the same SQLite log as the campaign with proposer="polish", so the cockpit and the pitch show them.

python -m fusion.polish --wavelength 351 --campaign w351 --generations 6 --workers 6 [--sigma 0.05] [--fidelity coarse]
(set FUSION_SPACE for campaigns that used another pulse family)
"""
from __future__ import annotations

import argparse

import numpy as np

from .campaign import Campaign, resolve_sim  # noqa: F401  (Campaign owns DB, workers, precheck)


def polish(c: Campaign, generations=6, sigma=0.05, fidelity="coarse", start_id=None):
    rows = [r for r in c.rows("AND status='ok' AND fidelity=?", (fidelity,)) if c.space.matches_fixed(r["params"])]
    if not rows:
        raise SystemExit("no finished runs to polish")
    inc = next(r for r in rows if r["id"] == start_id) if start_id else max(rows, key=lambda r: r["score"])
    x0, best, best_id = c.space.encode(inc["params"]), inc["score"], inc["id"]
    c.log(f"[{c.name}] POLISH start run {best_id} score={best:.4f} sigma={sigma}")
    for g in range(generations):
        items, tries = [], 0
        while len(items) < c.workers and tries < 200 * c.workers:
            tries += 1
            x = np.clip(x0 + c.rng.normal(0.0, sigma, size=x0.shape), 0.0, 1.0)
            d = c.space.decode(x)
            if c._ok_design(d):
                items.append((d, "polish", best_id, None))
        jobs, n = c._fixed_jobs(items)
        before = {r["id"] for r in c.rows("AND proposer='polish'")}
        c._drive(jobs, n, fidelity, label=f"polish g{g} ")
        new = [r for r in c.rows("AND proposer='polish'") if r["id"] not in before and r["status"] == "ok"]
        top = max(new, key=lambda r: r["score"]) if new else None
        if top and top["score"] > best:
            best, best_id, x0 = top["score"], top["id"], c.space.encode(top["params"])
            sigma = min(0.2, sigma * 1.5)
            c.log(f"[{c.name}] POLISH g{g}: improved -> run {best_id} score={best:.4f}, sigma={sigma:.3f}")
        else:
            sigma = max(0.005, sigma * 0.6)
            c.log(f"[{c.name}] POLISH g{g}: no gain (best {best:.4f}), sigma={sigma:.3f}")
    c.log(f"[{c.name}] POLISH BEST run {best_id} score={best:.4f}")
    return best_id, best


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--wavelength", type=int, required=True)
    ap.add_argument("--campaign", required=True)
    ap.add_argument("--generations", type=int, default=6)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--sigma", type=float, default=0.05)
    ap.add_argument("--fidelity", default="coarse")
    ap.add_argument("--start", type=int, default=None, help="run id to start from (default: campaign best)")
    ap.add_argument("--sim", default="real")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(argv)
    c = Campaign(a.campaign, a.wavelength, sim=a.sim, workers=a.workers, seed=a.seed)
    polish(c, a.generations, a.sigma, a.fidelity, a.start)


if __name__ == "__main__":
    main()
