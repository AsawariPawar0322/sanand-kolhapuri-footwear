import hashlib
import hmac
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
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
            name=f"P514 Pair {uuid.uuid4().hex[:6]}",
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


def _create_online_payment(cust_hdr: dict, prod_id: int, *, status: str = "Paid", cancelled: bool = False):
    r = client.post(
        "/api/payments/create-order",
        headers={**cust_hdr, "Idempotency-Key": f"p514-{uuid.uuid4().hex}"},
        json={
            "items": [{"product_id": prod_id, "size": "8", "quantity": 1}],
            "delivery_address": "14 Rajwada Road",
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
    rzp_oid = f"order_p514_{uuid.uuid4().hex[:8]}"
    rzp_pid = f"pay_p514_{uuid.uuid4().hex[:8]}"

    db = SessionLocal()
    try:
        p = db.query(Payment).filter(Payment.checkout_ref == ref).first()
        p.method = "ONLINE"
        p.provider = "razorpay"
        p.provider_order_id = rzp_oid
        p.provider_payment_id = rzp_pid if status == "Paid" else None
        p.status = status
        p.refund_status = "None"
        p.verified_via = "webhook" if status == "Paid" else None
        o = db.query(Order).filter(Order.id == oid).first()
        o.payment_status = "Paid" if status == "Paid" else "Pending"
        if cancelled:
            o.status = "Cancelled"
            o.stock_restored = True
            o.refund_status = "Not_Required"
            p.status = "Failed"
            p.provider_payment_id = rzp_pid
        db.commit()
        pid_db = p.id
    finally:
        db.close()
    return pid_db, oid, ref, rzp_oid, rzp_pid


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


def test_duplicate_distinct_capture_on_paid_payment_and_idempotency():
    cust = cached_auth_headers(client, "asawari@gmail.com", "customer123")
    prod_id = _create_product(stock=10, price=1500.0)
    pid_db, _, ref, rzp_oid, pay_1 = _create_online_payment(cust, prod_id, status="Paid")
    pay_2 = f"pay_dup_{uuid.uuid4().hex[:8]}"
    wh_secret = "p514-dup-cap-secret"

    with patch.object(settings, "RAZORPAY_WEBHOOK_SECRET", wh_secret):
        # 1. Distinct second payment.captured arriving on already-Paid payment
        res1 = _post_wh(wh_secret, {
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": pay_2, "order_id": rzp_oid, "currency": "INR", "amount": 150000}}},
        }, "evt-p514-dup1")
        assert res1.status_code == 200 and res1.json()["status"] == "reconciliation_required"

        # 2. Duplicate delivery of the same capture event_id is idempotent
        res_same_evt = _post_wh(wh_secret, {
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": pay_2, "order_id": rzp_oid, "currency": "INR", "amount": 150000}}},
        }, "evt-p514-dup1")
        assert res_same_evt.status_code == 200 and res_same_evt.json()["status"] == "duplicate_ignored"

        # Duplicate delivery with a new event_id also preserves original pay_1 and single conflict record
        res_new_evt = _post_wh(wh_secret, {
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": pay_2, "order_id": rzp_oid, "currency": "INR", "amount": 150000}}},
        }, "evt-p514-dup2")
        assert res_new_evt.status_code == 200 and res_new_evt.json()["status"] == "reconciliation_required"

    db = SessionLocal()
    try:
        p = db.query(Payment).filter(Payment.checkout_ref == ref).first()
        assert p.provider_payment_id == pay_1
        assert p.refund_status == "Refund_Pending"
        conflicts = db.query(PaymentWebhookEvent).filter(
            PaymentWebhookEvent.event_id == f"late_cap:{pid_db}:{pay_2}"
        ).all()
        assert len(conflicts) == 1
        assert conflicts[0].event_type == "payment.duplicate_capture_conflict"
    finally:
        db.close()


def test_event_specific_refund_dedup_keys_in_both_orders_and_partial_seq():
    cust = cached_auth_headers(client, "asawari@gmail.com", "customer123")
    prod_id = _create_product(stock=20, price=1500.0)
    wh_secret = "p514-rf-order-secret"

    # Order A: refund.processed (missing amount_refunded) -> payment.refunded (full cumulative)
    _, oid_a, ref_a, rzp_oid_a, rzp_pid_a = _create_online_payment(cust, prod_id, status="Paid")
    # Order B: payment.refunded (full cumulative) -> refund.processed (partial/unverified same rf_id)
    _, oid_b, ref_b, rzp_oid_b, rzp_pid_b = _create_online_payment(cust, prod_id, status="Paid")
    # Order C: sequential partial refunds (500 -> 1000)
    _, oid_c, ref_c, rzp_oid_c, rzp_pid_c = _create_online_payment(cust, prod_id, status="Paid")

    with patch.object(settings, "RAZORPAY_WEBHOOK_SECRET", wh_secret):
        # 3. refund.processed followed by payment.refunded for SAME rf_id
        a1 = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_shared_a", "payment_id": rzp_pid_a, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid_a, "order_id": rzp_oid_a, "currency": "INR"}},
            },
        }, "evt-p514-a1")
        assert a1.status_code == 200 and a1.json()["status"] == "refund_pending_unverified"

        a2 = _post_wh(wh_secret, {
            "event": "payment.refunded",
            "payload": {
                "refund": {"entity": {"id": "rf_shared_a", "payment_id": rzp_pid_a, "amount": 150000, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid_a, "order_id": rzp_oid_a, "amount_refunded": 150000, "currency": "INR", "status": "refunded", "refund_status": "full"}},
            },
        }, "evt-p514-a2")
        assert a2.status_code == 200 and a2.json()["status"] == "ok"

        # 4. payment.refunded followed by refund.processed for SAME rf_id (must NOT downgrade!)
        b1 = _post_wh(wh_secret, {
            "event": "payment.refunded",
            "payload": {
                "refund": {"entity": {"id": "rf_shared_b", "payment_id": rzp_pid_b, "amount": 150000, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid_b, "order_id": rzp_oid_b, "amount_refunded": 150000, "currency": "INR", "status": "refunded", "refund_status": "full"}},
            },
        }, "evt-p514-b1")
        assert b1.status_code == 200 and b1.json()["status"] == "ok"

        b2 = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_shared_b", "payment_id": rzp_pid_b, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid_b, "order_id": rzp_oid_b, "currency": "INR"}},
            },
        }, "evt-p514-b2")
        assert b2.status_code == 200 and b2.json()["status"] == "refund_pending_unverified"

        # 6. Existing sequential partial refunds still reconcile cleanly
        c1 = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_c1", "payment_id": rzp_pid_c, "amount": 50000, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid_c, "order_id": rzp_oid_c, "amount_refunded": 50000, "currency": "INR", "refund_status": "partial"}},
            },
        }, "evt-p514-c1")
        assert c1.status_code == 200 and c1.json()["status"] == "partial_refund_pending"

        c2 = _post_wh(wh_secret, {
            "event": "refund.processed",
            "payload": {
                "refund": {"entity": {"id": "rf_c2", "payment_id": rzp_pid_c, "amount": 100000, "currency": "INR", "status": "processed"}},
                "payment": {"entity": {"id": rzp_pid_c, "order_id": rzp_oid_c, "amount_refunded": 150000, "currency": "INR", "refund_status": "full"}},
            },
        }, "evt-p514-c2")
        assert c2.status_code == 200 and c2.json()["status"] == "ok"

    db = SessionLocal()
    try:
        assert db.query(Payment).filter(Payment.checkout_ref == ref_a).first().refund_status == "Refunded"
        assert db.query(Order).filter(Order.id == oid_a).first().refund_status == "Refunded"
        assert db.query(Payment).filter(Payment.checkout_ref == ref_b).first().refund_status == "Refunded"
        assert db.query(Order).filter(Order.id == oid_b).first().refund_status == "Refunded"
        assert db.query(Payment).filter(Payment.checkout_ref == ref_c).first().refund_status == "Refunded"
        assert db.query(Order).filter(Order.id == oid_c).first().refund_status == "Refunded"
    finally:
        db.close()


