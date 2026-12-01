"""Pull data in, detect what changed. A new drop is just the next sync."""
import csv
import hashlib
import io
import json
import urllib.request
import zipfile
from pathlib import Path

from . import config, store

TEXT_EXT = {".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".yaml", ".yml", ".html", ".log", ".eml"}


def _download_archive() -> str:
    req = urllib.request.Request(config.DATA_ARCHIVE_URL)
    if config.DATA_API_TOKEN:
        req.add_header(config.DATA_AUTH_HEADER, config.DATA_AUTH_PREFIX + config.DATA_API_TOKEN)
    with urllib.request.urlopen(req, timeout=60) as r:
        blob = r.read()
    root = config.DATA_DIR.resolve()
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for member in z.infolist():
            target = (root / member.filename).resolve()
            if not str(target).startswith(str(root)):  # zip-slip guard
                continue
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(member))
    return f"downloaded {len(blob)} bytes"


def sync() -> dict:
    """Refresh DATA_DIR (from remote if configured), then diff against what we saw before."""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    note = _download_archive() if config.DATA_ARCHIVE_URL else "local only"
    seen = {r["path"]: r["sha"] for r in store.q("SELECT path, sha FROM files")}
    current, changes = {}, []
    for p in sorted(config.DATA_DIR.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        rel = p.relative_to(config.DATA_DIR).as_posix()
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        current[rel] = sha
        if rel not in seen:
            changes.append((rel, "new"))
            store.x("INSERT INTO files VALUES (?,?,?,?,?)", (rel, sha, p.stat().st_size, store.now(), store.now()))
        elif seen[rel] != sha:
            changes.append((rel, "changed"))
            store.x("UPDATE files SET sha=?, size=?, updated=? WHERE path=?", (sha, p.stat().st_size, store.now(), rel))
    for rel in set(seen) - set(current):
        changes.append((rel, "removed"))
        store.x("DELETE FROM files WHERE path=?", (rel,))
    first_sync = not seen
    if not first_sync:
        for rel, kind in changes:
            store.x("INSERT INTO drops (ts, path, change) VALUES (?,?,?)", (store.now(), rel, kind))
    return {"note": note, "files": len(current), "first_sync": first_sync,
            "changes": [{"path": r, "change": k} for r, k in changes]}


def safe_path(rel: str) -> Path:
    p = (config.DATA_DIR / rel).resolve()
    if not str(p).startswith(str(config.DATA_DIR.resolve())) or not p.is_file():
        raise FileNotFoundError(rel)
    return p


def extract_text(p: Path, max_chars: int = 15000) -> str:
    """Best-effort text from common formats. Scans and images: use llm.read_document instead."""
    ext = p.suffix.lower()
    try:
        if ext in TEXT_EXT:
            text = p.read_text(encoding="utf-8", errors="replace")
        elif ext == ".pdf":
            from pypdf import PdfReader
            text = "\n".join((pg.extract_text() or "") for pg in PdfReader(str(p)).pages)
            if len(text.strip()) < 50:
                text += "\n[little or no text layer: likely a scan, use ask_document]"
        elif ext in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook
            wb = load_workbook(p, read_only=True, data_only=True)
            out = []
            for ws in wb.worksheets:
                buf = io.StringIO()
                w = csv.writer(buf)
                for row in ws.iter_rows(values_only=True):
                    w.writerow(["" if v is None else v for v in row])
                out.append(f"## sheet {ws.title}\n{buf.getvalue()}")
            text = "\n".join(out)
        elif ext == ".docx":
            import docx
            text = "\n".join(par.text for par in docx.Document(str(p)).paragraphs)
        else:
            text = f"[binary file {ext}, {p.stat().st_size} bytes: use ask_document if it is an image]"
    except Exception as e:  # messy data is expected; never crash the agent on one file
        text = f"[could not read: {e}]"
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n[truncated, {len(text)} chars total]"
    return text


def preview_json(p: Path) -> str:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return json.dumps(data, indent=1)[:3000]
    except Exception:
        return ""
