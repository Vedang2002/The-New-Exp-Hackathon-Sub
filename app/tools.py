"""Agent tools. Add challenge-specific tools here with @tool. Keep logic in Python, let the model choose."""
import fnmatch
import smtplib
from email.message import EmailMessage

from . import config, ingest, llm, store

TOOLS: dict[str, dict] = {}


def tool(description: str, schema: dict, needs_approval: bool = False):
    def deco(fn):
        TOOLS[fn.__name__] = {"fn": fn, "description": description, "needs_approval": needs_approval,
                              "schema": {"type": "object", **schema}}
        return fn
    return deco


def specs() -> list[dict]:
    def note(na):  # needs_approval: bool, or a function of the call's arguments (e.g. only for big budgets)
        return " Requires human approval: returns pending." if na is True else (
            " Large requests need human approval: returns pending." if callable(na) else "")
    return [{"name": n, "description": t["description"] + note(t["needs_approval"]),
             "input_schema": t["schema"]} for n, t in TOOLS.items()]


def run(name: str, args: dict, run_id: int) -> dict:
    t = TOOLS.get(name)
    if not t:
        return {"error": f"unknown tool {name}"}
    na = t["needs_approval"]
    if na is True or (callable(na) and na(args)):
        aid = store.add_approval(run_id, name, args, args.get("reason", ""))
        return {"status": "pending_approval", "approval_id": aid,
                "note": "A human must approve this in the UI. Do not retry; continue with other work."}
    try:
        return t["fn"](run_id=run_id, **args)
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def execute_approved(approval: dict) -> dict:
    """Called when a human clicks Approve. Runs the real action."""
    import json
    t = TOOLS[approval["tool"]]
    return t["fn"](run_id=approval["run_id"], **json.loads(approval["input"]))


# ---------------------------------------------------------------- read tools
@tool("List data files with size. Optional glob pattern like '*.csv' or 'suppliers/*'.",
      {"properties": {"pattern": {"type": "string"}}})
def list_files(run_id, pattern: str = "*"):
    rows = store.q("SELECT path, size, updated FROM files ORDER BY path")
    return {"files": [r for r in rows if fnmatch.fnmatch(r["path"], pattern)][:300]}


@tool("Read a data file as text (CSV, JSON, Excel, Word, text PDFs). Large files are truncated.",
      {"properties": {"path": {"type": "string"}, "max_chars": {"type": "integer"}}, "required": ["path"]})
def read_file(run_id, path: str, max_chars: int = 15000):
    return {"path": path, "text": ingest.extract_text(ingest.safe_path(path), max_chars)}


@tool("Find which text files contain a string (case-insensitive). Returns matching lines.",
      {"properties": {"query": {"type": "string"}}, "required": ["query"]})
def search_files(run_id, query: str):
    hits = []
    for r in store.q("SELECT path FROM files"):
        p = ingest.safe_path(r["path"])
        if p.suffix.lower() not in ingest.TEXT_EXT:
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if query.lower() in line.lower():
                hits.append({"path": r["path"], "line": i, "text": line[:300]})
                if len(hits) >= 60:
                    return {"hits": hits, "truncated": True}
    return {"hits": hits}


@tool("Ask a question about a PDF or image using vision. Use for scans, handwriting, stamps, foreign languages.",
      {"properties": {"path": {"type": "string"}, "question": {"type": "string"}}, "required": ["path", "question"]})
def ask_document(run_id, path: str, question: str):
    return {"path": path, "answer": llm.read_document(ingest.safe_path(path), question)}


# ------------------------------------------------------- experiment-loop tools
def _load_table(path: str):
    import pandas as pd
    p = ingest.safe_path(path)
    ext = p.suffix.lower()
    if ext in (".xlsx", ".xlsm", ".xls"):
        return pd.read_excel(p)
    if ext == ".json":
        return pd.read_json(p)
    if ext == ".parquet":
        return pd.read_parquet(p)
    return pd.read_csv(p, sep=None, engine="python")  # sniffs , ; \t


@tool("Profile a table (CSV/TSV/Excel/JSON): shape, column types, missing values, numeric ranges, outliers, "
      "duplicate rows, top values. Use BEFORE trusting experimental results: finds unit mix-ups, failed runs, gaps.",
      {"properties": {"path": {"type": "string"},
                      "columns": {"type": "array", "items": {"type": "string"}, "description": "optional subset"}},
       "required": ["path"]})
