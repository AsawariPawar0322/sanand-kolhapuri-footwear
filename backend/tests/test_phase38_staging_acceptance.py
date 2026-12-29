"""
Phase 3.8 — Staging Guards, Razorpay Test Mode Lifecycle (mocked gateway HTTP),
and Full End-to-End Staging Acceptance Suite.
Note: External Razorpay API calls are mocked here because no rzp_test_* credentials
are configured locally. Live Razorpay Test Mode still requires real test keys.
"""
import hashlib
import hmac
import json
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import Product
from backend.tests.conftest import redact_db_url, validate_staging_pg_url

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


def _rzp_sig(order_id: str, payment_id: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), f"{order_id}|{payment_id}".encode("utf-8"), hashlib.sha256).hexdigest()


def test_p38_conftest_staging_postgres_safety_guards():
    # Normalizes postgres:// and allows staging / test DB names
    norm = validate_staging_pg_url("postgres://u:supersecret@db.example.com:5432/sanand_staging")
    assert norm == "postgresql://u:supersecret@db.example.com:5432/sanand_staging"
    assert "supersecret" not in redact_db_url(norm)

    # Rejects non-Postgres, missing DB name, production/live names, and ambiguous DB names
    for bad in (
        "sqlite:///local.db",
        "postgresql://u:p@host:5432/",
        "postgresql://u:p@host:5432/sanand_production",
        "postgresql://u:p@host:5432/sanand_prod",
        "postgresql://u:p@host:5432/footwear_live",
        "postgresql://u:p@host:5432/artisanos_main",
    ):
        with pytest.raises(RuntimeError):
            validate_staging_pg_url(bad)

    # Ambiguous name allowed only with explicit opt-in override
    assert validate_staging_pg_url("postgresql://u:p@host:5432/custom_ephemeral", allow_override=True).startswith("postgresql://")


def test_p38_staging_blocks_live_razorpay_keys_and_demo_mode():
    cust = _login("asawari@gmail.com", "customer123")
    prods = client.get("/api/customer/products").json()
    classic = next(p for p in prods if "Classic" in p["name"])

    with patch.object(settings, "ENVIRONMENT", "staging"), \
         patch.object(settings, "DEMO_MODE", True), \
         patch.object(settings, "RAZORPAY_KEY_ID", "rzp_live_blocked123"), \
         patch.object(settings, "RAZORPAY_KEY_SECRET", "live_secret_blocked"):
        assert client.get("/api/auth/demo-accounts").status_code == 404
        cfg = client.get("/api/config/public").json()
        assert cfg["demo_mode"] is False
        assert cfg["payment_mode"] == "disabled"
        r = client.post("/api/payments/create-order", headers=cust, json={
            "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
            "delivery_address": "14 Shahupuri Lane", "area": "Shahupuri",
            "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
            "customer_phone": "9822012345", "payment_method": "ONLINE",
        })
        assert r.status_code == 503 and "rzp_live_" in r.json()["detail"]


