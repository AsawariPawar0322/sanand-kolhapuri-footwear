import hashlib
import hmac
import json
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import Order, Payment, PaymentWebhookEvent, Product
from backend.app.routers import payment_routes
from backend.tests.auth_helpers import cached_auth_headers


client = TestClient(app)


def _create_product(stock: int = 20, price: float = 1500.0) -> int:
    db = SessionLocal()
    try:
        p = Product(
            name=f"P512 Pair {uuid.uuid4().hex[:6]}",
            design="Classic",
            category="Men Traditional",
            material="Buff Leather",
            available_sizes="7,8,9",
            price=price,
            stock=stock,
            is_active=True,
        )
        db.add(p)
        db.commit()
        db.refresh(p)
        return p.id
    finally:
        db.close()


def _place_online_prepared(cust_hdr: dict, prod_id: int, qty: int = 1):
    r = client.post(
        "/api/payments/create-order",
        headers={**cust_hdr, "Idempotency-Key": f"p512-{uuid.uuid4().hex}"},
        json={
            "items": [{"product_id": prod_id, "size": "8", "quantity": qty}],
            "delivery_address": "12 Rajwada Road",
            "area": "Rajwada",
            "city": "Kolhapur",
            "state": "Maharashtra",
            "pincode": "416001",
            "customer_phone": "9822012345",
            "payment_method": "COD",
        },
    )
    assert r.status_code == 200, r.text
    oid = r.json()["orders"][0]["id"]
    ref = r.json()["payment"]["checkout_ref"]
    rzp_oid = f"order_p512_{uuid.uuid4().hex[:8]}"
    rzp_pid = f"pay_p512_{uuid.uuid4().hex[:8]}"
    db = SessionLocal()
    try:
        p = db.query(Payment).filter(Payment.checkout_ref == ref).first()
        p.method = "ONLINE"
        p.provider = "razorpay"
        p.provider_order_id = rzp_oid
        p.provider_payment_id = rzp_pid
        p.status = "Paid"
        p.refund_status = "Refund_Pending"
        db.query(Order).filter(Order.id == oid).first().payment_status = "Paid"
        db.commit()
    finally:
        db.close()
    return oid, ref, rzp_oid, rzp_pid


def _post_wh(secret: str, payload: dict, event_id: str):
    body = json.dumps(payload).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return client.post(
        "/api/payments/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": sig,
            "X-Razorpay-Event-Id": event_id,
        },
    )


