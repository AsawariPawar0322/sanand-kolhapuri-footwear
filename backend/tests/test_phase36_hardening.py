"""
Phase 3.6 — Global Cross-Route Idempotency, Razorpay Concurrency & Reconciliation,
Online Payment Route Consistency, and Alembic Migration Verification.
Runs against isolated temporary SQLite DBs via conftest.py / tempfile.
"""
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import OrderIdempotency, Product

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


def test_p36_global_cross_route_idempotency_and_isolation():
    asawari = _login("asawari@gmail.com", "customer123")
    arya = _login("arya@gmail.com", "customer123")
    prods = client.get("/api/customer/products").json()
    classic = next(p for p in prods if "Classic" in p["name"])
    _set_stock(classic["id"], 20)

    # 1. Same key + SAME payload on /api/customer/orders -> /api/orders replays exact order
    key_a = "p36-global-key-alpha"
    direct_body = {
        "product_id": classic["id"], "size": "8", "quantity": 1,
        "delivery_address": "Flat 402, Rajwada Residency, Kolhapur", "payment_method": "COD",
    }
    r1 = client.post("/api/customer/orders", headers={**asawari, "Idempotency-Key": key_a}, json=direct_body)
    assert r1.status_code == 200, r1.text
    ord_num = r1.json()["order_number"]

    r2 = client.post("/api/orders", headers={**asawari, "Idempotency-Key": key_a}, json=direct_body)
    assert r2.status_code == 200, r2.text
    assert r2.json()["order_number"] == ord_num

    # Phase 3.7: Same key with DIFFERENT payload (different address/pincode/phone) on /api/payments/create-order -> 409
    r3 = client.post("/api/payments/create-order", headers={**asawari, "Idempotency-Key": key_a}, json={
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
        "delivery_address": "Flat 402, Rajwada Residency", "area": "Shivaji Park",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
        "customer_phone": "9822012345", "payment_method": "COD",
    })
    assert r3.status_code == 409, r3.text
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 19

    # 2. Same key + SAME payload across /api/customer/orders -> /api/orders replays; differing payload -> 409
    key_b = "p36-global-key-beta"
    p1 = client.post("/api/payments/create-order", headers={**asawari, "Idempotency-Key": key_b}, json={
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
        "delivery_address": "Flat 402, Rajwada Residency", "area": "Shivaji Park",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
        "customer_phone": "9822012345", "payment_method": "COD",
    })
    assert p1.status_code == 200, p1.text
    assert client.post("/api/customer/orders", headers={**asawari, "Idempotency-Key": key_b}, json=direct_body).status_code == 409
    assert client.post("/api/orders", headers={**asawari, "Idempotency-Key": key_b}, json=direct_body).status_code == 409
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 18

    # 3. Customer isolation: Arya using exact SAME key creates Arya's own separate order
    ra = client.post("/api/customer/orders", headers={**arya, "Idempotency-Key": key_a}, json=direct_body)
    assert ra.status_code == 200, ra.text
    assert ra.json()["order_number"] != ord_num
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 17

    # 4. Simultaneous cross-route race with SAME key & SAME payload -> exactly 1 order & 1 stock deduction
    race_key = "p36-cross-race-001"
    def _hit(target):
        c = TestClient(app)
        path = "/api/customer/orders" if target == "cust" else "/api/orders"
        return c.post(path, headers={**asawari, "Idempotency-Key": race_key}, json=direct_body)

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(_hit, ["cust", "central", "cust", "central"]))
    assert all(r.status_code == 200 for r in results), [(r.status_code, r.text[:100]) for r in results]
    nums = {r.json()["order_number"] for r in results}
    assert len(nums) == 1, f"Cross-route race created duplicate orders: {nums}"
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 16


