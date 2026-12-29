"""
Phase 3.7 — Idempotency Payload Fingerprinting, Strict Razorpay Reconciliation
(receipt/id/amount/currency/timeout checks), and Alembic 0003 migration verification.
Runs against isolated temporary SQLite DBs via conftest.py / tempfile.
"""
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import OrderIdempotency, Product
from backend.app.routers.payment_routes import _find_razorpay_order_by_receipt

client = TestClient(app)


def _login(email: str, password: str) -> dict:
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _set_stock(pid: int, stock: int) -> None:
    db = SessionLocal()
    try:
        p = db.query(Product).filter(Product.id == pid).first()
        p.stock = stock
        db.commit()
    finally:
        db.close()


class _MockHttpResp:
    def __init__(self, payload: dict, status: int = 200):
        self.status = status
        self._bytes = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._bytes

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_p37_idempotency_fingerprint_cod_and_online():
    cust = _login("asawari@gmail.com", "customer123")
    prods = client.get("/api/customer/products").json()
    classic = next(p for p in prods if "Classic" in p["name"])
    bota = next(p for p in prods if "Bota" in p["name"])
    _set_stock(classic["id"], 20)
    _set_stock(bota["id"], 20)

    # COD baseline + exact replay
    key_cod = "p37-fp-cod-001"
    base_cod = {
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
        "delivery_address": "Flat 402, Rajwada Residency", "area": "Shivaji Park",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
        "customer_phone": "9822012345", "customer_note": "Call before arrival",
        "payment_method": "COD",
    }
    ok1 = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": key_cod}, json=base_cod)
    assert ok1.status_code == 200, ok1.text
    # Same key + formatted whitespace/phone equivalent -> 200 replay
    replay = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": key_cod}, json={
        **base_cod, "delivery_address": "  Flat 402,  Rajwada Residency ", "customer_phone": "98220 12345",
    })
    assert replay.status_code == 200 and replay.json().get("idempotent_replay") is True
    assert replay.json()["orders"][0]["order_number"] == ok1.json()["orders"][0]["order_number"]

    # Every payload mutation with SAME key MUST return 409 Conflict
    mutations = [
        {"payment_method": "ONLINE"},
        {"items": [{"product_id": classic["id"], "size": "9", "quantity": 1}]},
        {"items": [{"product_id": classic["id"], "size": "8", "quantity": 2}]},
        {"items": [{"product_id": bota["id"], "size": "8", "quantity": 1}]},
        {"delivery_address": "99 Different Street"},
        {"pincode": "416003"},
        {"customer_note": "Gift wrap"},
        {"customer_phone": "9999999999"},
    ]
    for idx, mut in enumerate(mutations):
        r = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": key_cod}, json={**base_cod, **mut})
        assert r.status_code == 409, f"Mutation #{idx} {mut} expected 409, got {r.status_code}: {r.text}"

    # Stock deducted strictly once
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 19
    assert client.get(f"/api/customer/products/{bota['id']}").json()["stock"] == 20

    # ONLINE baseline + replay + COD switch rejected 409
    key_onl = "p37-fp-onl-001"
    base_onl = {**base_cod, "payment_method": "ONLINE"}
    o1 = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": key_onl}, json=base_onl)
    assert o1.status_code == 200, o1.text
    o2 = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": key_onl}, json=base_onl)
    assert o2.status_code == 200 and o2.json().get("idempotent_replay") is True
    o_bad = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": key_onl}, json=base_cod)
    assert o_bad.status_code == 409
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 18


def test_p37_razorpay_receipt_lookup_strict_checks():
    receipt = "CHK-AABBCC112233"
    amt = 129900

    with patch.object(settings, "RAZORPAY_KEY_ID", "rzp_test_k"), \
         patch.object(settings, "RAZORPAY_KEY_SECRET", "rzp_test_s"):

        # 1. Exact valid match
        with patch("urllib.request.urlopen", return_value=_MockHttpResp({
            "items": [{"id": "order_ok_1", "receipt": receipt, "amount": amt, "currency": "INR"}]
        })):
            st, val = _find_razorpay_order_by_receipt(receipt, amt, "INR")
            assert st == "found" and val["id"] == "order_ok_1"

        # 2. Returned item has DIFFERENT receipt -> NOT blindly trusted!
        with patch("urllib.request.urlopen", return_value=_MockHttpResp({
            "items": [{"id": "order_other", "receipt": "CHK-WRONG", "amount": amt, "currency": "INR"}]
        })):
            st, _ = _find_razorpay_order_by_receipt(receipt, amt, "INR")
            assert st == "not_found"

        # 3. Mismatched amount -> mismatch
        with patch("urllib.request.urlopen", return_value=_MockHttpResp({
            "items": [{"id": "order_bad_amt", "receipt": receipt, "amount": amt + 100, "currency": "INR"}]
        })):
            st, msg = _find_razorpay_order_by_receipt(receipt, amt, "INR")
            assert st == "mismatch" and "amount" in msg.lower()

        # 4. Mismatched currency -> mismatch
        with patch("urllib.request.urlopen", return_value=_MockHttpResp({
            "items": [{"id": "order_usd", "receipt": receipt, "amount": amt, "currency": "USD"}]
        })):
            st, msg = _find_razorpay_order_by_receipt(receipt, amt, "INR")
            assert st == "mismatch" and "currency" in msg.lower()

        # 5. Mismatched provider order ID vs expected -> mismatch
        with patch("urllib.request.urlopen", return_value=_MockHttpResp({
            "items": [{"id": "order_different", "receipt": receipt, "amount": amt, "currency": "INR"}]
        })):
            st, msg = _find_razorpay_order_by_receipt(receipt, amt, "INR", expected_order_id="order_saved_1")
            assert st == "mismatch" and "id mismatch" in msg.lower()

        # 6. Multiple orders sharing same receipt -> mismatch (never guess)
        with patch("urllib.request.urlopen", return_value=_MockHttpResp({
            "items": [
                {"id": "order_dup1", "receipt": receipt, "amount": amt, "currency": "INR"},
                {"id": "order_dup2", "receipt": receipt, "amount": amt, "currency": "INR"},
            ]
        })):
            st, msg = _find_razorpay_order_by_receipt(receipt, amt, "INR")
            assert st == "mismatch" and "multiple" in msg.lower()

        # 7. Lookup timeout / network error -> error (NEVER not_found!)
        with patch("urllib.request.urlopen", side_effect=TimeoutError("read timed out")):
            st, msg = _find_razorpay_order_by_receipt(receipt, amt, "INR")
            assert st == "error" and "timed out" in msg.lower()