def test_refund_integrity_no_missing_amount_shortcut_and_cumulative_multi_refund():
    cust = cached_auth_headers(client, "asawari@gmail.com", "customer123")
    prod_id = _create_product(stock=10, price=1500.0)
    oid, ref, rzp_oid, rzp_pid = _place_online_prepared(cust, prod_id)
    wh_secret = "p512-wh-secret"

    with patch.object(settings, "RAZORPAY_WEBHOOK_SECRET", wh_secret):
        # 1. Single-order refund.processed with OMITTED amounts must NOT become Refunded!
        r_no_amt = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_noamt", "payment_id": rzp_pid, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid, "order_id": rzp_oid, "currency": "INR"}},
            },
        }, "evt-p512-noamt")
        assert r_no_amt.status_code == 200 and r_no_amt.json()["status"] == "refund_pending_unverified"
        db = SessionLocal()
        try:
            assert db.query(Payment).filter(Payment.checkout_ref == ref).first().refund_status == "Refund_Pending"
            assert db.query(Order).filter(Order.id == oid).first().refund_status != "Refunded"
        finally:
            db.close()

        # 2. Missing status on refund.processed ignored (not treated as processed)
        r_nostat = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_pend", "payment_id": rzp_pid, "amount": 50000, "currency": "INR", "status": "pending"}},
                "payment": {"entity": {"id": rzp_pid, "order_id": rzp_oid, "amount_refunded": 50000, "currency": "INR", "refund_status": "partial"}},
            },
        }, "evt-p512-pend")
        assert r_nostat.status_code == 200 and r_nostat.json()["status"] == "ignored_refund_not_processed"

        # 3. Mismatched payment_id or payment.entity.currency rejected with 400
        r_bad_pid = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_badpid", "payment_id": "pay_other_999", "amount": 50000, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": "pay_other_999", "order_id": rzp_oid, "amount_refunded": 50000, "currency": "INR"}},
            },
        }, "evt-p512-badpid")
        assert r_bad_pid.status_code == 400

        r_bad_cur = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_badcur", "payment_id": rzp_pid, "amount": 50000, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid, "order_id": rzp_oid, "amount_refunded": 50000, "currency": "USD"}},
            },
        }, "evt-p512-badcur")
        assert r_bad_cur.status_code == 400

        # 4. Sequential partial refunds: Rs 500 then Rs 1000 -> cumulative amount_refunded = 150000 -> Refunded!
        rf1 = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_seq_1", "payment_id": rzp_pid, "amount": 50000, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid, "order_id": rzp_oid, "amount_refunded": 50000, "currency": "INR", "refund_status": "partial"}},
            },
        }, "evt-p512-seq1")
        assert rf1.status_code == 200 and rf1.json()["status"] == "partial_refund_pending"

        # Duplicate rf_seq_1 with a NEW event_id is deduplicated by refund.entity.id
        rf1_dup = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_seq_1", "payment_id": rzp_pid, "amount": 50000, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid, "order_id": rzp_oid, "amount_refunded": 50000, "currency": "INR", "refund_status": "partial"}},
            },
        }, "evt-p512-seq1-retry")
        assert rf1_dup.status_code == 200 and rf1_dup.json()["status"] == "duplicate_ignored"

        rf2 = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_seq_2", "payment_id": rzp_pid, "amount": 100000, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid, "order_id": rzp_oid, "amount_refunded": 150000, "currency": "INR", "refund_status": "full"}},
            },
        }, "evt-p512-seq2")
        assert rf2.status_code == 200 and rf2.json()["status"] == "ok"

        db = SessionLocal()
        try:
            assert db.query(Payment).filter(Payment.checkout_ref == ref).first().refund_status == "Refunded"
            assert db.query(Order).filter(Order.id == oid).first().refund_status == "Refunded"
        finally:
            db.close()