def table_stats(run_id, path: str, columns: list | None = None):
    import pandas as pd
    df = _load_table(path)
    if columns:
        df = df[[c for c in columns if c in df.columns]]
    cols = {}
    for c in df.columns[:60]:
        s = df[c]
        info = {"dtype": str(s.dtype), "missing": int(s.isna().sum()), "unique": int(s.nunique())}
        num = pd.to_numeric(s, errors="coerce")
        if num.notna().sum() >= max(3, 0.8 * s.notna().sum()):
            q1, q3 = num.quantile(0.25), num.quantile(0.75)
            iqr = q3 - q1
            info.update({k: round(float(v), 6) for k, v in
                         {"min": num.min(), "median": num.median(), "mean": num.mean(), "max": num.max(),
                          "std": num.std()}.items() if pd.notna(v)})
            info["outliers_iqr"] = int(((num < q1 - 3 * iqr) | (num > q3 + 3 * iqr)).sum()) if iqr > 0 else 0
            info["non_numeric_values"] = int(s.notna().sum() - num.notna().sum())
        else:
            info["top"] = {str(k): int(v) for k, v in s.astype(str).value_counts().head(5).items()}
        cols[str(c)] = info
    return {"path": path, "rows": len(df), "columns": len(df.columns), "duplicate_rows": int(df.duplicated().sum()),
            "column_stats": cols, "head": df.head(5).to_dict(orient="records")}


@tool("Suggest which experiments to run next (Bayesian optimisation: Gaussian process + expected improvement). "
      "Fits on finished experiments in `path` (numeric `features` -> `target`). Scores rows of `candidates_path` "
      "if given, else random points inside the observed ranges. Returns ranked suggestions with predicted value, "
      "uncertainty and model fit quality. Use for 'what should we test next with a limited budget'.",
      {"properties": {"path": {"type": "string", "description": "table of finished experiments"},
                      "target": {"type": "string", "description": "result column to optimise"},
                      "features": {"type": "array", "items": {"type": "string"}, "description": "input columns"},
                      "goal": {"type": "string", "enum": ["maximize", "minimize"]},
                      "n": {"type": "integer", "description": "how many suggestions (default 5)"},
                      "candidates_path": {"type": "string", "description": "optional table of untested candidates"},
                      "explore": {"type": "number", "description": "0 = exploit best guess, 0.1 = balanced, "
                                                                     "1 = explore unknown regions (default 0.01)"},
                      "min_spacing": {"type": "number", "description": "minimum distance between suggestions as a "
                                                                         "fraction of each range (default 0.1)"}},
       "required": ["path", "target", "features"]})