def test_p37_reconciliation_refuses_duplicate_create_on_error_or_mismatch():
    cust = _login("asawari@gmail.com", "customer123")
    prods = client.get("/api/customer/products").json()
    classic = next(p for p in prods if "Classic" in p["name"])
    _set_stock(classic["id"], 10)
    body = {
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
        "delivery_address": "Flat 402, Rajwada Residency", "area": "Shivaji Park",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
        "customer_phone": "9822012345", "payment_method": "ONLINE",
    }

    def _timeout_rzp(amount_paise, receipt, notes):
        raise HTTPException(status_code=502, detail="Could not reach payment gateway: timed out")

    # Initial ambiguous timeout -> needs_reconciliation
    with patch.object(settings, "RAZORPAY_KEY_ID", "rzp_test_k"), \
         patch.object(settings, "RAZORPAY_KEY_SECRET", "rzp_test_s"), \
         patch("backend.app.routers.payment_routes._create_razorpay_order", side_effect=_timeout_rzp):
        r0 = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": "p37-rec-guard"}, json=body)
    assert r0.status_code == 502

    # Lookup error -> 502, slot stays needs_reconciliation, _create_razorpay_order NOT called
    with patch.object(settings, "RAZORPAY_KEY_ID", "rzp_test_k"), \
         patch.object(settings, "RAZORPAY_KEY_SECRET", "rzp_test_s"), \
         patch("backend.app.routers.payment_routes._find_razorpay_order_by_receipt", return_value=("error", "temporary 503")), \
         patch("backend.app.routers.payment_routes._create_razorpay_order", side_effect=AssertionError("Must NOT create new order during lookup error!")):
        r_err = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": "p37-rec-guard"}, json=body)
    assert r_err.status_code == 502

    # Lookup mismatch -> 409, slot stays needs_reconciliation, _create_razorpay_order NOT called
    with patch.object(settings, "RAZORPAY_KEY_ID", "rzp_test_k"), \
         patch.object(settings, "RAZORPAY_KEY_SECRET", "rzp_test_s"), \
         patch("backend.app.routers.payment_routes._find_razorpay_order_by_receipt", return_value=("mismatch", "amount mismatch")), \
         patch("backend.app.routers.payment_routes._create_razorpay_order", side_effect=AssertionError("Must NOT create new order during mismatch!")):
        r_mis = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": "p37-rec-guard"}, json=body)
    assert r_mis.status_code == 409

    # Slot remains needs_reconciliation & zero stock deducted
    db = SessionLocal()
    try:
        slot = db.query(OrderIdempotency).filter(OrderIdempotency.idempotency_key == "p37-rec-guard").first()
        assert slot.status == "needs_reconciliation"
    finally:
        db.close()
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 10


def test_p37_alembic_0003_and_postgres_ddl():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    tmp_dir = tempfile.mkdtemp(prefix="artisanos_alembic_0003_")
    db_path = os.path.join(tmp_dir, "test0003.db").replace("\\", "/")

    def _run(*args):
        return subprocess.run(
            [sys.executable, "-m", "alembic", "-x", f"url=sqlite:///{db_path}", *args],
            cwd=repo_root, capture_output=True, text=True, check=False,
        )

    assert _run("upgrade", "0002_phase1_to_36_hardening").returncode == 0
    assert _run("upgrade", "head").returncode == 0
    conn = sqlite3.connect(db_path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(order_idempotency_keys)").fetchall()}
    conn.close()
    assert "request_fingerprint" in cols
    assert _run("downgrade", "0002_phase1_to_36_hardening").returncode == 0
    assert _run("upgrade", "head").returncode == 0

    pg = subprocess.run(
        [sys.executable, "-m", "alembic", "-x", "url=postgresql://user:pass@localhost:5432/sanand", "upgrade", "head", "--sql"],
        cwd=repo_root, capture_output=True, text=True, check=False,
    )
    assert pg.returncode == 0 and "request_fingerprint" in pg.stdout
