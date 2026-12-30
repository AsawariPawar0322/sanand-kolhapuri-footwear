"""
Phase 2 Security, Payment Integrity, Idempotency, Stock/Refund & Webhook Test Suite.
Runs against isolated temporary SQLite database via conftest.py.
"""
import hashlib
import hmac
import json
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import Order, Payment, Product

client = TestClient(app)


def _login(email: str, password: str) -> dict:
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_c1_no_free_paid_orders_and_owner_validation():
    cust = _login("asawari@gmail.com", "customer123")
    owner = _login("bhanudas@artisanos.com", "bhanudas123")
    classic = next(p for p in client.get("/api/customer/products").json() if "Classic" in p["name"])

    # Unsupported payment method rejected
    r_bad_m = client.post("/api/customer/orders", headers=cust, json={
        "product_id": classic["id"], "size": "8", "quantity": 1,
        "delivery_address": "Kolhapur", "payment_method": "FREE_CRYPTO",
    })
    assert r_bad_m.status_code == 400

    # Arbitrary product name rejected on both customer and central routes
    r_fake_c = client.post("/api/customer/orders", headers=cust, json={
        "product_name": "Imaginary Free Gold Sandal", "size": "8", "quantity": 1,
        "unit_price": 1.0, "delivery_address": "Kolhapur",
    })
    assert r_fake_c.status_code == 404
    r_fake_o = client.post("/api/orders", headers=cust, json={
        "product_name": "Imaginary Free Gold Sandal", "size": "8", "quantity": 1,
        "unit_price": 1.0, "delivery_address": "Kolhapur",
    })
    assert r_fake_o.status_code == 404

    # Client-supplied unit_price=1.0 is ignored; trusted DB price used; never falsely marked Paid
    r_cod = client.post("/api/orders", headers=cust, json={
        "product_id": classic["id"], "size": "8", "quantity": 1,
        "unit_price": 1.0, "delivery_address": "Kolhapur", "payment_method": "COD",
    })
    assert r_cod.status_code == 200, r_cod.text
    assert r_cod.json()["unit_price"] == classic["price"]
    assert r_cod.json()["payment_status"] == "COD"

    # Phase 3.6: ONLINE on legacy endpoint is rejected clearly (must go through /api/payments/create-order)
    r_onl = client.post("/api/customer/orders", headers=cust, json={
        "product_id": classic["id"], "size": "8", "quantity": 1,
        "delivery_address": "Kolhapur", "payment_method": "ONLINE",
    })
    assert r_onl.status_code == 400
    assert "/api/payments/create-order" in r_onl.json()["detail"]

    # Owner walk-in order also enforces DB price, valid size, and COD (not forged Paid)
    r_owner_bad_sz = client.post("/api/owner/orders", headers=owner, json={
        "customer_name": "Walkin Buyer", "product_id": classic["id"],
        "product_name": classic["name"], "size": "99", "quantity": 1,
    })
    assert r_owner_bad_sz.status_code == 400
    r_owner = client.post("/api/owner/orders", headers=owner, json={
        "customer_name": "Walkin Buyer", "product_id": classic["id"],
        "product_name": classic["name"], "size": "8", "quantity": 1,
        "unit_price": 5.0, "payment_method": "COD",
    })
    assert r_owner.status_code == 200
    assert r_owner.json()["unit_price"] == classic["price"]
    assert r_owner.json()["payment_status"] == "COD"


def test_c2_demo_mode_disabled_hides_demo_accounts():
    with patch.object(settings, "DEMO_MODE", False):
        assert client.get("/api/auth/demo-accounts").status_code == 404
        cfg = client.get("/api/config/public").json()
        assert cfg["demo_mode"] is False


