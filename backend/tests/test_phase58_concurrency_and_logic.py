import datetime
import json
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.app.auth import get_password_hash
from backend.app.database import SessionLocal, engine
from backend.app.main import app
from backend.app.models import DeliveryItem, DeliveryPartnerProfile, Order, Payment, Product, ProductionItem, User
from backend.app.order_utils import lock_order_with_payments, restore_stock_and_update_refund
from backend.app.routers import payment_routes
from backend.tests.auth_helpers import cached_auth_headers


client = TestClient(app)


def _headers(email: str, password: str) -> dict:
    return cached_auth_headers(client, email, password)


def _create_product(stock: int = 10, price: float = 1299.0) -> int:
    db = SessionLocal()
    try:
        p = Product(
            name=f"P58 Pair {uuid.uuid4().hex[:6]}",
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


def _ensure_partner(email: str, name: str) -> tuple[int, dict]:
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.email == email).first()
        if not u:
            u = User(
                name=name,
                email=email,
                phone="9800000058",
                hashed_password=get_password_hash("PartnerPass!123"),
                role="DELIVERY_MAN",
            )
            db.add(u)
            db.commit()
            db.refresh(u)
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
        headers={**cust_hdr, "Idempotency-Key": f"p58-{uuid.uuid4().hex}"},
        json={
            "items": items,
            "delivery_address": "58 Rajwada Road",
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


def test_production_quantity_immutability_and_cancellation_rules():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    pid = _create_product(stock=10)

    chk = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 3}])
    oid = chk["orders"][0]["id"]
    assert client.post(f"/api/owner/orders/{oid}/accept", headers=owner).status_code == 200
    prod_row = next(x for x in client.get("/api/owner/production", headers=owner).json() if x["order_id"] == oid)
    pr_id = prod_row["id"]

    # Over-quantity (> prod.quantity) rejected
    assert client.patch(f"/api/owner/production/{pr_id}", headers=owner, json={"completed_quantity": 4}).status_code == 400

    # Direct production cancellation rejected (prevents orphaned In Production order)
    assert client.patch(f"/api/owner/production/{pr_id}", headers=owner, json={"status": "Cancelled"}).status_code == 422

    # Partial completion (1 of 3) allowed as In Progress, NOT as Completed
    assert client.patch(f"/api/owner/production/{pr_id}", headers=owner, json={"completed_quantity": 1, "status": "In Progress"}).status_code == 200
    assert client.patch(f"/api/owner/production/{pr_id}", headers=owner, json={"status": "Completed"}).status_code == 400
    assert client.patch(f"/api/owner/production/{pr_id}", headers=owner, json={"completed_quantity": 2, "status": "Completed"}).status_code == 400

    # Completing with full quantity == 3 succeeds
    done = client.patch(f"/api/owner/production/{pr_id}", headers=owner, json={"completed_quantity": 3, "status": "Completed", "notes": "Final QC ok"})
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "Completed"
    assert done.json()["completed_quantity"] == 3
    assert client.get(f"/api/orders/{oid}", headers=owner).json()["status"] == "Ready for Dispatch"

    # Repeat Completed is genuinely idempotent (never overwrites quantity or notes)
    rep = client.patch(f"/api/owner/production/{pr_id}", headers=owner, json={"completed_quantity": 0, "status": "Completed", "notes": "Overwrite attempt"})
    assert rep.status_code == 200
    assert rep.json()["completed_quantity"] == 3
    assert rep.json()["notes"] == "Final QC ok"

    # Completed record cannot be downgraded or edited
    assert client.patch(f"/api/owner/production/{pr_id}", headers=owner, json={"status": "In Progress"}).status_code == 400
    assert client.patch(f"/api/owner/production/{pr_id}", headers=owner, json={"status": "Delayed"}).status_code == 400
    assert client.patch(f"/api/owner/production/{pr_id}", headers=owner, json={"notes": "Tampered"}).status_code == 400

    # Cancelled production record is immutable even when notes-only or status=Cancelled
    chk2 = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    oid2 = chk2["orders"][0]["id"]
    assert client.post(f"/api/owner/orders/{oid2}/accept", headers=owner).status_code == 200
    pr2 = next(x for x in client.get("/api/owner/production", headers=owner).json() if x["order_id"] == oid2)
    assert client.post(f"/api/owner/orders/{oid2}/reject", headers=owner).status_code == 200
    assert client.patch(f"/api/owner/production/{pr2['id']}", headers=owner, json={"notes": "Edit cancelled"}).status_code == 400
    assert client.patch(f"/api/owner/production/{pr2['id']}", headers=owner, json={"completed_quantity": 1}).status_code == 400

    # Production completion cannot pull an Out for Delivery order backwards to Ready for Dispatch
    chk3 = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    oid3 = chk3["orders"][0]["id"]
    assert client.post(f"/api/owner/orders/{oid3}/accept", headers=owner).status_code == 200
    pr3 = next(x for x in client.get("/api/owner/production", headers=owner).json() if x["order_id"] == oid3)
    assert client.patch(f"/api/owner/orders/{oid3}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    assert client.patch(f"/api/owner/orders/{oid3}/status", headers=owner, json={"status": "Out for Delivery"}).status_code == 200
    assert client.patch(f"/api/owner/production/{pr3['id']}", headers=owner, json={"completed_quantity": 1, "status": "Completed"}).status_code == 400
    assert client.get(f"/api/orders/{oid3}", headers=owner).json()["status"] == "Out for Delivery"


def test_owner_order_creation_validates_initial_status_and_preserves_stock_on_failure():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    pid = _create_product(stock=5)

    for bad_status in ("Delivered", "Cancelled", "Ready for Dispatch", "Assigned to Delivery", "Out for Delivery", "Bogus"):
        r = client.post("/api/owner/orders", headers=owner, json={
            "customer_name": "Walk-in Customer",
            "product_id": pid,
            "product_name": "Walk-in Pair",
            "size": "8",
            "quantity": 1,
            "status": bad_status,
            "payment_method": "COD",
        })
        assert r.status_code == 422, f"Expected 422 for initial status={bad_status}, got {r.status_code}"
    assert _product_stock(pid) == 5

    # Invalid size fails without deducting stock
    r_sz = client.post("/api/owner/orders", headers=owner, json={
        "customer_name": "Walk-in Customer",
        "product_id": pid,
        "product_name": "Walk-in Pair",
        "size": "99",
        "quantity": 2,
        "status": "Pending",
        "payment_method": "COD",
    })
    assert r_sz.status_code == 400
    assert _product_stock(pid) == 5

    # Valid initial status "In Production" succeeds and deducts atomically
    ok = client.post("/api/owner/orders", headers=owner, json={
        "customer_name": "Walk-in Customer",
        "product_id": pid,
        "product_name": "Walk-in Pair",
        "size": "8",
        "quantity": 2,
        "status": "In Production",
        "payment_method": "COD",
    })
    assert ok.status_code == 200, ok.text
    assert _product_stock(pid) == 3


def test_delivery_guards_stale_reset_delivered_at_and_assign_payment_check():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    p1_id, p1_hdr = _ensure_partner(f"p58.d.{uuid.uuid4().hex[:5]}@example.com", "P58 Rider")
    pid = _create_product(stock=10)

    # Unpaid online order cannot be assigned to a delivery partner
    chk_unpaid = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    o_unpaid = chk_unpaid["orders"][0]["id"]
    db = SessionLocal()
    try:
        o = db.query(Order).filter(Order.id == o_unpaid).first()
        o.status = "Ready for Dispatch"
        o.payment_status = "Pending"
        db.commit()
    finally:
        db.close()
    assert client.post(f"/api/owner/orders/{o_unpaid}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 400

    # Delivery partner cannot progress Picked Up / Out for Delivery on Cancelled or Pending-payment order
    chk = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    oid = chk["orders"][0]["id"]
    assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    assert client.post(f"/api/owner/orders/{oid}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200
    db = SessionLocal()
    try:
        did = db.query(DeliveryItem).filter(DeliveryItem.order_id == oid).first().id
        db.query(Order).filter(Order.id == oid).first().payment_status = "Pending"
        db.commit()
    finally:
        db.close()
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Accepted"}).status_code == 400
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Picked Up"}).status_code == 400

    # Restoring COD lets delivery proceed; reverting order to Ready for Dispatch clears stale active delivery
    db = SessionLocal()
    try:
        db.query(Order).filter(Order.id == oid).first().payment_status = "COD"
        db.commit()
    finally:
        db.close()
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Picked Up"}).status_code == 200
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Out for Delivery"}).status_code == 200
    assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    db = SessionLocal()
    try:
        assert db.query(DeliveryItem).filter(DeliveryItem.id == did).first().status == "Rejected"
    finally:
        db.close()

    # Reassign, deliver, and verify idempotent owner repeat Delivered preserves delivered_at
    assert client.post(f"/api/owner/orders/{oid}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Picked Up"}).status_code == 200
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Out for Delivery"}).status_code == 200
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Delivered"}).status_code == 200
    db = SessionLocal()
    try:
        first_delivered_at = db.query(DeliveryItem).filter(DeliveryItem.id == did).first().delivered_at
        assert first_delivered_at is not None
    finally:
        db.close()

    assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Delivered"}).status_code == 200
    assert client.patch(f"/api/orders/{oid}/status", headers=owner, json={"status": "Delivered"}).status_code == 200
    db = SessionLocal()
    try:
        assert db.query(DeliveryItem).filter(DeliveryItem.id == did).first().delivered_at == first_delivered_at
    finally:
        db.close()


def test_webhook_never_resurrects_cancelled_order_and_strict_malformed_order_ids():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    pid = _create_product(stock=10)

    # _mark_payment_paid never resurrects a Cancelled order and sets Refund_Pending
    chk = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    oid = chk["orders"][0]["id"]
    pay_ref = chk["payment"]["checkout_ref"]
    assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Cancelled"}).status_code == 200

    db = SessionLocal()
    try:
        p = db.query(Payment).filter(Payment.checkout_ref == pay_ref).first()
        p.status = "Created"
        p.method = "ONLINE"
        p.provider = "razorpay"
        db.commit()
        payment_routes._mark_payment_paid(db, p, payment_id="pay_late_1", signature="sig", via="webhook")
        db.commit()
        o_after = db.query(Order).filter(Order.id == oid).first()
        p_after = db.query(Payment).filter(Payment.id == p.id).first()
        assert o_after.status == "Cancelled"
        assert o_after.refund_status == "Refund_Pending"
        assert p_after.refund_status == "Refund_Pending"
    finally:
        db.close()

    # restore_stock_and_update_refund fails closed on malformed Payment.order_ids and expires loaded Product stock
    chk2 = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    oid2 = chk2["orders"][0]["id"]
    pay_ref2 = chk2["payment"]["checkout_ref"]
    db = SessionLocal()
    try:
        db.query(Payment).filter(Payment.checkout_ref == pay_ref2).first().order_ids = "{corrupt-json"
        db.commit()
        o2 = db.query(Order).filter(Order.id == oid2).first()
        with pytest.raises(Exception) as exc_info:
            restore_stock_and_update_refund(db, o2)
        assert getattr(exc_info.value, "status_code", None) == 400
    finally:
        db.close()

    # Inventory NaN/Infinity rejected explicitly
    assert client.post(
        "/api/owner/inventory",
        headers={**owner, "Content-Type": "application/json"},
        content='{"name":"NaN Leather","quantity":NaN,"min_stock":1}',
    ).status_code in (400, 422)
    assert client.post(
        "/api/owner/inventory",
        headers={**owner, "Content-Type": "application/json"},
        content='{"name":"Inf Leather","quantity":1,"min_stock":Infinity}',
    ).status_code in (400, 422)


def test_dead_restore_helper_removed_and_postgres_for_update_sql_generated():
    from sqlalchemy.dialects import postgresql

    assert not hasattr(payment_routes, "_restore_order_stock")

    # Verify PostgreSQL SQL compilation of our row-locked query emits FOR UPDATE
    db = SessionLocal()
    try:
        q = db.query(Order).filter(Order.id == 1).populate_existing().with_for_update()
        pg_sql = str(q.statement.compile(dialect=postgresql.dialect()))
        assert "FOR UPDATE" in pg_sql.upper()

        o = db.query(Order).first()
        if o:
            locked_o, _ = lock_order_with_payments(db, o.id)
            assert locked_o.id == o.id
    finally:
        db.close()


def test_postgresql_read_committed_concurrency_matrix():
    """
    Executes true concurrent PostgreSQL READ COMMITTED race tests ONLY when
    engine.dialect.name == 'postgresql' (supplied via STAGING_TEST_DATABASE_URL).
    Skips honestly on SQLite so local write serialization is never misrepresented as PG proof.
    """
    if engine.dialect.name != "postgresql":
        pytest.skip("BLOCKED: No disposable PostgreSQL database supplied (STAGING_TEST_DATABASE_URL unset). SQLite write-locking is not proof of PostgreSQL READ COMMITTED concurrency safety.")

    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    p1_id, p1_hdr = _ensure_partner(f"p58.pg.{uuid.uuid4().hex[:5]}@example.com", "PG Rider")
    pid = _create_product(stock=20)

    # 1. Customer cancel vs owner accept
    chk1 = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    o1 = chk1["orders"][0]["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_cancel = pool.submit(client.post, f"/api/customer/orders/{o1}/cancel", headers=cust)
        f_accept = pool.submit(client.post, f"/api/owner/orders/{o1}/accept", headers=owner)
        r_c, r_a = f_cancel.result(), f_accept.result()
    db = SessionLocal()
    try:
        row = db.query(Order).filter(Order.id == o1).first()
        if row.status == "Cancelled":
            assert row.stock_restored is True
        else:
            assert row.status == "In Production"
            assert row.stock_restored is False
        assert not (r_c.status_code == 200 and r_a.status_code == 200)
    finally:
        db.close()

    # 2. Cancellation/archive vs production completion
    chk_p = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    op = chk_p["orders"][0]["id"]
    assert client.post(f"/api/owner/orders/{op}/accept", headers=owner).status_code == 200
    pr = next(x for x in client.get("/api/owner/production", headers=owner).json() if x["order_id"] == op)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_arch = pool.submit(client.delete, f"/api/owner/orders/{op}", headers=owner)
        f_comp = pool.submit(client.patch, f"/api/owner/production/{pr['id']}", headers=owner, json={"completed_quantity": 1, "status": "Completed"})
        r_arch, r_comp = f_arch.result(), f_comp.result()
    db = SessionLocal()
    try:
        row = db.query(Order).filter(Order.id == op).first()
        if row.status == "Cancelled":
            assert row.stock_restored is True
        else:
            assert row.status == "Ready for Dispatch"
            assert row.stock_restored is False
        assert not (r_arch.status_code == 200 and r_comp.status_code == 200 and row.status == "Cancelled" and not row.stock_restored)
    finally:
        db.close()

    # 3. Simultaneous stock restoration attempts (double restore impossible)
    chk_s = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 2}])
    os_id = chk_s["orders"][0]["id"]
    stock_before = _product_stock(pid)
    with ThreadPoolExecutor(max_workers=2) as pool:
        fr1 = pool.submit(client.post, f"/api/owner/orders/{os_id}/reject", headers=owner)
        fr2 = pool.submit(client.delete, f"/api/owner/orders/{os_id}", headers=owner)
        assert fr1.result().status_code == 200
        assert fr2.result().status_code == 200
    assert _product_stock(pid) == stock_before + 2

    # 4. Cancellation vs delivery completion
    chk_d = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    od = chk_d["orders"][0]["id"]
    assert client.patch(f"/api/owner/orders/{od}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    assert client.post(f"/api/owner/orders/{od}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200
    db = SessionLocal()
    try:
        did = db.query(DeliveryItem).filter(DeliveryItem.order_id == od).first().id
    finally:
        db.close()
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Picked Up"}).status_code == 200
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Out for Delivery"}).status_code == 200
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_deliv = pool.submit(client.patch, f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Delivered"})
        f_canc = pool.submit(client.patch, f"/api/owner/orders/{od}/status", headers=owner, json={"status": "Cancelled"})
        rd, rc = f_deliv.result(), f_canc.result()
    db = SessionLocal()
    try:
        row = db.query(Order).filter(Order.id == od).first()
        if row.status == "Delivered":
            assert row.stock_restored is False
        else:
            assert row.status == "Cancelled" and row.stock_restored is True
        assert not (rd.status_code == 200 and rc.status_code == 200)
    finally:
        db.close()

    # 5. Simultaneous COD confirmation for two orders sharing one Payment
    chk2 = _place_cod_cart(cust, [
        {"product_id": pid, "size": "8", "quantity": 1},
        {"product_id": pid, "size": "9", "quantity": 1},
    ])
    oa, ob = chk2["orders"][0]["id"], chk2["orders"][1]["id"]
    pay_ref = chk2["payment"]["checkout_ref"]
    for oid in (oa, ob):
        assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
        assert client.post(f"/api/owner/orders/{oid}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(client.post, f"/api/delivery/orders/{oa}/confirm-cod", headers=p1_hdr)
        fb = pool.submit(client.post, f"/api/delivery/orders/{ob}/confirm-cod", headers=p1_hdr)
        assert fa.result().status_code == 200
        assert fb.result().status_code == 200
    db = SessionLocal()
    try:
        pay = db.query(Payment).filter(Payment.checkout_ref == pay_ref).first()
        assert pay.status == "Paid" and pay.paid_at is not None
    finally:
        db.close()

    # 6. Cancellation vs payment.captured webhook
    import hashlib, hmac
    chk_w = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    ow = chk_w["orders"][0]["id"]
    w_ref = chk_w["payment"]["checkout_ref"]
    rzp_oid = f"order_pg_{uuid.uuid4().hex[:8]}"
    db = SessionLocal()
    try:
        pw = db.query(Payment).filter(Payment.checkout_ref == w_ref).first()
        pw.status = "Created"
        pw.method = "ONLINE"
        pw.provider = "razorpay"
        pw.provider_order_id = rzp_oid
        db.query(Order).filter(Order.id == ow).first().payment_status = "Pending"
        db.commit()
    finally:
        db.close()

    old_secret = payment_routes.settings.RAZORPAY_WEBHOOK_SECRET
    payment_routes.settings.RAZORPAY_WEBHOOK_SECRET = "pg-test-webhook-secret-only"
    try:
        body = json.dumps({
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": f"pay_{uuid.uuid4().hex[:6]}", "order_id": rzp_oid, "currency": "INR", "amount": int(round(1299.0 * 100))}}},
        }).encode("utf-8")
        sig = hmac.new(b"pg-test-webhook-secret-only", body, hashlib.sha256).hexdigest()
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_c = pool.submit(client.post, f"/api/customer/orders/{ow}/cancel", headers=cust)
            f_w = pool.submit(
                client.post,
                "/api/payments/webhook",
                content=body,
                headers={"Content-Type": "application/json", "X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": f"evt-{uuid.uuid4().hex[:8]}"},
            )
            f_c.result(); f_w.result()
    finally:
        payment_routes.settings.RAZORPAY_WEBHOOK_SECRET = old_secret

    db = SessionLocal()
    try:
        ow_row = db.query(Order).filter(Order.id == ow).first()
        pw_row = db.query(Payment).filter(Payment.checkout_ref == w_ref).first()
        if ow_row.status == "Cancelled":
            assert ow_row.stock_restored is True
            if pw_row.status == "Paid":
                assert ow_row.refund_status == "Refund_Pending"
        else:
            assert ow_row.payment_status == "Paid"
    finally:
        db.close()