def test_concurrent_duplicate_late_capture_conflict_and_no_resurrection():
    cust = cached_auth_headers(client, "asawari@gmail.com", "customer123")
    prod_id = _create_product(stock=10, price=1500.0)
    pid_db, oid, ref, rzp_oid, pay_1 = _create_online_payment(cust, prod_id, status="Failed", cancelled=True)
    pay_2 = f"pay_conc_{uuid.uuid4().hex[:8]}"

    # 5. Concurrent direct savepoint insertion of identical conflict key (SQLite-simulated; no HTTP 500)
    def _insert_conflict(_idx):
        db = SessionLocal()
        try:
            p = db.query(Payment).filter(Payment.id == pid_db).first()
            payment_routes._record_capture_conflict(
                db, p, pay_2, event_type="payment.late_capture_conflict"
            )
            # Outer transaction MUST remain valid after a nested IntegrityError rollback
            assert db.query(Payment).filter(Payment.id == pid_db).first() is not None
            db.commit()
            return "ok"
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_insert_conflict, (1, 2)))
    assert results == ["ok", "ok"]

    # 7. Late capture webhook after cancellation never resurrects cancelled order or overwrites pay_1
    wh_secret = "p514-late-nores"
    with patch.object(settings, "RAZORPAY_WEBHOOK_SECRET", wh_secret):
        res = _post_wh(wh_secret, {
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": pay_2, "order_id": rzp_oid, "currency": "INR", "amount": 150000}}},
        }, "evt-p514-late-nores")
        assert res.status_code == 200 and res.json()["status"] == "reconciliation_required"

    db = SessionLocal()
    try:
        p = db.query(Payment).filter(Payment.checkout_ref == ref).first()
        o = db.query(Order).filter(Order.id == oid).first()
        assert o.status == "Cancelled"
        assert o.payment_status != "Paid"
        assert o.refund_status == "Refund_Pending"
        assert p.provider_payment_id == pay_1
        assert db.query(PaymentWebhookEvent).filter(
            PaymentWebhookEvent.event_id == f"late_cap:{pid_db}:{pay_2}"
        ).count() == 1
    finally:
        db.close()