def test_c3_c4_idempotency_header_and_no_double_stock_deduction():
    cust = _login("asawari@gmail.com", "customer123")
    classic = next(p for p in client.get("/api/customer/products").json() if "Classic" in p["name"])
    start_stock = classic["stock"]

    headers = {**cust, "Idempotency-Key": "hdr-idem-phase2-001"}
    payload = {
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 2}],
        "delivery_address": "12 Tarabai Park", "city": "Kolhapur",
        "state": "Maharashtra", "pincode": "416003", "payment_method": "COD",
    }
    r1 = client.post("/api/payments/create-order", headers=headers, json=payload)
    r2 = client.post("/api/payments/create-order", headers=headers, json=payload)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.json().get("idempotent_replay") is True
    assert r1.json()["orders"][0]["order_number"] == r2.json()["orders"][0]["order_number"]

    # Stock deducted strictly once
    now_stock = client.get(f"/api/customer/products/{classic['id']}").json()["stock"]
    assert now_stock == start_stock - 2

    # Different intentional purchase with new key creates a separate order
    r3 = client.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": "hdr-idem-phase2-002"}, json=payload)
    assert r3.status_code == 200
    assert r3.json()["orders"][0]["order_number"] != r1.json()["orders"][0]["order_number"]


def test_c5_exact_once_stock_restore_and_separate_refund_status():
    cust = _login("asawari@gmail.com", "customer123")
    owner = _login("bhanudas@artisanos.com", "bhanudas123")
    bota = next(p for p in client.get("/api/customer/products").json() if "Bota" in p["name"])
    start_stock = bota["stock"]

    # 1. COD order rejected by owner -> stock restored ONCE, refund_status=Not_Required (no fake refund!)
    r_cod = client.post("/api/payments/create-order", headers=cust, json={
        "items": [{"product_id": bota["id"], "size": "8", "quantity": 1}],
        "delivery_address": "12 Tarabai Park", "city": "Kolhapur",
        "state": "Maharashtra", "pincode": "416003", "payment_method": "COD",
    })
    cod_order_id = r_cod.json()["orders"][0]["id"]
    rej1 = client.post(f"/api/owner/orders/{cod_order_id}/reject", headers=owner)
    assert rej1.status_code == 200
    assert rej1.json()["payment_status"] == "COD"
    assert rej1.json()["refund_status"] == "Not_Required"
    assert rej1.json()["stock_restored"] is True
    # Repeat reject / cancel must NOT double-restore stock
    rej2 = client.post(f"/api/owner/orders/{cod_order_id}/reject", headers=owner)
    assert rej2.status_code == 200
    st_after_cod = client.get(f"/api/customer/products/{bota['id']}").json()["stock"]
    assert st_after_cod == start_stock

    # 2. Prepaid (sandbox) order cancelled by customer -> payment_status STAYS Paid, refund_status=Refund_Pending
    r_onl = client.post("/api/payments/create-order", headers=cust, json={
        "items": [{"product_id": bota["id"], "size": "8", "quantity": 1}],
        "delivery_address": "12 Tarabai Park", "city": "Kolhapur",
        "state": "Maharashtra", "pincode": "416003", "payment_method": "ONLINE",
    })
    chk_ref = r_onl.json()["payment"]["checkout_ref"]
    rzp_oid = r_onl.json()["razorpay_order_id"]
    v = client.post("/api/payments/verify", headers=cust, json={
        "checkout_ref": chk_ref, "razorpay_order_id": rzp_oid, "razorpay_payment_id": "pay_sandbox_refund_test",
    })
    assert v.status_code == 200
    paid_order_id = v.json()["orders"][0]["id"]

    canc = client.post(f"/api/customer/orders/{paid_order_id}/cancel", headers=cust)
    assert canc.status_code == 200
    assert canc.json()["payment_status"] == "Paid"
    assert canc.json()["refund_status"] == "Refund_Pending"
    assert canc.json()["stock_restored"] is True
    # Double-cancel cannot restore stock twice
    assert client.post(f"/api/customer/orders/{paid_order_id}/cancel", headers=cust).status_code == 400
    assert client.get(f"/api/customer/products/{bota['id']}").json()["stock"] == start_stock


