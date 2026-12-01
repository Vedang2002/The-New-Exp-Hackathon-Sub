import json
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agent, config, fusion_tools, ingest, store, tools

STATIC = Path(__file__).parent / "static"


def start_run(goal: str, trigger: str = "manual", role: str = "general") -> int:
    if role not in agent.load_roles():
        raise HTTPException(400, f"unknown role {role}")
    run_id = store.new_run(goal, trigger, role=role)
    threading.Thread(target=agent.run_agent, args=(run_id, goal, role), daemon=True).start()
    return run_id


def _watcher():
    while True:
        time.sleep(config.WATCH_SECONDS)
        try:
            res = ingest.sync()
            if res["changes"] and not res["first_sync"] and config.AUTO_RUN_ON_DROP:
                changed = ", ".join(f"{c['path']} ({c['change']})" for c in res["changes"][:20])
                start_run(f"New data arrived: {changed}. Check what it changes, record findings, act if needed.",
                          trigger="data_drop", role=config.DROP_AGENT_ROLE)
        except Exception as e:
            print("watcher error:", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.init()
    ingest.sync()
    if config.WATCH_SECONDS > 0:
        threading.Thread(target=_watcher, daemon=True).start()
    yield


app = FastAPI(title="hackkit", lifespan=lifespan)
# Lets a separate frontend (Next.js, Lovable, v0 export) call this API during the hack.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class RunIn(BaseModel):
    goal: str
    role: str = "general"


class DecisionIn(BaseModel):
    decision: str  # approve | reject


@app.get("/api/health")
def health():
    return {"ok": True, "model": config.MODEL, "dry_run": config.DRY_RUN}


@app.post("/api/sync")
def sync():
    return ingest.sync()


@app.get("/api/agents")
def list_agents():
    return {n: {"description": r["description"], "tools": r["tools"] or "all"}
            for n, r in agent.load_roles().items()}


@app.post("/api/runs")
def create_run(body: RunIn):
    return {"run_id": start_run(body.goal, role=body.role)}


@app.get("/api/runs")
def list_runs():
    return store.q("SELECT * FROM runs ORDER BY id DESC LIMIT 50")


@app.get("/api/runs/{run_id}")
def get_run(run_id: int):
    runs = store.q("SELECT * FROM runs WHERE id=?", (run_id,))
    if not runs:
        raise HTTPException(404)
    return {**runs[0], "steps": store.q("SELECT * FROM steps WHERE run_id=? ORDER BY id", (run_id,))}


@app.get("/api/findings")
def findings():
    return store.q("SELECT * FROM findings ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 "
                   "WHEN 'medium' THEN 2 ELSE 3 END, id DESC")


@app.get("/api/approvals")
def approvals():
    return store.q("SELECT * FROM approvals ORDER BY status='pending' DESC, id DESC")


@app.post("/api/approvals/{aid}")
def decide(aid: int, body: DecisionIn):
    rows = store.q("SELECT * FROM approvals WHERE id=?", (aid,))
    if not rows or rows[0]["status"] != "pending":
        raise HTTPException(409, "not pending")
    if body.decision == "approve":
        try:
            result = tools.execute_approved(rows[0])
            status = "approved"
        except Exception as e:
            result, status = {"error": str(e)}, "failed"
    else:
        result, status = {}, "rejected"
    store.x("UPDATE approvals SET status=?, result=? WHERE id=?", (status, str(result), aid))
    store.log_step(rows[0]["run_id"], "human", f"{status}:{rows[0]['tool']}", result)
    return {"status": status, "result": result}


@app.get("/api/plan")
def latest_plan():
    """Most recent experiment plan from suggest_next_experiments: observed runs + ranked next runs."""
    rows = store.q("SELECT * FROM plans ORDER BY id DESC LIMIT 1")
    if not rows:
        return {"plan": None}
    return {"plan": json.loads(rows[0]["payload"]), "run_id": rows[0]["run_id"], "ts": rows[0]["ts"]}


@app.get("/api/summary")
def summary():
    one = lambda sql: store.q(sql)[0]["n"]  # noqa: E731
    return {
        "files": one("SELECT COUNT(*) n FROM files"),
        "drops": store.q("SELECT * FROM drops ORDER BY id DESC LIMIT 20"),
        "runs": one("SELECT COUNT(*) n FROM runs"),
        "findings_open": one("SELECT COUNT(*) n FROM findings WHERE status='open'"),
        "approvals_pending": one("SELECT COUNT(*) n FROM approvals WHERE status='pending'"),
        "tool_calls": one("SELECT COUNT(*) n FROM steps WHERE kind='tool_call'"),
        "usage_today": store.usage_today(),
        "model": config.MODEL,
        "dry_run": config.DRY_RUN,
    }


# --- fusion design search (read-only views of runs/fusion.db) -----------------------------
@app.get("/api/fusion/campaigns")
def fusion_campaigns():
    return fusion_tools.campaigns()


@app.get("/api/fusion/runs")
def fusion_runs(campaign: str | None = None, limit: int = 50, order: str = "score", wavelength: int | None = None):
    return fusion_tools.runs(campaign, min(max(limit, 1), 500), order, wavelength)


@app.get("/api/fusion/run/{campaign}/{run_id}")
def fusion_run(campaign: str, run_id: int):
    d = fusion_tools.run_detail(run_id, campaign)
    if not d:
        raise HTTPException(404)
    return d


@app.get("/api/fusion/journey")
def fusion_journey():
    return fusion_tools.journey()


@app.get("/api/fusion/benchmark")
def fusion_benchmark():
    return fusion_tools.benchmark() or {"curves": {}}


@app.get("/cockpit")
def cockpit():
    return FileResponse(STATIC / "cockpit.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
