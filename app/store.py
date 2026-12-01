"""SQLite state + trace. Everything the agents do lands here; the UI reads it."""
import json
import sqlite3
import threading
from datetime import date, datetime, timezone

from . import config

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, goal TEXT, trigger TEXT, status TEXT,
  started TEXT, ended TEXT, summary TEXT, role TEXT DEFAULT 'general', parent_id INTEGER);
CREATE TABLE IF NOT EXISTS steps (id INTEGER PRIMARY KEY, run_id INTEGER, ts TEXT, kind TEXT,
  name TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS findings (id INTEGER PRIMARY KEY, run_id INTEGER, ts TEXT, title TEXT,
  detail TEXT, severity TEXT, source TEXT, status TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS approvals (id INTEGER PRIMARY KEY, run_id INTEGER, ts TEXT, tool TEXT,
  input TEXT, reason TEXT, status TEXT DEFAULT 'pending', result TEXT);
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, sha TEXT, size INTEGER, first_seen TEXT,
  updated TEXT);
CREATE TABLE IF NOT EXISTS drops (id INTEGER PRIMARY KEY, ts TEXT, path TEXT, change TEXT);
CREATE TABLE IF NOT EXISTS plans (id INTEGER PRIMARY KEY, run_id INTEGER, ts TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS usage (day TEXT PRIMARY KEY, input_tokens INTEGER, output_tokens INTEGER,
  calls INTEGER);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(config.DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with _lock, _conn() as c:
        c.executescript(SCHEMA)


def q(sql: str, args: tuple = ()) -> list[dict]:
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def x(sql: str, args: tuple = ()) -> int:
    with _lock, _conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


# --- runs and trace -------------------------------------------------------
def new_run(goal: str, trigger: str = "manual", role: str = "general", parent_id: int | None = None) -> int:
    return x("INSERT INTO runs (goal, trigger, status, started, role, parent_id) VALUES (?,?,?,?,?,?)",
             (goal, trigger, "running", now(), role, parent_id))


def end_run(run_id: int, status: str, summary: str) -> None:
    x("UPDATE runs SET status=?, ended=?, summary=? WHERE id=?", (status, now(), summary, run_id))


def log_step(run_id: int, kind: str, name: str, payload) -> None:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, default=str)
    x("INSERT INTO steps (run_id, ts, kind, name, payload) VALUES (?,?,?,?,?)",
      (run_id, now(), kind, name, text[:20000]))


# --- outputs --------------------------------------------------------------
def add_finding(run_id, title, detail, severity, source) -> int:
    return x("INSERT INTO findings (run_id, ts, title, detail, severity, source) VALUES (?,?,?,?,?,?)",
             (run_id, now(), title, detail, severity, source))


def add_plan(run_id, payload: dict) -> int:
    """Latest experiment plan (observed data + suggestions) for the UI chart."""
    return x("INSERT INTO plans (run_id, ts, payload) VALUES (?,?,?)",
             (run_id, now(), json.dumps(payload, ensure_ascii=False, default=str)))


def add_approval(run_id, tool, tool_input, reason) -> int:
    return x("INSERT INTO approvals (run_id, ts, tool, input, reason) VALUES (?,?,?,?,?)",
             (run_id, now(), tool, json.dumps(tool_input, ensure_ascii=False), reason))


# --- token budget ---------------------------------------------------------
def add_usage(input_tokens: int, output_tokens: int) -> None:
    d = date.today().isoformat()
    x("""INSERT INTO usage (day, input_tokens, output_tokens, calls) VALUES (?,?,?,1)
         ON CONFLICT(day) DO UPDATE SET input_tokens=input_tokens+excluded.input_tokens,
         output_tokens=output_tokens+excluded.output_tokens, calls=calls+1""",
      (d, input_tokens, output_tokens))


def usage_today() -> dict:
    rows = q("SELECT * FROM usage WHERE day=?", (date.today().isoformat(),))
    return rows[0] if rows else {"day": date.today().isoformat(), "input_tokens": 0,
                                 "output_tokens": 0, "calls": 0}
