import hashlib
import hmac
import json
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.auth import get_password_hash
from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.delivery_service import assign_order_delivery_service, ensure_partner_profile
from backend.app.main import app
from backend.app.models import DeliveryPartnerProfile, Order, Payment, Product, User
from backend.app.routers import payment_routes
from backend.tests.auth_helpers import cached_auth_headers


client = TestClient(app)


def _headers(email: str, password: str) -> dict:
    return cached_auth_headers(client, email, password)


def _create_product(stock: int = 20, price: float = 1299.0) -> int:
    db = SessionLocal()
    try:
        p = Product(
            name=f"P510 Pair {uuid.uuid4().hex[:6]}",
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


def _product_stock(product_id: int) -> int:
    db = SessionLocal()
    try:
        return db.query(Product).filter(Product.id == product_id).first().stock
    finally:
        db.close()


def _ensure_partner(email: str, name: str, *, with_profile: bool = True) -> tuple[int, dict]:
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.email == email).first()
        if not u:
            u = User(
                name=name,
                email=email,
                phone="9800000510",
                hashed_password=get_password_hash("PartnerPass!123"),
                role="DELIVERY_MAN",
            )
            db.add(u)
            db.commit()
            db.refresh(u)
            if with_profile:
                db.add(
                    DeliveryPartnerProfile(
                        user_id=u.id,
                        is_active=True,
                        availability_status="Available",
                        service_areas="Kolhapur, Rajwada",
                        max_active_deliveries=20,
                    )
                )
                db.commit()
        pid = u.id
    finally:
        db.close()
    return pid, _headers(email, "PartnerPass!123")


