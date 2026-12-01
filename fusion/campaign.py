"""Search engine: decides which fusion designs to simulate next, using as few runs as possible.

Sobol initial design -> asynchronous batch Bayesian optimisation (GP + log-EI x P(feasible),
Kriging-believer for in-flight runs, TuRBO-lite trust region). Every run goes to SQLite
(runs/fusion.db, written from the main process only); campaigns resume where they stopped.

  python -m fusion.campaign --wavelength 351 --budget 60 --workers 4 --sim mock --campaign w351
  python -m fusion.campaign --wavelength 351 --campaign w351 --rerun-top 3       # scoring fidelity
  python -m fusion.campaign --wavelength 351 --campaign w351 --robustness 17     # +-5% pulse jitter
"""
import argparse
import importlib
import importlib.util
import json
import math
import sqlite3
import sys
import time
import warnings
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from scipy.special import ndtr
from scipy.stats import qmc

from fusion.space import Space, parse_overrides

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "runs" / "fusion.db"
SIMS = {"mock": "fusion.mock_sim", "real": "fusion.runner"}
EXPLORE = ("sobol", "bo", "random", "human", "warm")  # proposers that count toward --budget

SCHEMA = """CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, campaign TEXT NOT NULL, wavelength_nm INTEGER, proposer TEXT,
  fidelity TEXT, params TEXT, status TEXT, score REAL, violations TEXT, metrics TEXT, runtime_s REAL,
  created_at TEXT, parent_id INTEGER);
CREATE INDEX IF NOT EXISTS runs_campaign ON runs(campaign);"""


# ---------------------------------------------------------------------------------------- workers
def _run_one(sim_module: str, design: dict, fidelity: str, workdir: str) -> dict:
    """Runs in a worker process. Never raises: a crash becomes status 'failed'."""
    t0 = time.time()
    try:
        res = importlib.import_module(sim_module).evaluate(design, fidelity=fidelity, workdir=workdir)
    except Exception as e:  # noqa: BLE001
        res = {"status": "failed", "score": None, "violations": [f"exception: {e!r}"], "metrics": {}}
    res = dict(res or {})
    if res.get("status") not in ("ok", "invalid", "failed"):
        res["status"] = "failed"
    sc = res.get("score")
    if res["status"] == "ok" and (sc is None or not math.isfinite(float(sc)) or float(sc) <= 0):
        res["status"], res["score"] = "failed", None  # contract: ok means score > 0
        res.setdefault("violations", []).append(f"non-positive or missing score: {sc!r}")
    res.setdefault("violations", [])
    res.setdefault("metrics", {})
    res.setdefault("runtime_s", time.time() - t0)
    return res


def resolve_sim(sim: str) -> str:
    mod = SIMS.get(sim, sim)
    if importlib.util.find_spec(mod) is None:
        sys.exit(f"ERROR: simulator module {mod!r} not found. For --sim real, Task 1 must provide "
                 f"fusion/runner.py with evaluate(design, fidelity, workdir). Not falling back to the mock.")
    return mod


