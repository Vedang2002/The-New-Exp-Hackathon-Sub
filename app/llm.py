"""The only place that talks to the model. LLM_PROVIDER=anthropic|openai picks the backend.

The rest of the app always sees Anthropic-shaped responses (content blocks of type text / tool_use, stop_reason,
usage), so switching provider never touches agent.py or tools.py.
"""
import base64
import json
import mimetypes
from pathlib import Path
from types import SimpleNamespace as NS

from . import config, store

_client = None
if not config.DRY_RUN:
    if config.PROVIDER == "openai":
        import openai

        _client = openai.OpenAI(api_key=config.OPENAI_API_KEY)
    else:
        import anthropic

        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)


class BudgetExceeded(RuntimeError):
    pass


def _check_budget() -> None:
    u = store.usage_today()
    if u["input_tokens"] + u["output_tokens"] >= config.DAILY_TOKEN_CAP:
        raise BudgetExceeded("Daily token cap reached (DAILY_TOKEN_CAP).")


def chat(system: str, messages: list, tools: list | None = None, max_tokens: int = 2048, model: str | None = None):
    """One model call. Returns the raw response (content blocks, stop_reason, usage)."""
    if config.DRY_RUN:
        raise RuntimeError("DRY_RUN: set ANTHROPIC_API_KEY or OPENAI_API_KEY in .env")
    _check_budget()
    if config.PROVIDER == "openai":
        return _openai_chat(system, messages, tools, max_tokens, model)
    # Prompt caching: system prompt + tool list are identical on every step of a run, so cache them.
    sys_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    kwargs = dict(model=model or config.MODEL, system=sys_blocks, messages=messages, max_tokens=max_tokens)
    if tools:
        tools = [dict(t) for t in tools]
        tools[-1]["cache_control"] = {"type": "ephemeral"}
        kwargs["tools"] = tools
    resp = _client.messages.create(**kwargs)
    u = resp.usage
    cached = (getattr(u, "cache_creation_input_tokens", 0) or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
    store.add_usage(u.input_tokens + cached, u.output_tokens)
    return resp


# ------------------------------------------------------------------ OpenAI adapter
def _get(block, key):
    return block.get(key) if isinstance(block, dict) else getattr(block, key, None)


def to_openai_messages(system: str, messages: list) -> list:
    """Anthropic-style history (what agent.py keeps) -> Chat Completions messages."""
    out = [{"role": "system", "content": system}]
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            out.append({"role": m["role"], "content": content})
            continue
        if m["role"] == "assistant":
            text = "".join(_get(b, "text") or "" for b in content if _get(b, "type") == "text")
            calls = [{"id": _get(b, "id"), "type": "function",
                      "function": {"name": _get(b, "name"), "arguments": json.dumps(_get(b, "input") or {})}}
                     for b in content if _get(b, "type") == "tool_use"]
            msg = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
            continue
        parts = []
        for b in content:
            kind = _get(b, "type")
            if kind == "tool_result":
                c = _get(b, "content")
                out.append({"role": "tool", "tool_call_id": _get(b, "tool_use_id"),
                            "content": c if isinstance(c, str) else json.dumps(c, default=str)})
            elif kind == "text":
                parts.append({"type": "text", "text": _get(b, "text")})
            elif kind == "image":
                src = _get(b, "source")
                parts.append({"type": "image_url",
                              "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"}})
            elif kind == "document":
                src = _get(b, "source")
                parts.append({"type": "file", "file": {"filename": "document.pdf",
                                                       "file_data": f"data:{src['media_type']};base64,{src['data']}"}})
        if parts:
            out.append({"role": "user", "content": parts})
    return out


def from_openai_response(resp) -> NS:
    """Chat Completions response -> Anthropic-shaped object the agent loop understands."""
    choice = resp.choices[0]
    msg = choice.message
    blocks = []
    if msg.content:
        blocks.append(NS(type="text", text=msg.content))
    for tc in msg.tool_calls or []:
        fn = getattr(tc, "function", None)
        if fn is None:
            continue
        try:
            args = json.loads(fn.arguments or "{}")
        except json.JSONDecodeError:
            args = {"_unparseable_arguments": fn.arguments}
        blocks.append(NS(type="tool_use", id=tc.id, name=fn.name, input=args))
    if any(b.type == "tool_use" for b in blocks):
        stop = "tool_use"
    elif choice.finish_reason == "length":
        stop = "max_tokens"
    else:
        stop = "end_turn"
    u = resp.usage
    usage = NS(input_tokens=getattr(u, "prompt_tokens", 0) or 0, output_tokens=getattr(u, "completion_tokens", 0) or 0)
    return NS(content=blocks, stop_reason=stop, usage=usage)


def _openai_chat(system, messages, tools, max_tokens, model):
    kwargs = dict(model=model or config.MODEL, messages=to_openai_messages(system, messages),
                  # reasoning models spend part of this budget thinking; leave them room
                  max_completion_tokens=max_tokens * 4)
    if tools:
        kwargs["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                              "parameters": t["input_schema"]}} for t in tools]
    resp = from_openai_response(_client.chat.completions.create(**kwargs))
    store.add_usage(resp.usage.input_tokens, resp.usage.output_tokens)
    return resp


# ------------------------------------------------------------------ helpers
def ask(prompt: str, system: str = "Be precise and brief.", max_tokens: int = 1024) -> str:
    resp = chat(system, [{"role": "user", "content": prompt}], max_tokens=max_tokens)
    return "".join(b.text for b in resp.content if b.type == "text")


def read_document(path: Path, question: str) -> str:
    """Send a PDF or image to the model (vision) and ask about it. Use for scans, handwriting, foreign languages."""
    if config.DRY_RUN:
        return f"[dry run] would read {path.name} for: {question}"
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    data = base64.standard_b64encode(path.read_bytes()).decode()
    if mime == "application/pdf":
        block = {"type": "document", "source": {"type": "base64", "media_type": mime, "data": data}}
    elif mime in ("image/png", "image/jpeg", "image/gif", "image/webp"):
        block = {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
    else:
        raise ValueError(f"read_document supports PDF and images, not {mime}")
    content = [block, {"type": "text", "text": question +
                       "\nQuote exact numbers and note anything crossed out, handwritten or unclear."}]
    key = (path.resolve(), path.stat().st_mtime, question)
    if key in _doc_cache:  # same file, same question: don't pay twice
        return _doc_cache[key]
    resp = chat("You read documents exactly: lab reports, plots, tables, scans. Never guess a number.",
                [{"role": "user", "content": content}], max_tokens=2048, model=config.MODEL_FAST)
    _doc_cache[key] = "".join(b.text for b in resp.content if b.type == "text")
    return _doc_cache[key]


_doc_cache: dict = {}