def test_c6_webhook_signature_amount_and_idempotency():
    db = SessionLocal()
    try:
        prod = db.query(Product).filter(Product.is_active == True).first()
        cust = _login("asawari@gmail.com", "customer123")
        r = client.post("/api/payments/create-order", headers=cust, json={
            "items": [{"product_id": prod.id, "size": prod.available_sizes.split(",")[0].strip(), "quantity": 1}],
            "delivery_address": "12 Tarabai Park", "city": "Kolhapur",
            "state": "Maharashtra", "pincode": "416003", "payment_method": "ONLINE",
        })
        assert r.status_code == 200
        pay_ref = r.json()["payment"]["checkout_ref"]
        rzp_oid = r.json()["razorpay_order_id"]
        amt_paise = r.json()["amount_paise"]
    finally:
        db.close()

    webhook_secret = "test-webhook-secret-phase2"
    body_captured = json.dumps({
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {"id": "pay_wh_001", "order_id": rzp_oid, "amount": amt_paise, "currency": "INR"}
            }
        }
    }).encode("utf-8")

    with patch.object(settings, "RAZORPAY_WEBHOOK_SECRET", webhook_secret):
        # 1. Invalid webhook signature rejected
        bad = client.post("/api/payments/webhook", content=body_captured, headers={
            "Content-Type": "application/json", "X-Razorpay-Signature": "deadbeef", "X-Razorpay-Event-Id": "evt_001",
        })
        assert bad.status_code == 400

        # 2. Mismatched captured amount rejected
        body_wrong_amt = json.dumps({
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {"id": "pay_wh_bad", "order_id": rzp_oid, "amount": 100, "currency": "INR"}
                }
            }
        }).encode("utf-8")
        sig_wrong = hmac.new(webhook_secret.encode("utf-8"), body_wrong_amt, hashlib.sha256).hexdigest()
        r_wrong = client.post("/api/payments/webhook", content=body_wrong_amt, headers={
            "Content-Type": "application/json", "X-Razorpay-Signature": sig_wrong, "X-Razorpay-Event-Id": "evt_bad_amt",
        })
        assert r_wrong.status_code == 400

        # 3. Valid webhook marks Paid and duplicate delivery is idempotent
        sig_ok = hmac.new(webhook_secret.encode("utf-8"), body_captured, hashlib.sha256).hexdigest()
        ok1 = client.post("/api/payments/webhook", content=body_captured, headers={
            "Content-Type": "application/json", "X-Razorpay-Signature": sig_ok, "X-Razorpay-Event-Id": "evt_ok_001",
        })
        assert ok1.status_code == 200 and ok1.json()["status"] == "ok"

        ok2 = client.post("/api/payments/webhook", content=body_captured, headers={
            "Content-Type": "application/json", "X-Razorpay-Signature": sig_ok, "X-Razorpay-Event-Id": "evt_ok_001",
        })
        assert ok2.status_code == 200 and ok2.json()["status"] == "duplicate_ignored"

        # Verify DB payment status is Paid & refund_status is None
        db = SessionLocal()
        try:
            p = db.query(Payment).filter(Payment.checkout_ref == pay_ref).first()
            assert p.status == "Paid"
            assert p.refund_status == "None"
        finally:
            db.close()

        # 4. Refund webhook marks refund_status=Refunded only with verified full cumulative provider evidence
        body_refund = json.dumps({
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rfnd_001", "payment_id": "pay_wh_001", "amount": amt_paise, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": "pay_wh_001", "order_id": rzp_oid, "amount": amt_paise, "amount_refunded": amt_paise, "currency": "INR", "refund_status": "full", "status": "refunded"}},
            }
        }).encode("utf-8")
        sig_ref = hmac.new(webhook_secret.encode("utf-8"), body_refund, hashlib.sha256).hexdigest()
        rf = client.post("/api/payments/webhook", content=body_refund, headers={
            "Content-Type": "application/json", "X-Razorpay-Signature": sig_ref, "X-Razorpay-Event-Id": "evt_ref_001",
        })
        assert rf.status_code == 200 and rf.json()["status"] == "ok"
        db = SessionLocal()
        try:
            p = db.query(Payment).filter(Payment.checkout_ref == pay_ref).first()
            assert p.refund_status == "Refunded"
            oids = json.loads(p.order_ids)
            o = db.query(Order).filter(Order.id == oids[0]).first()
            assert o.refund_status == "Refunded"
        finally:
            db.close()