def test_p36_legacy_online_payment_rejected_cleanly():
    cust = _login("asawari@gmail.com", "customer123")
    owner = _login("bhanudas@artisanos.com", "bhanudas123")
    prods = client.get("/api/customer/products").json()
    classic = next(p for p in prods if "Classic" in p["name"])
    _set_stock(classic["id"], 10)

    c_body = {
        "product_id": classic["id"], "size": "8", "quantity": 1,
        "delivery_address": "Flat 402, Rajwada Residency", "payment_method": "ONLINE",
    }
    for path in ("/api/customer/orders", "/api/orders"):
        r = client.post(path, headers={**cust, "Idempotency-Key": f"p36-bad-onl-{path}"}, json=c_body)
        assert r.status_code == 400 and "/api/payments/create-order" in r.json()["detail"]

    r_own = client.post("/api/owner/orders", headers={**owner, "Idempotency-Key": "p36-bad-onl-owner"}, json={
        "customer_name": "Walk-In", "product_id": classic["id"], "product_name": classic["name"],
        "size": "8", "quantity": 1, "payment_method": "ONLINE",
    })
    assert r_own.status_code == 400 and "/api/payments/create-order" in r_own.json()["detail"]
    # Zero stock deducted & rejected validation released idempotency slot
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 10


def test_p36_razorpay_concurrency_and_reconciliation():
    cust = _login("asawari@gmail.com", "customer123")
    prods = client.get("/api/customer/products").json()
    classic = next(p for p in prods if "Classic" in p["name"])
    _set_stock(classic["id"], 15)

    body = {
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
        "delivery_address": "Flat 402, Rajwada Residency", "area": "Shivaji Park",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
        "customer_phone": "9822012345", "payment_method": "ONLINE",
    }

    # 1. Simultaneous ONLINE checkouts with SAME key -> Razorpay called EXACTLY ONCE
    rzp_calls = []
    lock = threading.Lock()

    def _fake_create_rzp(amount_paise, receipt, notes):
        time.sleep(0.25)
        with lock:
            rzp_calls.append(receipt)
        return {"id": "order_rzp_single_001", "amount": amount_paise, "currency": "INR"}

    with patch.object(settings, "RAZORPAY_KEY_ID", "rzp_test_key"), \
         patch.object(settings, "RAZORPAY_KEY_SECRET", "rzp_test_secret"), \
         patch("backend.app.routers.payment_routes._create_razorpay_order", side_effect=_fake_create_rzp):
        def _req(_):
            c = TestClient(app)
            return c.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": "p36-rzp-race-1"}, json=body)
        with ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(_req, range(4)))

    assert len(rzp_calls) == 1, f"Orphaned Razorpay orders created! calls={len(rzp_calls)}"
    assert all(r.status_code == 200 for r in results), [(r.status_code, r.text[:100]) for r in results]
    assert {r.json()["razorpay_order_id"] for r in results} == {"order_rzp_single_001"}
    assert {r.json()["orders"][0]["order_number"] for r in results} == {results[0].json()["orders"][0]["order_number"]}
    assert results[0].json()["orders"][0]["payment_status"] == "Pending"
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 14

    # 2. Ambiguous gateway timeout -> needs_reconciliation -> retry finds existing Razorpay order by receipt (NO second create!)
    timeout_calls = []
    def _timeout_rzp(amount_paise, receipt, notes):
        timeout_calls.append(receipt)
        raise HTTPException(status_code=502, detail="Could not reach payment gateway: timed out")

    with patch.object(settings, "RAZORPAY_KEY_ID", "rzp_test_key"), \
         patch.object(settings, "RAZORPAY_KEY_SECRET", "rzp_test_secret"), \
         patch("backend.app.routers.payment_routes._create_razorpay_order", side_effect=_timeout_rzp):
        rt = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": "p36-rzp-reconcile-1"}, json=body)
    assert rt.status_code == 502
    assert len(timeout_calls) == 1
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 14

    db = SessionLocal()
    try:
        slot = db.query(OrderIdempotency).filter(OrderIdempotency.idempotency_key == "p36-rzp-reconcile-1").first()
        assert slot is not None and slot.status == "needs_reconciliation"
        assert slot.checkout_ref == timeout_calls[0]
    finally:
        db.close()

    with patch.object(settings, "RAZORPAY_KEY_ID", "rzp_test_key"), \
         patch.object(settings, "RAZORPAY_KEY_SECRET", "rzp_test_secret"), \
         patch("backend.app.routers.payment_routes._find_razorpay_order_by_receipt", return_value=("found", {"id": "order_reconciled_999", "receipt": timeout_calls[0], "amount": int(round(classic["price"] * 100)), "currency": "INR"})) as mock_find, \
         patch("backend.app.routers.payment_routes._create_razorpay_order", side_effect=AssertionError("Must not create duplicate Razorpay order on reconciliation!")):
        rr = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": "p36-rzp-reconcile-1"}, json=body)
    assert rr.status_code == 200, rr.text
    assert mock_find.called
    assert rr.json()["razorpay_order_id"] == "order_reconciled_999"
    assert rr.json()["orders"][0]["payment_status"] == "Pending"
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 13