def suggest_next_experiments(run_id, path, target, features, goal="maximize", n=5, candidates_path=None,
                             explore=0.01, min_spacing=0.1):
    import numpy as np
    import pandas as pd
    from scipy.stats import norm
    from sklearn.gaussian_process import GaussianProcessRegressor
    from sklearn.gaussian_process.kernels import ConstantKernel, Matern, WhiteKernel
    from sklearn.model_selection import cross_val_score

    df = _load_table(path)
    missing = [c for c in [target, *features] if c not in df.columns]
    if missing:
        return {"error": f"columns not found: {missing}", "available": list(map(str, df.columns))}
    data = df[[*features, target]].apply(pd.to_numeric, errors="coerce")
    dropped = int(data.isna().any(axis=1).sum())
    data = data.dropna()
    if len(data) < 3:
        return {"error": f"only {len(data)} usable rows after dropping {dropped} with missing/non-numeric values"}
    X, y = data[features].to_numpy(float), data[target].to_numpy(float)
    sign = 1.0 if goal == "maximize" else -1.0
    lo, hi = X.min(axis=0), X.max(axis=0)
    scale = np.where(hi > lo, hi - lo, 1.0)
    Xs = (X - lo) / scale
    ym, ysd = y.mean(), (y.std() or 1.0)
    kernel = ConstantKernel(1.0) * Matern(length_scale=np.ones(len(features)), nu=2.5) + WhiteKernel(1e-2)
    gp = GaussianProcessRegressor(kernel=kernel, normalize_y=False, n_restarts_optimizer=3, random_state=0)
    gp.fit(Xs, (y - ym) / ysd)
    fit_r2 = None
    if len(data) >= 8:
        fit_r2 = round(float(cross_val_score(GaussianProcessRegressor(kernel=gp.kernel_, optimizer=None),
                                             Xs, (y - ym) / ysd, cv=min(5, len(data)), scoring="r2").mean()), 3)

    if candidates_path:
        cand_df = _load_table(candidates_path)
        if [c for c in features if c not in cand_df.columns]:
            return {"error": "candidates table lacks feature columns", "available": list(map(str, cand_df.columns))}
        cand_df = cand_df[cand_df[features].apply(pd.to_numeric, errors="coerce").notna().all(axis=1)]
        C = cand_df[features].to_numpy(float)
        source = f"{len(C)} candidates from {candidates_path}"
    else:
        rng = np.random.default_rng(0)
        C = lo + rng.random((4000, len(features))) * (hi - lo)
        cand_df = None
        source = "4000 random points inside the observed ranges (no extrapolation)"
    mu, sd = gp.predict((C - lo) / scale, return_std=True)
    mu, sd = mu * ysd + ym, np.maximum(sd * ysd, 1e-12)
    best = (sign * y).max()
    imp = sign * mu - best - explore * ysd
    z = imp / sd
    ei = imp * norm.cdf(z) + sd * norm.pdf(z)
    order = np.argsort(-ei)
    picks, chosen = [], []
    Cs = (C - lo) / scale
    for i in order:
        # a batch of near-identical experiments wastes the lab's budget: keep suggestions apart
        if any(np.linalg.norm(Cs[i] - Cs[j]) < min_spacing for j in chosen):
            continue
        chosen.append(i)
        row = {f: round(float(v), 6) for f, v in zip(features, C[i])}
        if cand_df is not None:
            row["candidate_row"] = int(cand_df.index[i])
        picks.append({**row, "predicted": round(float(mu[i]), 6), "uncertainty_1sd": round(float(sd[i]), 6),
                      "expected_improvement": round(float(ei[i]), 6)})
        if len(picks) >= n:
            break
    best_idx = int(np.argmax(sign * y))
    result = {"goal": f"{goal} {target}", "trained_on": len(data), "rows_dropped": dropped,
              "best_so_far": {**{f: float(X[best_idx][j]) for j, f in enumerate(features)}, target: float(y[best_idx])},
              "model_fit_cv_r2": fit_r2, "kernel": str(gp.kernel_), "searched": source, "suggestions": picks,
              "note": "Predictions are only as good as the data: check table_stats first. Low or negative cv_r2 = "
                      "the model is guessing; prefer exploratory experiments and say so."}
    # For the UI chart: the finished experiments, this plan, and (1-2 inputs) the model's prediction over a grid.
    # Not sent back to the model (saves tokens).
    landscape = None
    if len(features) in (1, 2):
        k = 120 if len(features) == 1 else 48
        axes = [np.linspace(lo[j], hi[j], k) for j in range(len(features))]
        G = np.array(np.meshgrid(*axes, indexing="xy")).reshape(len(features), -1).T
        gm, gs = gp.predict((G - lo) / scale, return_std=True)
        gm, gs = gm * ysd + ym, gs * ysd
        shape = (k,) if len(features) == 1 else (k, k)
        landscape = {"axes": [a.round(6).tolist() for a in axes],
                     "mean": gm.reshape(shape).round(5).tolist(), "sd": gs.reshape(shape).round(5).tolist()}
    store.add_plan(run_id, {**result, "path": path, "target": target, "features": features, "direction": goal,
                            "landscape": landscape,
                            "observed": [{**{f: float(v) for f, v in zip(features, X[i])}, target: float(y[i])}
                                         for i in range(min(len(y), 1000))]})
    return result


# --------------------------------------------------------------- team tools
@tool("Hand a sub-task to a specialist agent role and get its summary back. Give a precise goal and the files to use.",
      {"properties": {"role": {"type": "string"}, "goal": {"type": "string"}}, "required": ["role", "goal"]})
def delegate(run_id, role: str, goal: str):
    from . import agent
    roles = agent.load_roles()
    if role not in roles:
        return {"error": f"unknown role '{role}'", "roles": list(roles)}
    if agent.depth(run_id) >= agent.MAX_DEPTH:
        return {"error": "max delegation depth reached: do this sub-task yourself"}
    child = store.new_run(goal, f"delegated by #{run_id}", role=role, parent_id=run_id)
    return {"run_id": child, "role": role, "summary": agent.run_agent(child, goal, role)}


# --------------------------------------------------------------- write tools
@tool("Record a finding for the team: a problem, contradiction or risk, with the source file(s) as evidence.",
      {"properties": {"title": {"type": "string"}, "detail": {"type": "string"},
                      "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                      "source": {"type": "string", "description": "file paths / lines that prove it"}},
       "required": ["title", "detail", "severity", "source"]})
def record_finding(run_id, title, detail, severity, source):
    return {"finding_id": store.add_finding(run_id, title, detail, severity, source)}


@tool("Send an email to an external party (e.g. supplier, customer). Write it in the recipient's language.",
      {"properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"},
                      "reason": {"type": "string", "description": "why this mail, for the approver"}},
       "required": ["to", "subject", "body", "reason"]},
      needs_approval=True)
def send_email(run_id, to, subject, body, reason=""):
    if not config.SMTP_HOST:
        return {"status": "logged_not_sent", "note": "SMTP not configured", "to": to, "subject": subject}
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = config.SMTP_FROM, to, subject
    msg.set_content(body)
    with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as s:
        s.starttls()
        s.login(config.SMTP_USER, config.SMTP_PASSWORD)
        s.send_message(msg)
    return {"status": "sent", "to": to, "subject": subject}


# challenge tools live in their own modules; importing registers them
from . import fusion_tools  # noqa: E402,F401
