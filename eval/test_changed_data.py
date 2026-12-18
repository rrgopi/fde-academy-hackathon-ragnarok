"""The answers must follow the data: run against a changed copy of DATA_DIR, as the judges will.

    python eval/test_changed_data.py
"""
import contextlib
import io
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get("DATA_DIR", ROOT / "data"))
sys.path.insert(0, str(ROOT))

with tempfile.TemporaryDirectory() as folder:
    data = Path(folder) / "data"
    shutil.copytree(SOURCE, data)
    docs = data / "documents"
    bulletins = next(p for p in docs.iterdir() if "Bulletin" in p.name)
    (bulletins / "bulletin_2026-12-14.md").write_text(
        "# Weekly bulletin\n\n- From 13 December 2026, garage G-114 Ganesh Automobiles Pune is back in the cashless network after its audit.\n", encoding="utf-8")
    next((docs / "10_Circulars").glob("*2026-43*")).unlink()
    next((docs / "10_Circulars").glob("*2026-44*")).unlink()
    card = next(docs.glob("26_*"))
    book = openpyxl.load_workbook(card)
    book["Rates_2026"]["C2"] = 2600
    book["Multipliers"]["B4"] = 0.9
    book.save(card)
    db = sqlite3.connect(data / "database" / "lanesure_claims.db")
    claim, customer = db.execute("SELECT claim_no, customer_id FROM claims JOIN policies USING(policy_no) WHERE status='assessed' LIMIT 1").fetchone()
    db.execute("UPDATE claims SET status='approved' WHERE claim_no=?", (claim,))
    db.execute("UPDATE claims SET loss_city='Jaipur' WHERE claim_no IN (SELECT claim_no FROM claims WHERE status='settled' LIMIT 5)")
    tier3 = db.execute("SELECT garage_id FROM garages WHERE city_tier=3 LIMIT 1").fetchone()[0]
    db.commit()
    db.close()

    os.environ.update(DATA_DIR=str(data), LLM_CHAIN="")
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        from app import app as service
        service.retriever()
        service.rules()
    staff, me = service.User(id="ST-003", role="claims_executive"), service.User(id=customer, role="customer")
    checks = [("Can a customer get cashless repair at garage G-114 today?", staff, "yes"),
              ("Was garage G-114 cashless on 1 December 2026?", staff, "no"),
              ("Up to what garage estimate can a collision claim be assessed on photographs today?", staff, "50000"),
              ("Who can approve a flood claim with a payable amount of Rs 1,20,000 in Pune?", staff, "claims executive"),
              (f"What labour rate does LaneSure allow for painting one panel at garage {tier3}?", staff, "2340"),
              ("How many claims from Jaipur have been settled?", staff, "5"),
              (f"What is the status of my claim {claim}?", me, "approved")]
    failed = 0
    for question, user, expected in checks:
        value = str(service.ask(service.Ask(question=question, user=user))["value"]).lower()
        failed += value != expected
        print(f"{'ok  ' if value == expected else 'FAIL'} {question} -> {value}" + ("" if value == expected else f", expected {expected}"))
sys.exit(1 if failed else 0)