def test_p36_alembic_fresh_legacy_and_postgres_ddl():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    tmp_dir = tempfile.mkdtemp(prefix="artisanos_alembic_test_")
    fresh_db = os.path.join(tmp_dir, "fresh.db").replace("\\", "/")
    legacy_db = os.path.join(tmp_dir, "legacy.db").replace("\\", "/")

    def _run_alembic(url: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "alembic", "-x", f"url={url}", *args],
            cwd=repo_root, capture_output=True, text=True, check=False,
        )

    # 1. Fresh DB upgrade head
    res_fresh = _run_alembic(f"sqlite:///{fresh_db}", "upgrade", "head")
    assert res_fresh.returncode == 0, res_fresh.stderr
    conn = sqlite3.connect(fresh_db)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"users", "orders", "payments", "payment_webhook_events", "wishlist_items", "product_reviews", "order_idempotency_keys"} <= tables
    conn.close()

    # 2. Legacy DB (0001) with existing customer/product/order -> upgrade head preserves all data
    res_leg1 = _run_alembic(f"sqlite:///{legacy_db}", "upgrade", "0001_initial_schema")
    assert res_leg1.returncode == 0, res_leg1.stderr
    conn = sqlite3.connect(legacy_db)
    conn.execute("INSERT INTO users (id, name, email, hashed_password, role) VALUES (1, 'Legacy Cust', 'legacy@example.com', 'hash', 'CUSTOMER')")
    conn.execute("INSERT INTO products (id, name, price, stock, is_active) VALUES (1, 'Legacy Classic', 1299.0, 5, 1)")
    conn.execute("INSERT INTO orders (id, order_number, customer_id, customer_name, product_id, product_name, size, quantity, unit_price, total_amount, status, payment_status) VALUES (1, 'ORD-001', 1, 'Legacy Cust', 1, 'Legacy Classic', '8', 1, 1299.0, 1299.0, 'Pending', 'COD')")
    conn.commit()
    conn.close()

    res_leg2 = _run_alembic(f"sqlite:///{legacy_db}", "upgrade", "head")
    assert res_leg2.returncode == 0, res_leg2.stderr
    conn = sqlite3.connect(legacy_db)
    row = conn.execute("SELECT order_number, customer_name, refund_status, stock_restored FROM orders WHERE id=1").fetchone()
    assert row == ("ORD-001", "Legacy Cust", "None", 0), row
    conn.close()

    # Downgrade -> re-upgrade cycle clean
    res_down = _run_alembic(f"sqlite:///{legacy_db}", "downgrade", "0001_initial_schema")
    assert res_down.returncode == 0, res_down.stderr
    res_reup = _run_alembic(f"sqlite:///{legacy_db}", "upgrade", "head")
    assert res_reup.returncode == 0, res_reup.stderr

    # 3. PostgreSQL offline SQL DDL generation
    res_pg = _run_alembic("postgresql://user:pass@localhost:5432/sanand", "upgrade", "head", "--sql")
    assert res_pg.returncode == 0, res_pg.stderr
    ddl = res_pg.stdout
    assert "CREATE TABLE order_idempotency_keys" in ddl
    assert "uq_order_idem_user_key" in ddl
    assert "uq_payment_customer_idem" in ddl
    assert "PRAGMA" not in ddl.upper() and "AUTOINCREMENT" not in ddl.upper()