# ---------------------------------------------------------------------------------------- models
def fit_gp(X, y):
    from sklearn.gaussian_process import GaussianProcessRegressor
    from sklearn.gaussian_process.kernels import ConstantKernel, Matern, WhiteKernel
    d = X.shape[1]
    k = (ConstantKernel(1.0, (1e-3, 1e3)) * Matern(np.full(d, 0.5), (1e-2, 1e2), nu=2.5)
         + WhiteKernel(1e-3, (1e-6, 1e-1)))
    gp = GaussianProcessRegressor(k, normalize_y=True, n_restarts_optimizer=2, random_state=0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        gp.fit(X, y)
    return gp


def lengthscales(gp, d):
    try:
        ls = np.atleast_1d(gp.kernel_.k1.k2.length_scale).astype(float)
        return ls if ls.size == d else np.ones(d)
    except AttributeError:
        return np.ones(d)


def fit_feasibility(X, feasible):
    """Returns f(X) -> P(feasible). GP classifier; constant 1 if only one class has been seen."""
    if len(X) < 4 or feasible.all() or not feasible.any():
        return lambda Z: np.ones(len(Z))
    from sklearn.gaussian_process import GaussianProcessClassifier
    from sklearn.gaussian_process.kernels import RBF, ConstantKernel
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            clf = GaussianProcessClassifier(ConstantKernel(1.0) * RBF(np.full(X.shape[1], 0.3), (1e-2, 1e2)),
                                            random_state=0).fit(X, feasible.astype(int))
        col = list(clf.classes_).index(1)
        return lambda Z: clf.predict_proba(Z)[:, col]
    except Exception:  # noqa: BLE001
        return lambda Z: np.ones(len(Z))


def log_ei(mu, sigma, best, xi=0.0):
    sigma = np.maximum(sigma, 1e-12)
    z = (mu - best - xi) / sigma
    out = np.empty_like(z)
    m = z > -6
    zm = z[m]
    out[m] = np.log(np.maximum(zm * ndtr(zm) + np.exp(-0.5 * zm**2) / np.sqrt(2 * np.pi), 1e-300))
    zz = z[~m]  # asymptotic tail: h(z) ~ phi(z)/z^2
    out[~m] = -0.5 * zz**2 - 0.5 * np.log(2 * np.pi) - 2 * np.log(-zz)
    return out + np.log(sigma)


class TrustRegion:
    """TuRBO-lite: box around the incumbent; doubles after successes, halves after failures."""

    def __init__(self, dim, L0=0.8, Lmin=0.5**6, Lmax=1.6, succ_tol=3, fail_tol=None):
        self.L0, self.Lmin, self.Lmax, self.succ_tol = L0, Lmin, Lmax, succ_tol
        self.fail_tol = fail_tol or max(4, dim)
        self.L, self.succ, self.fail = L0, 0, 0

    def update(self, improved: bool) -> str:
        if improved:
            self.succ, self.fail = self.succ + 1, 0
        else:
            self.succ, self.fail = 0, self.fail + 1
        msg = ""
        if self.succ >= self.succ_tol:
            self.L, self.succ, msg = min(2 * self.L, self.Lmax), 0, "expand"
        elif self.fail >= self.fail_tol:
            self.L, self.fail, msg = self.L / 2, 0, "shrink"
            if self.L < self.Lmin:
                self.L, msg = self.L0, "restart"
        return msg

    def box(self, center, ls):
        w = ls / ls.mean()
        w = w / np.prod(w) ** (1 / len(w))
        return np.clip(center - w * self.L / 2, 0, 1), np.clip(center + w * self.L / 2, 0, 1)


# ---------------------------------------------------------------------------------------- campaign
class Campaign:
    def __init__(self, name, wavelength, sim="mock", overrides=None, workers=4, seed=0, db_path=DEFAULT_DB,
                 precheck=True, verbose=True, n_candidates=2000):
        self.name, self.workers, self.seed, self.verbose = name, max(1, workers), seed, verbose
        self.space = Space(wavelength, overrides)
        self.sim_module = resolve_sim(sim)
        self.precheck = getattr(importlib.import_module(self.sim_module), "precheck", None) if precheck else None
        self.rng = np.random.default_rng(seed)
        self.tr = TrustRegion(self.space.dim)
        self.n_candidates = n_candidates
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.db_path, timeout=120)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.runs_dir = self.db_path.parent / name
        self._sobol_pool = None

    def log(self, msg):
        if self.verbose:
            print(msg, flush=True)

    # -- storage -------------------------------------------------------------------------------
    def rows(self, where="", args=()):
        q = f"SELECT * FROM runs WHERE campaign=? {where} ORDER BY id"
        out = []
        for r in self.db.execute(q, (self.name, *args)):
            r = dict(r)
            for k in ("params", "violations", "metrics"):
                r[k] = json.loads(r[k]) if r[k] else ({} if k != "violations" else [])
            out.append(r)
        return out

    def _write(self, sql, args):
        """Write with retries: several campaigns and the web app share one SQLite file."""
        for attempt in range(30):
            try:
                cur = self.db.execute(sql, args)
                self.db.commit()
                return cur
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) and "busy" not in str(e):
                    raise
                self.db.rollback()
                time.sleep(min(5.0, 0.2 * (attempt + 1)))
        raise sqlite3.OperationalError("database stayed locked after 30 retries")

    def _insert(self, design, proposer, fidelity, parent_id=None):
        cur = self._write(
            "INSERT INTO runs (campaign, wavelength_nm, proposer, fidelity, params, status, created_at, parent_id) "
            "VALUES (?,?,?,?,?,?,?,?)", (self.name, self.space.wavelength, proposer, fidelity, json.dumps(design),
                                         "pending", datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                         parent_id))
        return cur.lastrowid

    def _record(self, rid, res):
        self._write("UPDATE runs SET status=?, score=?, violations=?, metrics=?, runtime_s=? WHERE id=?",
                    (res["status"], res.get("score"), json.dumps(res["violations"]),
                     json.dumps(res["metrics"], default=str), float(res.get("runtime_s") or 0), rid))

    def best(self, fidelity="coarse"):
        ok = [r for r in self.rows("AND status='ok' AND fidelity=?", (fidelity,))]
        return max(ok, key=lambda r: r["score"]) if ok else None

    # -- execution: keeps every worker busy, records results as they arrive ----------------------
    def _drive(self, jobs, n_total, fidelity, on_done=None, label=""):
        """jobs(k, pending_designs) -> list of (design, proposer, parent_id, existing_row_id|None)."""
        pending, done = {}, 0
        with ProcessPoolExecutor(self.workers) as ex:
            while True:
                k = min(self.workers - len(pending), n_total - done - len(pending))
                if k > 0:
                    for design, proposer, parent, rid in jobs(k, [p[1] for p in pending.values()]):
                        rid = rid or self._insert(design, proposer, fidelity, parent)
                        wd = self.runs_dir / str(rid)
                        wd.mkdir(parents=True, exist_ok=True)
                        fut = ex.submit(_run_one, self.sim_module, design, fidelity, str(wd))
                        pending[fut] = (rid, design, proposer)
                if not pending:
                    return done
                finished, _ = wait(pending, return_when=FIRST_COMPLETED)
                for fut in finished:
                    rid, design, proposer = pending.pop(fut)
                    res = fut.result()
                    self._record(rid, res)
                    done += 1
                    extra = on_done(proposer, res) if on_done else ""
                    b = self.best(fidelity)
                    sc = f"{res['score']:.4f}" if res.get("score") is not None else "   -   "
                    why = f" ({res['violations'][0][:60]})" if res["status"] != "ok" and res["violations"] else ""
                    self.log(f"[{self.name}] run {rid:4d} {label}{done:3d}/{n_total} {proposer:10s} {res['status']:7s} "
                             f"score={sc} best={b['score'] if b else float('nan'):.4f} "
                             f"t={res.get('runtime_s', 0):.1f}s{extra}{why}")

    # -- proposals -----------------------------------------------------------------------------
    def _ok_design(self, d):
        return not self.precheck or not self.precheck(d)

    def _filter(self, X):
        if not self.precheck or len(X) == 0:
            return X
        keep = [self._ok_design(self.space.decode(x)) for x in X]
        return X[np.array(keep, dtype=bool)]

    def _sobol(self, i):
        """i-th point of a scrambled Sobol design (pre-filtered by the cheap rule check, if any)."""
        if self._sobol_pool is None or i >= len(self._sobol_pool):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                m = 8
                while True:
                    pool = self._filter(qmc.Sobol(self.space.dim, scramble=True, seed=self.seed).random_base2(m))
                    if len(pool) > i + 64 or m >= 16:
                        break
                    m += 2
            self._sobol_pool = pool if len(pool) else np.random.default_rng(self.seed).random((1, self.space.dim))
        return self._sobol_pool[i % len(self._sobol_pool)]

    def _random(self):
        for _ in range(20000):
            x = self.rng.random(self.space.dim)
            if self._ok_design(self.space.decode(x)):
                return x
        return x

    def _training(self):
        """Coarse rows in this subspace -> (X_ok, y_ok, X_all, feasible_all)."""
        rows = [r for r in self.rows("AND fidelity='coarse' AND status IN ('ok','invalid','failed')")
                if self.space.matches_fixed(r["params"])]
        X = np.array([self.space.encode(r["params"]) for r in rows]).reshape(-1, self.space.dim)
        feas = np.array([r["status"] == "ok" for r in rows], dtype=bool)
        y = np.array([r["score"] for r in rows if r["status"] == "ok"], dtype=float)
        return X[feas], y, X, feas

    def _propose_bo(self, k, pending_designs):
        Xok, y, Xall, feas = self._training()
        if len(y) < 3 or np.ptp(y) <= 0:
            return None
        if y.min() > 0:  # rhoR > 0: model log(score), multiplicative effects become additive
            y = np.log(y)
        gp = fit_gp(Xok, y)
        pfeas = fit_feasibility(Xall, feas)
        d = self.space.dim
        lb, ub = self.tr.box(Xok[np.argmax(y)], lengthscales(gp, d))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            C = lb + (ub - lb) * qmc.Sobol(d, scramble=True, seed=self.rng.integers(1 << 31)).random(self.n_candidates)
        # plus local moves around the top-5 designs (small steps, scaled by the trust region)
        top = Xok[np.argsort(-y)[:5]]
        loc = top[self.rng.integers(len(top), size=self.n_candidates // 2)]
        loc = np.clip(loc + self.rng.normal(0, 0.1 * self.tr.L, loc.shape), lb, ub)
        C = np.vstack([C, loc])
        C = self._filter(C)
        if len(C) == 0:
            return None
        logp = np.log(np.clip(pfeas(C), 1e-6, 1))
        P = [self.space.encode(p) for p in pending_designs]
        from sklearn.gaussian_process import GaussianProcessRegressor
        out = []
        for _ in range(k):
            model = gp
            if P:  # Kriging believer: in-flight points get the model mean as a fake observation
                Pa = np.array(P)
                model = GaussianProcessRegressor(gp.kernel_, normalize_y=True, optimizer=None)
                model.fit(np.vstack([Xok, Pa]), np.concatenate([y, gp.predict(Pa)]))
            mu, sd = model.predict(C, return_std=True)
            acq = log_ei(mu, sd, y.max()) + logp
            j = int(np.argmax(acq))
            out.append(C[j])
            P.append(C[j])
            C, logp = np.delete(C, j, 0), np.delete(logp, j)
        return out

    # -- modes ---------------------------------------------------------------------------------
    def run(self, budget, mode="bo", n_init=None, human=None, warm_from=None, warm_k=None):
        assert mode in ("bo", "random")
        d = self.space.dim
        n_init = n_init or max(self.workers, min(d + 1, budget // 4))
        # resume: runs interrupted mid-flight are re-queued first
        stale = [r for r in self.rows("AND status='pending'")]
        queue = [(r["params"], r["proposer"], r["parent_id"], r["id"]) for r in stale if r["fidelity"] == "coarse"]
        queue += [(self._complete(h), "human", None, None) for h in (human or [])]
        if warm_from and mode == "bo" and not self.rows("AND proposer='warm'"):
            queue += [(dd, "warm", None, None) for dd in self._warm(warm_from, warm_k or self.workers)]
        n_have = len([r for r in self.rows("AND fidelity='coarse' AND status!='pending'") if r["proposer"] in EXPLORE])
        n_todo = max(0, budget - n_have)
        self.log(f"[{self.name}] {mode}: {n_have} runs done, {n_todo} to go | {self.space.describe()}"
                 f" | precheck={'on' if self.precheck else 'off'} n_init={n_init} workers={self.workers}")
        if n_todo == 0:
            return self.best()
        n_sobol = len(self.rows("AND proposer='sobol'"))
        state = {"best": (self.best() or {}).get("score", -np.inf), "sobol": n_sobol}

        def jobs(k, pending):
            out = [queue.pop(0) for _ in range(min(k, len(queue)))]
            need = k - len(out)
            if need <= 0:
                return out
            if mode == "random":
                return out + [(self.space.decode(self._random()), "random", None, None) for _ in range(need)]
            n_sob = min(need, max(0, n_init - state["sobol"]))
            if need > n_sob:
                xs = self._propose_bo(need - n_sob, pending + [o[0] for o in out])
                if xs is None:  # not enough successful runs to fit a model yet: keep exploring
                    n_sob = need
                else:
                    out += [(self.space.decode(x), "bo", None, None) for x in xs]
            for _ in range(n_sob):
                out.append((self.space.decode(self._sobol(state["sobol"])), "sobol", None, None))
                state["sobol"] += 1
            return out

        def on_done(proposer, res):
            ok = res["status"] == "ok"
            prev = state["best"]
            improved = ok and (not np.isfinite(prev) or res["score"] > prev + 1e-3 * abs(prev))
            if ok:
                state["best"] = max(prev, res["score"])
            if proposer != "bo":
                return ""
            msg = self.tr.update(improved)
            return f" TR={self.tr.L:.2f}{' ' + msg if msg else ''}"

        self._drive(jobs, max(n_todo, sum(1 for q in queue if q[3])), "coarse", on_done)
        b = self.best()
        if b:
            self.log(f"[{self.name}] BEST run {b['id']} score={b['score']:.4f} {json.dumps(b['params'])}")
        return b

    def _complete(self, partial):
        """Human design (possibly partial): missing params take the centre of the space."""
        d = self.space.decode(np.full(self.space.dim, 0.5))
        d.update(partial)
        d["wavelength_nm"] = self.space.wavelength
        return d

    def _warm(self, source_campaign, k):
        """Top-k designs of another campaign (e.g. another wavelength), moved to this wavelength."""
        rows = self.db.execute("SELECT params FROM runs WHERE campaign=? AND status='ok' ORDER BY score DESC LIMIT ?",
                               (source_campaign, k)).fetchall()
        out = []
        for (p,) in rows:
            d = {**json.loads(p), **self.space.fixed, "wavelength_nm": self.space.wavelength}
            d = self.space.clip(d, base=False)
            if self._ok_design(d):
                out.append(d)
        self.log(f"[{self.name}] warm start: {len(out)} designs from campaign {source_campaign!r}")
        return out

    def _fixed_jobs(self, items):
        it = list(items)

        def jobs(k, _pending):
            out = it[:k]
            del it[:k]
            return out
        return jobs, len(it)

    def rerun_top(self, k=3, fidelity="scoring"):
        """Re-run the k best distinct coarse designs at another fidelity (default: organiser grid)."""
        seen, top = set(), []
        for r in sorted(self.rows("AND status='ok' AND fidelity='coarse'"), key=lambda r: -r["score"]):
            key = json.dumps(r["params"], sort_keys=True)
            if key not in seen:
                seen.add(key)
                top.append(r)
            if len(top) >= k:
                break
        jobs, n = self._fixed_jobs([(r["params"], "rerun", r["id"], None) for r in top])
        self._drive(jobs, n, fidelity, label="rerun ")
        res = {r["parent_id"]: r for r in self.rows("AND proposer='rerun' AND fidelity=?", (fidelity,))}
        self.log(f"[{self.name}] {'coarse run':>10s} {'coarse':>8s} {fidelity:>8s}")
        for r in top:
            s = res.get(r["id"], {}).get("score")
            self.log(f"[{self.name}] {r['id']:>10d} {r['score']:8.4f} {s if s is None else round(s, 4)!s:>8s}")
        return [res.get(r["id"]) for r in top]

    def robustness(self, run_id, rel=0.05, n=8):
        """Jitter pulse powers/times by +-rel around a run; report the score spread."""
        base = [r for r in self.rows("AND id=?", (run_id,))]
        if not base:
            sys.exit(f"run {run_id} not in campaign {self.name}")
        base = base[0]
        keys = self.space.cfg["robustness_params"]
        items = []
        for _ in range(n):
            d = dict(base["params"])
            for key in keys:
                d[key] = d[key] * (1 + self.rng.uniform(-rel, rel))
            items.append((self.space.clip(d), "robustness", run_id, None))
        jobs, m = self._fixed_jobs(items)
        self._drive(jobs, m, base["fidelity"], label="robust ")
        rs = self.rows("AND proposer='robustness' AND parent_id=?", (run_id,))[-n:]
        sc = np.array([r["score"] for r in rs if r["status"] == "ok"])
        rep = {"run_id": run_id, "nominal": base["score"], "rel": rel, "n": n, "n_ok": int(len(sc)),
               "mean": float(sc.mean()) if len(sc) else None, "std": float(sc.std()) if len(sc) else None,
               "min": float(sc.min()) if len(sc) else None, "max": float(sc.max()) if len(sc) else None}
        self.log(f"[{self.name}] ROBUSTNESS {json.dumps(rep)}")
        return rep

    def report(self, k=10):
        rows = sorted(self.rows("AND status='ok'"), key=lambda r: -r["score"])[:k]
        allr = self.rows()
        st = {s: sum(r["status"] == s for r in allr) for s in ("ok", "invalid", "failed", "pending")}
        print(f"[{self.name}] {len(allr)} runs {st}")
        for r in rows:
            p = r["params"]
            print(f"  run {r['id']:4d} {r['proposer']:10s} {r['fidelity']:7s} score={r['score']:.4f} "
                  + " ".join(f"{k}={v:.4g}" if isinstance(v, float) else f"{k}={v}" for k, v in p.items()))


# ---------------------------------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description="Fusion design search (BO / random) with a SQLite run log.")
    ap.add_argument("--wavelength", type=int, required=True, choices=[351, 527, 1053])
    ap.add_argument("--campaign", required=True)
    ap.add_argument("--budget", type=int, default=0, help="total exploration runs for this campaign (resumable)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--sim", default="mock", help="mock | real | python module path")
    ap.add_argument("--mode", default="bo", choices=["bo", "random"])
    ap.add_argument("--n-init", type=int, default=None)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--fix", action="append", default=[], help="e.g. ablator_material=Be")
    ap.add_argument("--bounds", action="append", default=[], help="e.g. ablator_um=20:60")
    ap.add_argument("--free", action="append", default=[], help="un-fix a space.json default, e.g. ablator_material")
    ap.add_argument("--human", help="JSON file: list of (partial) designs to run first")
    ap.add_argument("--warm", help="campaign name to seed from (e.g. another wavelength)")
    ap.add_argument("--no-precheck", action="store_true", help="ignore the simulator's cheap precheck()")
    ap.add_argument("--rerun-top", type=int, default=0, help="re-run the K best at --fidelity")
    ap.add_argument("--fidelity", default="scoring")
    ap.add_argument("--robustness", type=int, default=None, help="run id to jitter")
    ap.add_argument("--rel", type=float, default=0.05)
    ap.add_argument("--n-robust", type=int, default=8, help="jittered copies for --robustness")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    a = ap.parse_args(argv)
    c = Campaign(a.campaign, a.wavelength, sim=a.sim, overrides=parse_overrides(a.fix, a.bounds, a.free),
                 workers=a.workers, seed=a.seed, db_path=a.db, precheck=not a.no_precheck)
    human = json.loads(Path(a.human).read_text(encoding="utf-8")) if a.human else None
    if a.budget or human:
        c.run(a.budget, a.mode, n_init=a.n_init, human=human, warm_from=a.warm)
    if a.rerun_top:
        c.rerun_top(a.rerun_top, a.fidelity)
    if a.robustness is not None:
        c.robustness(a.robustness, a.rel, a.n_robust)
    if a.report or not (a.budget or human or a.rerun_top or a.robustness is not None):
        c.report()


if __name__ == "__main__":
    main()
