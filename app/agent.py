"""Tool-use loop with named agent roles (app/agents/*.md). Every step is logged to the trace."""
import json
from pathlib import Path

from . import config, llm, store, tools

AGENTS_DIR = Path(__file__).parent / "agents"
MAX_DEPTH = 2          # orchestrator -> specialist -> (one more level at most)
KEEP_FULL_RESULTS = 6  # older tool results are trimmed to keep tokens down


def load_roles() -> dict:
    """Each role file: frontmatter (description, tools) + instructions. Add a role = add a file."""
    roles = {}
    for f in sorted(AGENTS_DIR.glob("*.md")):
        text = f.read_text(encoding="utf-8")
        meta, body = {}, text
        if text.startswith("---"):
            head, body = text[3:].split("---", 1)
            for line in head.strip().splitlines():
                k, _, v = line.partition(":")
                meta[k.strip()] = v.strip()
        allowed = meta.get("tools", "all")
        roles[f.stem] = {"description": meta.get("description", ""), "instructions": body.strip(),
                         "tools": None if allowed == "all" else [t.strip() for t in allowed.split(",")]}
    return roles


def depth(run_id: int) -> int:
    d, rid = 0, run_id
    while True:
        row = store.q("SELECT parent_id FROM runs WHERE id=?", (rid,))
        if not row or row[0]["parent_id"] is None:
            return d
        d, rid = d + 1, row[0]["parent_id"]


def system_prompt(role: dict, roles: dict) -> str:
    base = config.PROMPT_PATH.read_text(encoding="utf-8")
    brief = config.BRIEF_PATH.read_text(encoding="utf-8") if config.BRIEF_PATH.exists() else "(no brief yet)"
    team = "\n".join(f"- {n}: {r['description']}" for n, r in roles.items())
    return (f"{base}\n{brief[:12000]}\n\n# Your role\n{role['instructions']}\n\n"
            f"# Roles you can delegate to (if you have the delegate tool)\n{team}")


def _trim(messages: list) -> None:
    results = [m for m in messages if m["role"] == "user" and isinstance(m["content"], list)]
    for m in results[:-KEEP_FULL_RESULTS]:
        for block in m["content"]:
            if block.get("type") == "tool_result" and len(block["content"]) > 400:
                block["content"] = block["content"][:400] + " …[trimmed: call the tool again if needed]"


def run_agent(run_id: int, goal: str, role_name: str = "general") -> str:
    roles = load_roles()
    role = roles.get(role_name) or roles["general"]
    store.log_step(run_id, "goal", role_name, goal)
    if config.DRY_RUN:
        return _dry_run(run_id, role_name)
    specs = [s for s in tools.specs() if role["tools"] is None or s["name"] in role["tools"]]
    messages = [{"role": "user", "content": goal}]
    try:
        for _ in range(config.MAX_AGENT_STEPS):
            resp = llm.chat(system_prompt(role, roles), messages, tools=specs, max_tokens=4096)
            messages.append({"role": "assistant", "content": resp.content})
            for b in resp.content:
                if b.type == "text" and b.text.strip():
                    store.log_step(run_id, "think", role_name, b.text)
            if resp.stop_reason != "tool_use":
                text = "".join(b.text for b in resp.content if b.type == "text")
                store.end_run(run_id, "done", text[:4000])
                return text
            results = []
            for b in resp.content:
                if b.type != "tool_use":
                    continue
                store.log_step(run_id, "tool_call", b.name, b.input)
                out = tools.run(b.name, b.input, run_id)
                store.log_step(run_id, "tool_result", b.name, out)
                results.append({"type": "tool_result", "tool_use_id": b.id,
                                "content": json.dumps(out, ensure_ascii=False, default=str)[:30000]})
            messages.append({"role": "user", "content": results})
            _trim(messages)
        msg = f"Stopped at MAX_AGENT_STEPS={config.MAX_AGENT_STEPS}."
        store.end_run(run_id, "stopped", msg)
        return msg
    except Exception as e:
        store.log_step(run_id, "error", type(e).__name__, str(e))
        store.end_run(run_id, "error", str(e))
        return f"error: {e}"


def _dry_run(run_id: int, role_name: str) -> str:
    """No API key: exercise the plumbing (tools, delegation, approvals) so UI and deploy can be tested."""
    def call(name, args):
        store.log_step(run_id, "tool_call", name, args)
        out = tools.run(name, args, run_id)
        store.log_step(run_id, "tool_result", name, out)
        return out

    n = len(call("list_files", {}).get("files", []))
    if role_name == "orchestrator":
        call("delegate", {"role": "analyst", "goal": "Dry-run sub-task"})
    elif role_name == "physicist":
        board = call("fusion_leaderboard", {})
        call("fusion_start_campaign", {"wavelength": 527, "budget": 30, "campaign": "dry_run_527",
                                       "bounds": ["p1_frac=0.005:0.03"], "reason": "Dry run: lower foot at 527 nm"})
        n = len(board.get("campaigns", []))
    else:
        call("record_finding", {"title": "Dry run", "detail": f"Plumbing works. {n} files visible.",
                                "severity": "low", "source": "list_files"})
        call("send_email", {"to": "test@example.com", "subject": "Dry run approval", "body": "Hello",
                            "reason": "Test the approval flow"})
    summary = f"Dry run as {role_name} complete ({n} files). Set ANTHROPIC_API_KEY for real runs."
    store.end_run(run_id, "done", summary)
    return summary