def _place_cod_cart(cust_hdr: dict, items: list) -> dict:
    r = client.post(
        "/api/payments/create-order",
        headers={**cust_hdr, "Idempotency-Key": f"p510-{uuid.uuid4().hex}"},
        json={
            "items": items,
            "delivery_address": "10 Rajwada Road",
            "area": "Rajwada",
            "city": "Kolhapur",
            "state": "Maharashtra",
            "pincode": "416001",
            "customer_phone": "9822012345",
            "payment_method": "COD",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def _post_signed_webhook(secret: str, payload: dict, event_id: str):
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


def test_ensure_partner_profile_does_not_commit_or_release_outer_tx():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    p_no_prof_id, _ = _ensure_partner(f"p510.noprof.{uuid.uuid4().hex[:5]}@example.com", "No Profile Rider", with_profile=False)
    prod_id = _create_product(stock=10)

    # 1. Calling ensure_partner_profile + rollback must NOT commit profile OR unrelated staged changes
    db = SessionLocal()
    try:
        partner = db.query(User).filter(User.id == p_no_prof_id).first()
        sentinel_product = db.query(Product).filter(Product.id == prod_id).first()
        sentinel_product.stock = 99
        prof = ensure_partner_profile(db, partner)
        assert prof.user_id == p_no_prof_id
        # Explicit rollback proves neither the profile nor unrelated change was committed
        db.rollback()
    finally:
        db.close()

    db = SessionLocal()
    try:
        assert db.query(DeliveryPartnerProfile).filter(DeliveryPartnerProfile.user_id == p_no_prof_id).first() is None
        assert db.query(Product).filter(Product.id == prod_id).first().stock == 10
    finally:
        db.close()

    # 2. Failed assign_order_delivery_service (outside service area) rolls back created profile too
    chk = _place_cod_cart(cust, [{"product_id": prod_id, "size": "8", "quantity": 1}])
    oid = chk["orders"][0]["id"]
    assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    db = SessionLocal()
    try:
        o = db.query(Order).filter(Order.id == oid).first()
        o.delivery_address = "123 Distant Village, Nashik"
        db.commit()
    finally:
        db.close()

    db = SessionLocal()
    try:
        try:
            assign_order_delivery_service(db, order_id=oid, partner_id=p_no_prof_id)
            assert False, "Expected HTTP 400 for partner outside Nashik service area"
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
    finally:
        db.close()

    db = SessionLocal()
    try:
        assert db.query(DeliveryPartnerProfile).filter(DeliveryPartnerProfile.user_id == p_no_prof_id).first() is None
        assert db.query(Order).filter(Order.id == oid).first().status == "Ready for Dispatch"
    finally:
        db.close()


def test_cod_shared_payment_reconciliation_both_order_sequences_and_multiple_siblings():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    p1_id, p1_hdr = _ensure_partner(f"p510.cod.{uuid.uuid4().hex[:5]}@example.com", "COD P510 Rider")
    prod_id = _create_product(stock=20)

    # Sequence 1: Collect Order A -> Cancel Order B => Payment flips to Paid exactly once!
    chk1 = _place_cod_cart(cust, [
        {"product_id": prod_id, "size": "8", "quantity": 1},
        {"product_id": prod_id, "size": "9", "quantity": 1},
    ])
    oa, ob = chk1["orders"][0]["id"], chk1["orders"][1]["id"]
    ref1 = chk1["payment"]["checkout_ref"]
    assert _product_stock(prod_id) == 18

    assert client.patch(f"/api/owner/orders/{oa}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    assert client.post(f"/api/owner/orders/{oa}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200
    assert client.post(f"/api/delivery/orders/{oa}/confirm-cod", headers=p1_hdr).status_code == 200

    # Before B is cancelled, shared payment is still COD_Pending
    db = SessionLocal()
    try:
        assert db.query(Payment).filter(Payment.checkout_ref == ref1).first().status == "COD_Pending"
    finally:
        db.close()

    # Cancel B -> shared Payment reconciles to Paid, B remains COD/Cancelled, stock restored once
    assert client.post(f"/api/customer/orders/{ob}/cancel", headers=cust).status_code == 200
    assert _product_stock(prod_id) == 19
    db = SessionLocal()
    try:
        pay1 = db.query(Payment).filter(Payment.checkout_ref == ref1).first()
        row_a = db.query(Order).filter(Order.id == oa).first()
        row_b = db.query(Order).filter(Order.id == ob).first()
        assert pay1.status == "Paid" and pay1.verified_via == "cod_collected" and pay1.paid_at is not None
        first_paid_at = pay1.paid_at
        assert row_a.payment_status == "Paid"
        assert row_b.status == "Cancelled" and row_b.payment_status == "COD" and row_b.stock_restored is True
    finally:
        db.close()

    # Repeated cancel and repeated confirm-cod are idempotent (paid_at & stock untouched)
    assert client.post(f"/api/owner/orders/{ob}/reject", headers=owner).status_code == 200
    assert client.post(f"/api/delivery/orders/{oa}/confirm-cod", headers=p1_hdr).status_code == 200
    assert _product_stock(prod_id) == 19
    db = SessionLocal()
    try:
        assert db.query(Payment).filter(Payment.checkout_ref == ref1).first().paid_at == first_paid_at
    finally:
        db.close()

    # Sequence 2: 3 siblings — Cancel B first, collect A (stays COD_Pending while C active), collect C -> Paid
    chk2 = _place_cod_cart(cust, [
        {"product_id": prod_id, "size": "7", "quantity": 1},
        {"product_id": prod_id, "size": "8", "quantity": 1},
        {"product_id": prod_id, "size": "9", "quantity": 1},
    ])
    o1, o2, o3 = [o["id"] for o in chk2["orders"]]
    ref2 = chk2["payment"]["checkout_ref"]
    for oid in (o1, o3):
        assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
        assert client.post(f"/api/owner/orders/{oid}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200

    assert client.post(f"/api/customer/orders/{o2}/cancel", headers=cust).status_code == 200
    assert client.post(f"/api/delivery/orders/{o1}/confirm-cod", headers=p1_hdr).status_code == 200
    db = SessionLocal()
    try:
        assert db.query(Payment).filter(Payment.checkout_ref == ref2).first().status == "COD_Pending"
    finally:
        db.close()

    assert client.post(f"/api/delivery/orders/{o3}/confirm-cod", headers=p1_hdr).status_code == 200
    db = SessionLocal()
    try:
        pay2 = db.query(Payment).filter(Payment.checkout_ref == ref2).first()
        assert pay2.status == "Paid" and pay2.paid_at is not None
        assert db.query(Order).filter(Order.id == o2).first().payment_status == "COD"
    finally:
        db.close()


def test_late_payment_captured_after_cancel_and_refund_webhook_safety():
    cust = _headers("asawari@gmail.com", "customer123")
    prod_id = _create_product(stock=10, price=1500.0)
    wh_secret = "p510-test-webhook-secret"

    # Prepare an ONLINE Razorpay payment that customer cancels locally before payment.captured arrives
    chk = _place_cod_cart(cust, [{"product_id": prod_id, "size": "8", "quantity": 1}])
    oid = chk["orders"][0]["id"]
    ref = chk["payment"]["checkout_ref"]
    rzp_oid = f"order_late_{uuid.uuid4().hex[:8]}"
    rzp_pid = f"pay_late_{uuid.uuid4().hex[:8]}"

    db = SessionLocal()
    try:
        p = db.query(Payment).filter(Payment.checkout_ref == ref).first()
        p.method = "ONLINE"
        p.provider = "razorpay"
        p.provider_order_id = rzp_oid
        p.status = "Created"
        p.verified_via = None
        o = db.query(Order).filter(Order.id == oid).first()
        o.payment_status = "Pending"
        db.commit()
    finally:
        db.close()

    # Customer cancels -> Order Cancelled, stock_restored=True, Payment Failed
    assert client.post(f"/api/customer/orders/{oid}/cancel", headers=cust).status_code == 200
    assert _product_stock(prod_id) == 10

    with patch.object(settings, "RAZORPAY_WEBHOOK_SECRET", wh_secret):
        # Missing amount must be rejected with 400 (no silent bypass)
        bad_no_amt = _post_signed_webhook(wh_secret, {
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": rzp_pid, "order_id": rzp_oid, "currency": "INR"}}},
        }, f"evt-noamt-{uuid.uuid4().hex[:6]}")
        assert bad_no_amt.status_code == 400

        # Valid late capture after cancel -> preserved as reconciliation_required + Refund_Pending (never resurrected!)
        late = _post_signed_webhook(wh_secret, {
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": rzp_pid, "order_id": rzp_oid, "currency": "INR", "amount": 150000}}},
        }, "evt-late-1")
        assert late.status_code == 200 and late.json()["status"] == "reconciliation_required"

        db = SessionLocal()
        try:
            p_after = db.query(Payment).filter(Payment.checkout_ref == ref).first()
            o_after = db.query(Order).filter(Order.id == oid).first()
            assert o_after.status == "Cancelled"
            assert o_after.payment_status != "Paid"
            assert o_after.stock_restored is True
            assert o_after.refund_status == "Refund_Pending"
            assert p_after.refund_status == "Refund_Pending"
            assert p_after.provider_payment_id == rzp_pid
            assert p_after.verified_via == "webhook_late_capture"
            captured_ts = p_after.paid_at
            assert captured_ts is not None
        finally:
            db.close()

        # Duplicate event_id ignored
        dup = _post_signed_webhook(wh_secret, {
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": rzp_pid, "order_id": rzp_oid, "currency": "INR", "amount": 150000}}},
        }, "evt-late-1")
        assert dup.status_code == 200 and dup.json()["status"] == "duplicate_ignored"

        # Partial refund keeps Refund_Pending (does NOT mark Refunded)
        part = _post_signed_webhook(wh_secret, {
            "event": "refund.processed",
            "payload": {"refund": {"entity": {"id": "rf_part", "payment_id": rzp_pid, "amount": 50000, "currency": "INR", "status": "processed"}}},
        }, "evt-rf-part")
        assert part.status_code == 200 and part.json()["status"] == "partial_refund_pending"
        db = SessionLocal()
        try:
            assert db.query(Payment).filter(Payment.checkout_ref == ref).first().refund_status == "Refund_Pending"
            assert db.query(Payment).filter(Payment.checkout_ref == ref).first().paid_at == captured_ts
        finally:
            db.close()

        # Full payment.refunded event marks Refunded cleanly
        full = _post_signed_webhook(wh_secret, {
            "event": "payment.refunded",
            "payload": {"payment": {"entity": {"id": rzp_pid, "order_id": rzp_oid, "amount_refunded": 150000, "currency": "INR", "status": "refunded", "refund_status": "full"}}},
        }, "evt-rf-full")
        assert full.status_code == 200 and full.json()["status"] == "ok"
        db = SessionLocal()
        try:
            assert db.query(Payment).filter(Payment.checkout_ref == ref).first().refund_status == "Refunded"
            assert db.query(Order).filter(Order.id == oid).first().refund_status == "Refunded"
        finally:
            db.close()

        # Refund event on an uncollected COD payment is ignored (never marks Refunded)
        chk_cod = _place_cod_cart(cust, [{"product_id": prod_id, "size": "8", "quantity": 1}])
        cod_ref = chk_cod["payment"]["checkout_ref"]
        db = SessionLocal()
        try:
            pc = db.query(Payment).filter(Payment.checkout_ref == cod_ref).first()
            pc.provider_payment_id = "pay_fake_cod_ref"
            db.commit()
        finally:
            db.close()
        cod_rf = _post_signed_webhook(wh_secret, {
            "event": "refund.processed",
            "payload": {"refund": {"entity": {"id": "rf_cod", "payment_id": "pay_fake_cod_ref", "status": "processed"}}},
        }, "evt-rf-cod")
        assert cod_rf.status_code == 200 and cod_rf.json()["status"] == "ignored_non_online"
        db = SessionLocal()
        try:
            assert db.query(Payment).filter(Payment.checkout_ref == cod_ref).first().refund_status != "Refunded"
        finally:
            db.close()


def test_verify_payment_fetches_razorpay_outside_row_lock():
    cust = _headers("asawari@gmail.com", "customer123")
    prod_id = _create_product(stock=5, price=1200.0)
    chk = _place_cod_cart(cust, [{"product_id": prod_id, "size": "8", "quantity": 1}])
    ref = chk["payment"]["checkout_ref"]
    rzp_oid = f"order_vf_{uuid.uuid4().hex[:8]}"
    rzp_pid = f"pay_vf_{uuid.uuid4().hex[:8]}"
    key_secret = "vf-test-key-secret"

    db = SessionLocal()
    try:
        p = db.query(Payment).filter(Payment.checkout_ref == ref).first()
        p.method = "ONLINE"
        p.provider = "razorpay"
        p.provider_order_id = rzp_oid
        p.status = "Created"
        p.verified_via = None
        db.commit()
    finally:
        db.close()

    sig = hmac.new(key_secret.encode("utf-8"), f"{rzp_oid}|{rzp_pid}".encode("utf-8"), hashlib.sha256).hexdigest()
    lock_calls = []
    orig_lock = payment_routes.lock_query

    def _spy_lock(query, db_sess):
        lock_calls.append("locked")
        return orig_lock(query, db_sess)

    def _fake_fetch(_pid):
        # Verify lock_query has NOT been called yet when hitting external Razorpay HTTP endpoint
        assert lock_calls == [], "External Razorpay fetch must run BEFORE acquiring FOR UPDATE row lock!"
        return {"id": rzp_pid, "order_id": rzp_oid, "currency": "INR", "amount": 120000, "status": "captured"}

    with patch.object(settings, "RAZORPAY_KEY_SECRET", key_secret), \
         patch.object(payment_routes, "lock_query", side_effect=_spy_lock), \
         patch.object(payment_routes, "_fetch_razorpay_payment", side_effect=_fake_fetch):
        res = client.post("/api/payments/verify", headers=cust, json={
            "checkout_ref": ref,
            "razorpay_order_id": rzp_oid,
            "razorpay_payment_id": rzp_pid,
            "razorpay_signature": sig,
        })
    assert res.status_code == 200, res.text
    assert res.json()["verified"] is True
    assert len(lock_calls) >= 1
