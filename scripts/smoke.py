"""End-to-end smoke test without an API key: boot app, sync, run, approve. `make check` runs this."""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
tmp = Path(tempfile.mkdtemp())
os.environ.update({"ANTHROPIC_API_KEY": "", "DB_PATH": str(tmp / "t.db"), "DATA_DIR": str(tmp / "data")})
os.environ.update({"FUSION_RUNS_DIR": str(tmp / "runs"), "FUSION_DB": str(tmp / "runs" / "fusion.db"),
                   "FUSION_SIM": "mock"})  # never touch the real campaign database
(tmp / "data").mkdir()
(tmp / "data" / "orders.csv").write_text("id,qty\n1,8000\n")

from fastapi.testclient import TestClient  # noqa: E402

import app.config as config  # noqa: E402

config.DRY_RUN = True  # force, even if a local .env sets a key

from app.main import app  # noqa: E402

with TestClient(app) as c:
    assert c.get("/api/health").json()["ok"]
    (tmp / "data" / "new_drop.json").write_text('{"x": 1}')
    sync = c.post("/api/sync").json()
    assert any(ch["path"] == "new_drop.json" for ch in sync["changes"]), sync
    rid = c.post("/api/runs", json={"goal": "smoke"}).json()["run_id"]
    for _ in range(50):
        run = c.get(f"/api/runs/{rid}").json()
        if run["status"] != "running":
            break
        time.sleep(0.1)
    assert run["status"] == "done", run
    assert c.get("/api/findings").json(), "no finding recorded"
    pending = [a for a in c.get("/api/approvals").json() if a["status"] == "pending"]
    assert pending, "no approval created"
    assert c.post(f"/api/approvals/{pending[0]['id']}", json={"decision": "approve"}).json()["status"] == "approved"
    assert "orchestrator" in c.get("/api/agents").json()
    oid = c.post("/api/runs", json={"goal": "delegate", "role": "orchestrator"}).json()["run_id"]
    for _ in range(50):
        if c.get(f"/api/runs/{oid}").json()["status"] != "running":
            break
        time.sleep(0.1)
    kids = [r for r in c.get("/api/runs").json() if r["parent_id"] == oid]
    assert kids and kids[0]["role"] == "analyst" and kids[0]["status"] == "done", kids
    assert c.post("/api/runs", json={"goal": "x", "role": "nope"}).status_code == 400
    assert c.get("/").status_code == 200
    # --- fusion cockpit: a tiny fake campaign database, read through the API and the tools ---
    import json as _json

    from fusion.campaign import Campaign
    from fusion.space import Space
    fc = Campaign("smoke351", 351, sim="mock", workers=1, db_path=tmp / "runs" / "fusion.db", verbose=False)
    sp = Space(351)
    ids = []
    for i, (st, sc) in enumerate([("ok", 0.21), ("invalid", None), ("ok", 0.25), ("failed", None)]):
        rid = fc._insert(sp.decode([0.1 + 0.2 * i] * sp.dim), "sobol" if i < 2 else "bo", "coarse")
        fc._record(rid, {"status": st, "score": sc, "violations": [] if st == "ok" else ["x"], "runtime_s": 20.0,
                         "metrics": {"t_peak_ns": 9.1, "pulse_t_ns": [0, 1, 5, 6, 12], "pulse_p_TW": [0, 5, 5, 200, 0],
                                     "warnings": ["peak intensity high"]} if sc else {}})
        ids.append(rid)
    (tmp / "runs" / "smoke351" / str(ids[2])).mkdir(parents=True)
    (tmp / "runs" / "smoke351" / str(ids[2]) / "summary.json").write_text(_json.dumps(
        {"metrics": {"R_at_peak_um": 300}, "series": {"t_ns": [0, 5, 9, 12], "rhoR": [0.02, 0.1, 0.25, 0.2]}}))
    (tmp / "runs" / "benchmark.csv").write_text("method,seed,n_runs,best_so_far\nbo,0,1,0.1\nbo,0,2,0.5\nrandom,0,1,0.1\nrandom,0,2,0.2\n")
    camps = c.get("/api/fusion/campaigns").json()
    assert camps[0]["campaign"] == "smoke351" and camps[0]["best_score"] == 0.25, camps
    assert camps[0]["counts"] == {"ok": 2, "invalid": 1, "failed": 1, "pending": 0} and camps[0]["curve"][-1] == [4, 0.25]
    board = c.get("/api/fusion/runs?campaign=smoke351&limit=10").json()
    assert board[0]["id"] == ids[2] and len(board) == 4
    det = c.get(f"/api/fusion/run/smoke351/{ids[2]}").json()
    assert det["rhoR_series"]["peak_rhoR"] == 0.25 and det["pulse"]["total_energy_kJ"] == 725.0, det["pulse"]
    assert det["metrics"]["R_at_peak_um"] == 300
    assert c.get("/api/fusion/run/smoke351/99999").status_code == 404
    assert c.get("/api/fusion/benchmark").json()["final_mean_best"] == {"bo": 0.5, "random": 0.2}
    assert c.get("/cockpit").status_code == 200
    assert "physicist" in c.get("/api/agents").json()
    from app import tools as _tools
    lb = _tools.run("fusion_leaderboard", {"wavelength": 351}, 0)
    assert lb["top_designs"][0]["score"] == 0.25, lb
    assert _tools.run("fusion_run_details", {"design_id": ids[2]}, 0)["rhoR_peak"]["rhoR"] == 0.25
    big = _tools.run("fusion_start_campaign", {"wavelength": 351, "budget": 50, "campaign": "x", "reason": "t"}, 0)
    assert big["status"] == "pending_approval", big  # big compute waits for a human
    assert "error" in _tools.run("fusion_start_campaign", {"wavelength": 351, "budget": 5, "campaign": "bad name!",
                                                           "reason": "t"}, 0)
    pid = c.post("/api/runs", json={"goal": "lower foot at 527", "role": "physicist"}).json()["run_id"]
    for _ in range(50):
        if c.get(f"/api/runs/{pid}").json()["status"] != "running":
            break
        time.sleep(0.1)
    assert c.get(f"/api/runs/{pid}").json()["status"] == "done"
    assert any(a["tool"] == "fusion_start_campaign" and a["run_id"] == pid for a in c.get("/api/approvals").json())
    print("smoke OK:", c.get("/api/summary").json()["tool_calls"], "tool calls")

