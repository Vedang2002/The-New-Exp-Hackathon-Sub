"""BO vs random search on the MOCK simulator, fixed budget, several seeds.

  python -m fusion.benchmark --wavelength 351 --budget 60 --seeds 5 --workers 4
Writes runs/benchmark.csv (method, seed, n_runs, best_so_far) and runs/benchmark.svg (demo chart).
"""
import argparse
import csv
from pathlib import Path

import numpy as np
from scipy.optimize import differential_evolution

from fusion import mock_sim
from fusion.campaign import ROOT, Campaign
from fusion.space import Space


def reference_optimum(wavelength, fidelity="coarse"):
    """Best mock score found by a long global optimiser (thousands of evaluations): the 'true' target."""
    sp = Space(wavelength)

    def f(x):
        r = mock_sim.evaluate(sp.decode(x), fidelity)
        return -(r["score"] if r["score"] is not None else 0.0)
    res = differential_evolution(f, [(0, 1)] * sp.dim, seed=0, maxiter=300, popsize=30, tol=1e-8, polish=False)
    return -res.fun


def curves(db, wavelength, budget, seeds, workers, methods=("bo", "random")):
    rows = []
    for method in methods:
        for seed in range(seeds):
            c = Campaign(f"bench_{method}_{seed}", wavelength, sim="mock", workers=workers, seed=seed,
                         db_path=db, verbose=False)
            c.run(budget, method)
            best = -np.inf
            for i, r in enumerate(c.rows("AND fidelity='coarse'")[:budget], 1):
                if r["status"] == "ok":
                    best = max(best, r["score"])
                rows.append({"method": method, "seed": seed, "n_runs": i, "best_so_far": best if np.isfinite(best) else 0.0})
            print(f"{method:6s} seed {seed}: best after {budget} runs = {best:.4f}", flush=True)
    return rows


def svg(rows, ref, path, title):
    W, H, pad = 640, 360, 50
    budget = max(r["n_runs"] for r in rows)
    ymax = max(ref, max(r["best_so_far"] for r in rows)) * 1.08
    X = lambda n: pad + (W - 2 * pad) * (n - 1) / max(budget - 1, 1)  # noqa: E731
    Y = lambda v: H - pad - (H - 2 * pad) * v / ymax  # noqa: E731
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="sans-serif" font-size="12">',
             f'<rect width="{W}" height="{H}" fill="white"/>',
             f'<text x="{pad}" y="24" font-size="15" font-weight="bold">{title}</text>',
             f'<line x1="{pad}" y1="{H-pad}" x2="{W-pad}" y2="{H-pad}" stroke="#888"/>',
             f'<line x1="{pad}" y1="{pad}" x2="{pad}" y2="{H-pad}" stroke="#888"/>',
             f'<text x="{W/2}" y="{H-12}" text-anchor="middle">simulations run</text>',
             f'<line x1="{pad}" y1="{Y(ref):.1f}" x2="{W-pad}" y2="{Y(ref):.1f}" stroke="#999" stroke-dasharray="4 4"/>',
             f'<text x="{W-pad}" y="{Y(ref)-5:.1f}" text-anchor="end" fill="#666">true optimum {ref:.2f}</text>']
    for n in range(0, budget + 1, 10):
        if n:
            parts.append(f'<text x="{X(n):.1f}" y="{H-pad+16}" text-anchor="middle">{n}</text>')
    for v in np.linspace(0, ymax, 5)[1:]:
        parts.append(f'<text x="{pad-6}" y="{Y(v)+4:.1f}" text-anchor="end">{v:.1f}</text>')
    for i, (method, color) in enumerate((("bo", "#1f6feb"), ("random", "#d97706"))):
        m = mean_curve(rows, method)
        if not m:
            continue
        pts = " ".join(f"{X(n):.1f},{Y(v):.1f}" for n, v in m)
        label = "Bayesian optimisation" if method == "bo" else "random search"
        parts += [f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.5"/>',
                  f'<text x="{pad+10}" y="{pad+16*i}" fill="{color}">{label} (mean of seeds)</text>']
    parts.append("</svg>")
    Path(path).write_text("\n".join(parts), encoding="utf-8")


def mean_curve(rows, method):
    ns = sorted({r["n_runs"] for r in rows if r["method"] == method})
    return [(n, float(np.mean([r["best_so_far"] for r in rows if r["method"] == method and r["n_runs"] == n])))
            for n in ns]


def runs_to_reach(rows, method, target):
    out = []
    for seed in sorted({r["seed"] for r in rows if r["method"] == method}):
        hit = [r["n_runs"] for r in rows if r["method"] == method and r["seed"] == seed and r["best_so_far"] >= target]
        out.append(min(hit) if hit else None)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wavelength", type=int, default=351)
    ap.add_argument("--budget", type=int, default=60)
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--targets", default="0.5,0.8", help="fractions of the true optimum counted as 'found'")
    a = ap.parse_args()
    out = ROOT / "runs"
    out.mkdir(exist_ok=True)
    db = out / "benchmark.db"
    for f in out.glob("benchmark.db*"):
        f.unlink()
    rows = curves(db, a.wavelength, a.budget, a.seeds, a.workers)
    with open(out / "benchmark.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["method", "seed", "n_runs", "best_so_far"])
        w.writeheader()
        w.writerows(rows)
    ref = reference_optimum(a.wavelength)
    print(f"\nreference optimum (differential evolution, ~100k mock evals): {ref:.4f}")
    for method in ("bo", "random"):
        m = dict(mean_curve(rows, method))
        at = "  ".join(f"@{n}: {m[n]:.3f}" for n in (20, 40, 60) if n in m)
        print(f"{method:6s} mean best-so-far {at}")
        for t in (float(v) for v in a.targets.split(",")):
            print(f"       runs to reach {t:.0%} of optimum, per seed (None = not within budget): "
                  f"{runs_to_reach(rows, method, t * ref)}")
    svg(rows, ref, out / "benchmark.svg", f"Mock {a.wavelength} nm: best design found vs simulations run")
    print(f"wrote {out / 'benchmark.csv'} and {out / 'benchmark.svg'}")


if __name__ == "__main__":
    main()