def test_verify_payment_race_with_cancel_and_second_capture_conflict_preserved():
    cust = cached_auth_headers(client, "asawari@gmail.com", "customer123")
    prod_id = _create_product(stock=10, price=1200.0)

    # 1. verify_payment() racing with cancel_pending_order() after external Razorpay fetch returns captured
    r = client.post(
        "/api/payments/create-order",
        headers={**cust, "Idempotency-Key": f"p512-race-{uuid.uuid4().hex}"},
        json={
            "items": [{"product_id": prod_id, "size": "8", "quantity": 1}],
            "delivery_address": "12 Rajwada Road",
            "area": "Rajwada",
            "city": "Kolhapur",
            "state": "Maharashtra",
            "pincode": "416001",
            "customer_phone": "9822012345",
            "payment_method": "COD",
        },
    )
    assert r.status_code == 200
    oid = r.json()["orders"][0]["id"]
    ref = r.json()["payment"]["checkout_ref"]
    rzp_oid = f"order_rc_{uuid.uuid4().hex[:8]}"
    rzp_pid = f"pay_rc_{uuid.uuid4().hex[:8]}"
    key_secret = "p512-key-secret"
    sig = hmac.new(key_secret.encode("utf-8"), f"{rzp_oid}|{rzp_pid}".encode("utf-8"), hashlib.sha256).hexdigest()

    db = SessionLocal()
    try:
        p = db.query(Payment).filter(Payment.checkout_ref == ref).first()
        p.method = "ONLINE"
        p.provider = "razorpay"
        p.provider_order_id = rzp_oid
        p.status = "Created"
        p.verified_via = None
        db.query(Order).filter(Order.id == oid).first().payment_status = "Pending"
        db.commit()
    finally:
        db.close()

    def _fetch_and_race_cancel(_pid):
        # Simulate customer cancelling order while HTTPS call to Razorpay is in flight
        res_cancel = client.post(f"/api/customer/orders/{oid}/cancel", headers=cust)
        assert res_cancel.status_code == 200
        return {"id": rzp_pid, "order_id": rzp_oid, "currency": "INR", "amount": 120000, "status": "captured"}

    with patch.object(settings, "RAZORPAY_KEY_SECRET", key_secret), \
         patch.object(payment_routes, "_fetch_razorpay_payment", side_effect=_fetch_and_race_cancel):
        res_v = client.post("/api/payments/verify", headers=cust, json={
            "checkout_ref": ref,
            "razorpay_order_id": rzp_oid,
            "razorpay_payment_id": rzp_pid,
            "razorpay_signature": sig,
        })
    assert res_v.status_code == 200, res_v.text
    assert res_v.json()["verified"] is False
    assert res_v.json()["reconciliation_required"] is True

    db = SessionLocal()
    try:
        p_after = db.query(Payment).filter(Payment.checkout_ref == ref).first()
        o_after = db.query(Order).filter(Order.id == oid).first()
        assert o_after.status == "Cancelled"
        assert o_after.payment_status != "Paid"
        assert o_after.refund_status == "Refund_Pending"
        assert p_after.refund_status == "Refund_Pending"
        assert p_after.provider_payment_id == rzp_pid
        assert p_after.verified_via == "verify_late_capture"
        pid_db = p_after.id
    finally:
        db.close()

    # 2. Second distinct capture ID arriving on the same order_id is preserved durably without overwriting pay_1
    wh_secret = "p512-wh-conflict"
    rzp_pid_2 = f"pay_rc2_{uuid.uuid4().hex[:8]}"
    with patch.object(settings, "RAZORPAY_WEBHOOK_SECRET", wh_secret):
        res_c2 = _post_wh(wh_secret, {
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": rzp_pid_2, "order_id": rzp_oid, "currency": "INR", "amount": 120000}}},
        }, "evt-p512-cap2")
        assert res_c2.status_code == 200 and res_c2.json()["status"] == "reconciliation_required"

    db = SessionLocal()
    try:
        p_after2 = db.query(Payment).filter(Payment.id == pid_db).first()
        assert p_after2.provider_payment_id == rzp_pid
        conflict_ev = db.query(PaymentWebhookEvent).filter(
            PaymentWebhookEvent.event_id == f"late_cap:{pid_db}:{rzp_pid_2}"
        ).first()
        assert conflict_ev is not None and conflict_ev.event_type == "payment.late_capture_conflict"
    finally:
        db.close()


def test_all_cancelled_shared_cod_payment_exits_cod_pending():
    cust = cached_auth_headers(client, "asawari@gmail.com", "customer123")
    prod_id = _create_product(stock=10, price=1000.0)
    r = client.post(
        "/api/payments/create-order",
        headers={**cust, "Idempotency-Key": f"p512-allc-{uuid.uuid4().hex}"},
        json={
            "items": [
                {"product_id": prod_id, "size": "8", "quantity": 1},
                {"product_id": prod_id, "size": "9", "quantity": 1},
            ],
            "delivery_address": "12 Rajwada Road",
            "area": "Rajwada",
            "city": "Kolhapur",
            "state": "Maharashtra",
            "pincode": "416001",
            "customer_phone": "9822012345",
            "payment_method": "COD",
        },
    )
    assert r.status_code == 200
    o1, o2 = r.json()["orders"][0]["id"], r.json()["orders"][1]["id"]
    ref = r.json()["payment"]["checkout_ref"]

    assert client.post(f"/api/customer/orders/{o1}/cancel", headers=cust).status_code == 200
    assert client.post(f"/api/customer/orders/{o2}/cancel", headers=cust).status_code == 200

    db = SessionLocal()
    try:
        pay = db.query(Payment).filter(Payment.checkout_ref == ref).first()
        assert pay.status == "Failed"
        assert pay.refund_status == "Not_Required"
        assert pay.paid_at is None
    finally:
        db.close()