# --- real agent loop with a scripted fake model (covers the non-dry-run path) ---------
from types import SimpleNamespace as NS  # noqa: E402

from app import agent, llm, store  # noqa: E402

script = [
    [NS(type="text", text="Looking at files."), NS(type="tool_use", id="t1", name="read_file",
                                                    input={"path": "orders.csv"})],
    [NS(type="tool_use", id="t2", name="record_finding",
        input={"title": "Qty", "detail": "8000", "severity": "high", "source": "orders.csv:2"})],
    [NS(type="text", text="Done: one finding.")],
]
seen = []


def fake_chat(system, messages, tools=None, max_tokens=0, model=None):
    seen.append((system, [m["role"] for m in messages], [t["name"] for t in tools or []]))
    blocks = script[len(seen) - 1]
    return NS(content=blocks, stop_reason="tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn")


config.DRY_RUN = False
llm.chat = fake_chat
rid = store.new_run("mock", role="analyst")
out = agent.run_agent(rid, "mock", "analyst")
assert out == "Done: one finding.", out
assert "delegate" not in seen[0][2] and "read_file" in seen[0][2], "role tool filter broken"
assert seen[-1][1] == ["user", "assistant", "user", "assistant", "user"], seen[-1][1]
assert store.q("SELECT status FROM runs WHERE id=?", (rid,))[0]["status"] == "done"
assert "# Your role" in seen[0][0]
print("agent loop OK (mocked model)")

# --- timeline generator for short, standard and overnight hacks -------------------------
import importlib.util  # noqa: E402
from datetime import datetime  # noqa: E402

