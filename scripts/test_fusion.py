"""Fast offline tests for the fusion search engine (mock simulator only).  python scripts/test_fusion.py"""
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

from fusion import mock_sim  # noqa: E402
from fusion.campaign import Campaign, _run_one, log_ei  # noqa: E402
from fusion.space import Space, parse_overrides  # noqa: E402

KEYS = {"wavelength_nm", "r_fuel_um", "ablator_material", "ablator_um", "p_peak_TW", "p1_frac", "p2_frac",
        "t1_ns", "t2_ns", "rise_ns"}


def test_space():
    rng = np.random.default_rng(0)
    for wl in (351, 527, 1053):
        sp = Space(wl)  # space.json fixes Be by default
        assert sp.dim == 8 and sp.fixed == {"ablator_material": "Be"}
        assert Space(wl, parse_overrides(free=["ablator_material"])).dim == 9
        for x in rng.random((50, sp.dim)):
            d = sp.decode(x)
            assert set(d) == KEYS and d["wavelength_nm"] == wl
            d2 = sp.decode(sp.encode(d))
            for k, v in d.items():
                assert v == d2[k] if isinstance(v, str) else abs(v - d2[k]) < 1e-9 * max(1, abs(v)), (k, v, d2[k])
            for k, p in sp.params.items():
                if p["type"] == "float":
                    assert p["low"] - 1e-9 <= d[k] <= p["high"] + 1e-9
    assert Space(527).params["p_peak_TW"]["low"] == 100  # per-wavelength bound from space.json
    sp = Space(351, parse_overrides(["ablator_material=Al"], ["ablator_um=20:60"]))
    assert sp.dim == 8 and "ablator_material" not in sp.names
    for x in rng.random((50, sp.dim)):
        d = sp.decode(x)
        assert d["ablator_material"] == "Al" and 20 <= d["ablator_um"] <= 60
    assert sp.matches_fixed(d) and not sp.matches_fixed({**d, "ablator_material": "Be"})


def test_mock_contract():
    sp = Space(351, parse_overrides(free=["ablator_material"]))
    seen = set()
    for x in np.random.default_rng(1).random((400, sp.dim)):
        for fid in ("coarse", "scoring"):
            r = mock_sim.evaluate(sp.decode(x), fid)
            assert set(r) >= {"status", "score", "violations", "metrics", "runtime_s"}
            assert r["status"] in ("ok", "invalid", "failed")
            assert (r["score"] is not None) == (r["status"] == "ok")
            assert isinstance(r["violations"], list) and isinstance(r["metrics"], dict)
            seen.add(r["status"])
    assert seen == {"ok", "invalid", "failed"}, seen
    # crash inside the worker wrapper -> "failed", never an exception
    r = _run_one("fusion.mock_sim", {"wavelength_nm": 351}, "coarse", None)
    assert r["status"] == "failed" and r["violations"]


def test_log_ei():
    v = log_ei(np.array([0.0, 1.0, -30.0]), np.array([1.0, 1.0, 1.0]), 0.5)
    assert np.all(np.isfinite(v)) and v[1] > v[0] > v[2]


def test_campaign_resume_and_modes():
    db = Path(tempfile.mkdtemp()) / "t.db"
    c = Campaign("t351", 351, sim="mock", workers=2, seed=0, db_path=db, verbose=False)
    best = c.run(20, "bo")
    rows = c.rows()
    assert len(rows) == 20 and all(r["status"] in ("ok", "invalid", "failed") for r in rows)
    assert {r["proposer"] for r in rows} >= {"sobol", "bo"}, {r["proposer"] for r in rows}
    assert best and best["score"] == max(r["score"] for r in rows if r["status"] == "ok")
    assert (db.parent / "t351" / str(rows[0]["id"])).is_dir()
    # failed runs are stored without a score and never enter the regression data
    Xok, y, Xall, feas = c._training()
    assert len(y) == int(feas.sum()) == sum(r["status"] == "ok" for r in rows) and np.all(np.isfinite(y))
    # inject a fake crash + an interrupted run; resume must re-run the pending one and still work
    rid = c._insert(rows[0]["params"], "bo", "coarse")
    c._record(rid, {"status": "failed", "score": None, "violations": ["boom"], "metrics": {}, "runtime_s": 0})
    c._insert(rows[1]["params"], "bo", "coarse")  # left 'pending' = killed mid-run
    c2 = Campaign("t351", 351, sim="mock", workers=2, seed=0, db_path=db, verbose=False)
    c2.run(25, "bo")
    rows2 = c2.rows()
    assert not [r for r in rows2 if r["status"] == "pending"]
    assert sum(r["proposer"] in ("sobol", "bo") for r in rows2) == 25, len(rows2)
    # random baseline, rerun at scoring fidelity, robustness
    c3 = Campaign("r351", 351, sim="mock", workers=2, seed=1, db_path=db, verbose=False)
    c3.run(8, "random")
    assert {r["proposer"] for r in c3.rows()} == {"random"}
    rr = c2.rerun_top(2)
    assert len(rr) == 2 and all(r and r["fidelity"] == "scoring" for r in rr)
    rep = c2.robustness(c2.best()["id"], rel=0.05, n=4)
    assert rep["n"] == 4 and len(c2.rows("AND proposer='robustness'")) == 4


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"PASS {name}", flush=True)
    print("all fusion tests passed")
