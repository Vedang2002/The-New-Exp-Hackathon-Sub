"""Run ONE real agent run against a tiny planted contradiction. Needs ANTHROPIC_API_KEY in .env.
Run tonight: `make live`. Costs a few cents. Proves the model, tools, delegation and trace work for real."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
tmp = Path(tempfile.mkdtemp())
os.environ.update({"DB_PATH": str(tmp / "live.db"), "DATA_DIR": str(tmp / "data")})
d = tmp / "data"
d.mkdir()
(d / "purchase_orders.csv").write_text("po,part,qty_ordered,supplier\nPO-1,ART-BOOK,8000,Karton Nowak\n")
(d / "goods_receipts.csv").write_text("gr,po,part,qty_received\nGR-9,PO-1,ART-BOOK,80000\n")
(d / "suppliers.json").write_text('[{"name": "Karton Nowak", "email": "orders@nowak.example", "language": "pl"}]')

from app import agent, config, ingest, store  # noqa: E402

if config.DRY_RUN:
    sys.exit("Set ANTHROPIC_API_KEY in .env first.")
store.init()
ingest.sync()
role = sys.argv[1] if len(sys.argv) > 1 else "orchestrator"
rid = store.new_run("Check receipts against orders. If something is wrong, record it and ask the supplier to confirm.",
                    role=role)
print("summary:\n", agent.run_agent(rid, store.q("SELECT goal FROM runs WHERE id=?", (rid,))[0]["goal"], role))
print("\nruns:", [(r["id"], r["role"], r["status"]) for r in store.q("SELECT * FROM runs")])
print("findings:", [f["title"] for f in store.q("SELECT * FROM findings")])
print("approvals:", [(a["tool"], a["input"][:120]) for a in store.q("SELECT * FROM approvals")])
print("tokens:", store.usage_today())
ok = store.q("SELECT COUNT(*) n FROM findings")[0]["n"] > 0
print("\nLIVE TEST", "PASSED" if ok else "FAILED: no finding recorded, check the trace above")
sys.exit(0 if ok else 1)