spec = importlib.util.spec_from_file_location("timeline", ROOT / "scripts" / "timeline.py")
tl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tl)
for s, e in [("2026-12-01 10:00", "2026-12-01 15:00"), ("2026-12-05 10:00", "2026-12-06 12:00"),
             ("2026-12-05 18:00", "2026-12-07 12:00")]:
    start, end = tl.parse(s), tl.parse(e)
    text = tl.build(start, end, 3, True, True)
    assert "FEATURE FREEZE" in text and "SUBMIT" in text
    clock = tl.awake_clock(start, end, (end - start).total_seconds() > 14 * 3600)
    times = [tl.at(clock, a, f, lo, hi) for _, a, f, lo, hi, *_ in tl.MILESTONES]
    assert times == sorted(times), (s, times)
    assert times[-1] < end and times[0] > start
    if (end - start).total_seconds() > 14 * 3600:
        assert not any(1 <= t.hour < 7 for t in times), (s, times)
print("timeline OK")

# --- experiment-loop tools (offline) -----------------------------------------------------
from app import tools  # noqa: E402

rows = ["temp,ph,yield"] + [f"{t},{p},{round(80 - (t - 60) ** 2 / 20 - (p - 7) ** 2 * 3, 2)}"
                            for t in (40, 50, 60, 70, 80) for p in (5, 7, 9)]
rows.append("55,6,n/a")  # messy row: must be dropped, not crash
(tmp / "data" / "runs.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
(tmp / "data" / "cands.csv").write_text("temp,ph\n62,7\n45,5\n78,9\n", encoding="utf-8")
from app import ingest  # noqa: E402

ingest.sync()
st = tools.run("table_stats", {"path": "runs.csv"}, 0)
assert st["rows"] == 16 and st["column_stats"]["yield"]["missing"] == 1, st
sug = tools.run("suggest_next_experiments", {"path": "runs.csv", "target": "yield", "features": ["temp", "ph"],
                                             "n": 3}, 0)
assert len(sug["suggestions"]) == 3 and sug["rows_dropped"] == 1, sug
sug = tools.run("suggest_next_experiments", {"path": "runs.csv", "target": "yield", "features": ["temp", "ph"],
                                             "candidates_path": "cands.csv", "n": 1}, 0)
assert sug["suggestions"][0]["temp"] == 62, sug  # closest to the true optimum (60, 7)
assert "error" in tools.run("suggest_next_experiments", {"path": "runs.csv", "target": "nope", "features": ["temp"]}, 0)
from app import main as _main  # noqa: E402

plan = _main.latest_plan()["plan"]
assert plan and plan["target"] == "yield" and len(plan["observed"]) == 15 and plan["suggestions"], plan
print("experiment tools OK")

# --- OpenAI adapter: history conversion + response parsing (no network) ----------------------
from app import llm as _llm  # noqa: E402

hist = [{"role": "user", "content": "goal"},
        {"role": "assistant", "content": [NS(type="text", text="hm"),
                                          NS(type="tool_use", id="c1", name="read_file", input={"path": "a"})]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "data"}]},
        {"role": "user", "content": [{"type": "image", "source": {"media_type": "image/png", "data": "AAA"}},
                                     {"type": "text", "text": "what?"}]}]
oa = _llm.to_openai_messages("sys", hist)
assert [m["role"] for m in oa] == ["system", "user", "assistant", "tool", "user"], oa
assert oa[2]["tool_calls"][0]["function"]["name"] == "read_file" and oa[3]["tool_call_id"] == "c1"
assert oa[4]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
fake = NS(choices=[NS(finish_reason="tool_calls", message=NS(content=None, tool_calls=[
    NS(id="c2", function=NS(name="list_files", arguments='{"pattern": "*.csv"}'))]))],
    usage=NS(prompt_tokens=10, completion_tokens=5))
r = _llm.from_openai_response(fake)
assert r.stop_reason == "tool_use" and r.content[0].input == {"pattern": "*.csv"} and r.usage.input_tokens == 10
print("openai adapter OK")