def test_p38_full_staging_acceptance_workflow_and_razorpay_test_mode():
    # 1. Customer registers & logs in
    reg = client.post("/api/auth/register", json={
        "name": "Kavita Pawar", "email": "kavita.p38@example.com",
        "password": "StagingPassword88", "phone": "9822098765",
    })
    assert reg.status_code == 200, reg.text
    kavita = _login("kavita.p38@example.com", "StagingPassword88")

    # 2. Browse products
    prods = client.get("/api/customer/products").json()
    classic = next(p for p in prods if "Classic" in p["name"])
    bota = next(p for p in prods if "Bota" in p["name"])
    _set_stock(classic["id"], 20)
    _set_stock(bota["id"], 20)

    # 3 & 4. Cart checkout validation + COD order
    cod_res = client.post("/api/payments/create-order", headers={**kavita, "Idempotency-Key": "p38-cod-001"}, json={
        "items": [{"product_id": bota["id"], "size": "8", "quantity": 1}],
        "delivery_address": "22 Tarabai Park", "landmark": "Race Course", "area": "Tarabai Park",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416003",
        "customer_phone": "9822098765", "payment_method": "COD",
    })
    assert cod_res.status_code == 200, cod_res.text
    cod_ord = cod_res.json()["orders"][0]
    assert cod_ord["payment_status"] == "COD"

    # 5. Razorpay Test Mode order creation, verification, failed payment, duplicate webhook, amount/currency check & timeout recovery
    test_key_id = "rzp_test_stage123"
    test_secret = "rzp_test_secret_abc"
    wh_secret = "whsec_test_xyz"
    rzp_order_id = "order_testmode_p38_1"
    rzp_pay_id = "pay_testmode_p38_1"
    expected_amt = int(round(classic["price"] * 100))

    onl_body = {
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
        "delivery_address": "22 Tarabai Park", "area": "Tarabai Park",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416003",
        "customer_phone": "9822098765", "payment_method": "ONLINE",
    }

    with patch.object(settings, "ENVIRONMENT", "staging"), \
         patch.object(settings, "DEMO_MODE", False), \
         patch.object(settings, "RAZORPAY_KEY_ID", test_key_id), \
         patch.object(settings, "RAZORPAY_KEY_SECRET", test_secret), \
         patch.object(settings, "RAZORPAY_WEBHOOK_SECRET", wh_secret):

        # 5a. Timeout -> reconciliation recovery
        seen_receipts = []
        def _timeout_once(amount_paise, receipt, notes):
            seen_receipts.append(receipt)
            raise HTTPException(status_code=502, detail="Could not reach payment gateway: timeout")

        with patch("backend.app.routers.payment_routes._create_razorpay_order", side_effect=_timeout_once):
            t1 = client.post("/api/payments/create-order", headers={**kavita, "Idempotency-Key": "p38-rzp-001"}, json=onl_body)
        assert t1.status_code == 502

        with patch("backend.app.routers.payment_routes._find_razorpay_order_by_receipt",
                   return_value=("found", {"id": rzp_order_id, "receipt": seen_receipts[0], "amount": expected_amt, "currency": "INR"})):
            ok_onl = client.post("/api/payments/create-order", headers={**kavita, "Idempotency-Key": "p38-rzp-001"}, json=onl_body)
        assert ok_onl.status_code == 200, ok_onl.text
        data_onl = ok_onl.json()
        assert data_onl["checkout_mode"] == "razorpay"
        assert data_onl["key_id"] == test_key_id
        assert data_onl["orders"][0]["payment_status"] == "Pending"
        chk_ref = data_onl["payment"]["checkout_ref"]
        rzp_ord = data_onl["orders"][0]

        # 5b. Amount mismatch during verify rejected (order stays Pending)
        good_sig = _rzp_sig(rzp_order_id, rzp_pay_id, test_secret)
        with patch("backend.app.routers.payment_routes._fetch_razorpay_payment",
                   return_value={"id": rzp_pay_id, "order_id": rzp_order_id, "amount": expected_amt - 100, "currency": "INR", "status": "captured"}):
            bad_amt = client.post("/api/payments/verify", headers=kavita, json={
                "checkout_ref": chk_ref, "razorpay_order_id": rzp_order_id,
                "razorpay_payment_id": rzp_pay_id, "razorpay_signature": good_sig,
            })
        assert bad_amt.status_code == 400

        # 5c. Successful Test Mode signature + API verification marks Paid
        with patch("backend.app.routers.payment_routes._fetch_razorpay_payment",
                   return_value={"id": rzp_pay_id, "order_id": rzp_order_id, "amount": expected_amt, "currency": "INR", "status": "captured"}):
            ver = client.post("/api/payments/verify", headers=kavita, json={
                "checkout_ref": chk_ref, "razorpay_order_id": rzp_order_id,
                "razorpay_payment_id": rzp_pay_id, "razorpay_signature": good_sig,
            })
        assert ver.status_code == 200, ver.text
        assert ver.json()["payment"]["status"] == "Paid"
        assert ver.json()["orders"][0]["payment_status"] == "Paid"

        # 5d. Duplicate webhook ignored idempotently
        wh_body = json.dumps({
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": rzp_pay_id, "order_id": rzp_order_id, "amount": expected_amt, "currency": "INR"}}},
        }).encode("utf-8")
        wh_sig = hmac.new(wh_secret.encode("utf-8"), wh_body, hashlib.sha256).hexdigest()
        wh_hdrs = {"Content-Type": "application/json", "X-Razorpay-Signature": wh_sig, "X-Razorpay-Event-Id": "evt_p38_dup_1"}
        w1 = client.post("/api/payments/webhook", content=wh_body, headers=wh_hdrs)
        w2 = client.post("/api/payments/webhook", content=wh_body, headers=wh_hdrs)
        assert w1.status_code == 200 and w1.json()["status"] == "ok"
        assert w2.status_code == 200 and w2.json()["status"] == "duplicate_ignored"

        # 5e. Failed payment cancels order & restores stock
        with patch("backend.app.routers.payment_routes._create_razorpay_order",
                   return_value={"id": "order_testmode_fail_1", "amount": expected_amt, "currency": "INR"}):
            f_ord = client.post("/api/payments/create-order", headers={**kavita, "Idempotency-Key": "p38-rzp-fail-1"}, json=onl_body)
        assert f_ord.status_code == 200
        f_ref = f_ord.json()["payment"]["checkout_ref"]
        stock_before = client.get(f"/api/customer/products/{classic['id']}").json()["stock"]
        cf = client.post("/api/payments/cancel", headers=kavita, json={"checkout_ref": f_ref, "reason": "Test card declined"})
        assert cf.status_code == 200 and cf.json()["payment"]["status"] == "Failed"
        assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == stock_before + 1

    # 6. Customer order history & receipt
    my_ords = client.get("/api/customer/my-orders", headers=kavita).json()
    assert any(o["order_number"] == rzp_ord["order_number"] for o in my_ords)
    assert client.get(f"/api/customer/orders/{rzp_ord['id']}/receipt", headers=kavita).status_code == 200

    # 7. Owner accepts order -> 8. Production & inventory update
    owner = _login("bhanudas@artisanos.com", "bhanudas123")
    acc = client.post(f"/api/owner/orders/{rzp_ord['id']}/accept", headers=owner)
    assert acc.status_code == 200 and acc.json()["status"] == "In Production"

    inv_items = client.get("/api/owner/inventory", headers=owner).json()
    assert len(inv_items) >= 1
    first_inv = inv_items[0]
    inv_upd = client.put(f"/api/owner/inventory/{first_inv['id']}", headers=owner, json={"quantity": first_inv["quantity"] + 1})
    assert inv_upd.status_code == 200

    prods_q = client.get("/api/owner/production", headers=owner).json()
    linked_prod = next(p for p in prods_q if p["order_id"] == rzp_ord["id"])
    pupd = client.patch(f"/api/owner/production/{linked_prod['id']}", headers=owner, json={"status": "Completed", "completed_quantity": 1})
    assert pupd.status_code == 200
    assert client.get(f"/api/customer/orders/{rzp_ord['id']}", headers=kavita).json()["status"] == "Ready for Dispatch"

    # 9. Delivery assignment (Ravi covers Kolhapur / Tarabai Park)
    avail = client.get(f"/api/owner/delivery-partners/available?order_id={rzp_ord['id']}", headers=owner).json()
    ravi_entry = next(p for p in avail["partners"] if p["is_eligible"])
    asgn = client.post(f"/api/owner/orders/{rzp_ord['id']}/assign-delivery", headers=owner, json={"partner_id": ravi_entry["user_id"]})
    assert asgn.status_code == 200

    # 10. Delivery status sync (Accepted -> Picked Up -> Out for Delivery -> Delivered)
    rider_email = "ravi.delivery@artisanos.com" if "Ravi" in ravi_entry["name"] else "sachin.delivery@artisanos.com"
    rider = _login(rider_email, "delivery123")
    for st in ("Accepted", "Picked Up", "Out for Delivery", "Delivered"):
        upd = client.patch(f"/api/delivery/orders/{rzp_ord['id']}/status", headers=rider, json={"status": st})
        assert upd.status_code == 200, upd.text
    assert client.get(f"/api/customer/orders/{rzp_ord['id']}", headers=kavita).json()["status"] == "Delivered"

    # 11. RBAC restrictions (Customer blocked from Owner & Delivery; Delivery blocked from Owner)
    assert client.get("/api/owner/orders", headers=kavita).status_code == 403
    assert client.get("/api/delivery/assigned-orders", headers=kavita).status_code == 403
    assert client.get("/api/owner/orders", headers=rider).status_code == 403
    assert client.get(f"/api/customer/orders/{cod_ord['id']}", headers=_login("asawari@gmail.com", "customer123")).status_code == 403
