import json
import os
import subprocess
import sys
import uuid
from collections import deque
from starlette.requests import Request
from fastapi.testclient import TestClient

from backend.app.auth import get_password_hash
from backend.app.config import Settings, validate_runtime_security
from backend.app.database import SessionLocal
from backend.app.models import DeliveryItem, DeliveryPartnerProfile, Order, Payment, Product, ProductionItem, User
from backend.app.main import app
from backend.app.routers import auth_routes
from backend.tests.auth_helpers import cached_auth_headers


client = TestClient(app)


def _headers(email: str, password: str) -> dict:
    return cached_auth_headers(client, email, password)


def _create_product(stock: int = 12, price: float = 1299.0, mrp: float = None) -> int:
    db = SessionLocal()
    try:
        p = Product(
            name=f"P56 Pair {uuid.uuid4().hex[:6]}",
            design="Classic",
            category="Men Traditional",
            material="Buff Leather",
            available_sizes="7,8,9",
            price=price,
            mrp=mrp,
            stock=stock,
            is_active=True,
        )
        db.add(p)
        db.commit()
        db.refresh(p)
        return p.id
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
                phone="9800000010",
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
                    max_active_deliveries=10,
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
        headers={**cust_hdr, "Idempotency-Key": f"p56-{uuid.uuid4().hex}"},
        json={
            "items": items,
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
    return r.json()


def test_production_lifecycle_guards_and_repeat_completion():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    prod_id = _create_product(stock=10)

    # 1. Normal In Production -> Completed -> Ready for Dispatch (+ idempotent repeat)
    chk = _place_cod_cart(cust, [{"product_id": prod_id, "size": "8", "quantity": 1}])
    oid = chk["orders"][0]["id"]
    assert client.post(f"/api/owner/orders/{oid}/accept", headers=owner).status_code == 200
    queue = client.get("/api/owner/production", headers=owner).json()
    p_item = next(x for x in queue if x["order_id"] == oid)

    # Negative quantity & invalid production status rejected with 422
    assert client.patch(f"/api/owner/production/{p_item['id']}", headers=owner, json={"completed_quantity": -1}).status_code == 422
    assert client.patch(f"/api/owner/production/{p_item['id']}", headers=owner, json={"status": "BogusState"}).status_code == 422

    # Valid completion
    ok = client.patch(f"/api/owner/production/{p_item['id']}", headers=owner, json={"completed_quantity": 1, "status": "Completed"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "Completed"
    assert client.get(f"/api/orders/{oid}", headers=owner).json()["status"] == "Ready for Dispatch"

    # Repeated completion is idempotent
    rep = client.patch(f"/api/owner/production/{p_item['id']}", headers=owner, json={"completed_quantity": 1, "status": "Completed"})
    assert rep.status_code == 200
    assert client.get(f"/api/orders/{oid}", headers=owner).json()["status"] == "Ready for Dispatch"

    # Rejecting order preserves Completed production history (Edge Case C)
    rej = client.post(f"/api/owner/orders/{oid}/reject", headers=owner)
    assert rej.status_code == 200
    db = SessionLocal()
    try:
        assert db.query(ProductionItem).filter(ProductionItem.id == p_item["id"]).first().status == "Completed"
        assert db.query(Order).filter(Order.id == oid).first().status == "Cancelled"
    finally:
        db.close()

    # 2. Cannot complete production for a Cancelled order (no resurrection!)
    r_canc = client.patch(f"/api/owner/production/{p_item['id']}", headers=owner, json={"status": "Completed"})
    assert r_canc.status_code == 400
    db = SessionLocal()
    try:
        assert db.query(Order).filter(Order.id == oid).first().status == "Cancelled"
    finally:
        db.close()

    # 3. Cannot complete production for a Delivered order
    chk2 = _place_cod_cart(cust, [{"product_id": prod_id, "size": "8", "quantity": 1}])
    oid2 = chk2["orders"][0]["id"]
    assert client.post(f"/api/owner/orders/{oid2}/accept", headers=owner).status_code == 200
    p_item2 = next(x for x in client.get("/api/owner/production", headers=owner).json() if x["order_id"] == oid2)
    assert client.patch(f"/api/owner/production/{p_item2['id']}", headers=owner, json={"completed_quantity": 1, "status": "Completed"}).status_code == 200
    assert client.patch(f"/api/owner/orders/{oid2}/status", headers=owner, json={"status": "Out for Delivery"}).status_code == 200
    assert client.patch(f"/api/owner/orders/{oid2}/status", headers=owner, json={"status": "Delivered"}).status_code == 200
    assert client.patch(f"/api/owner/production/{p_item2['id']}", headers=owner, json={"completed_quantity": 1, "status": "Completed"}).status_code == 400
    assert client.get(f"/api/orders/{oid2}", headers=owner).json()["status"] == "Delivered"


def test_owner_and_central_status_guards_payment_and_delivery_consistency():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    p1_id, p1_hdr = _ensure_partner(f"p56.r1.{uuid.uuid4().hex[:5]}@example.com", "P56 Rider")
    prod_id = _create_product(stock=10)

    # Unpaid online order (Pending payment) cannot advance to In Production / Delivered via either PATCH route
    chk = _place_cod_cart(cust, [{"product_id": prod_id, "size": "8", "quantity": 1}])
    oid_unpaid = chk["orders"][0]["id"]
    db = SessionLocal()
    try:
        o = db.query(Order).filter(Order.id == oid_unpaid).first()
        o.payment_status = "Pending"
        db.commit()
    finally:
        db.close()

    assert client.patch(f"/api/owner/orders/{oid_unpaid}/status", headers=owner, json={"status": "In Production"}).status_code == 400
    assert client.patch(f"/api/orders/{oid_unpaid}/status", headers=owner, json={"status": "In Production"}).status_code == 400

    # COD order with Assigned / Rejected delivery cannot be marked Delivered through owner shortcut
    chk_cod = _place_cod_cart(cust, [{"product_id": prod_id, "size": "8", "quantity": 1}])
    oid_cod = chk_cod["orders"][0]["id"]
    assert client.patch(f"/api/owner/orders/{oid_cod}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    assert client.post(f"/api/owner/orders/{oid_cod}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200

    db = SessionLocal()
    try:
        did = db.query(DeliveryItem).filter(DeliveryItem.order_id == oid_cod).first().id
    finally:
        db.close()

    # Delivery is Assigned — owner shortcuts to Out for Delivery / Delivered blocked on BOTH routes!
    assert client.patch(f"/api/owner/orders/{oid_cod}/status", headers=owner, json={"status": "Out for Delivery"}).status_code == 400
    assert client.patch(f"/api/orders/{oid_cod}/status", headers=owner, json={"status": "Out for Delivery"}).status_code == 400
    assert client.patch(f"/api/owner/orders/{oid_cod}/status", headers=owner, json={"status": "Delivered"}).status_code == 400
    assert client.patch(f"/api/orders/{oid_cod}/status", headers=owner, json={"status": "Delivered"}).status_code == 400

    # Valid delivery progression clears stale timestamps on reassignment too (Edge Case D)
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Accepted"}).status_code == 200
    assert client.post(f"/api/delivery/{did}/reject", headers=p1_hdr, json={"reason": "vehicle"}).status_code == 200
    # Owner cannot jump a Rejected delivery straight to Out for Delivery or Delivered
    assert client.patch(f"/api/owner/orders/{oid_cod}/status", headers=owner, json={"status": "Out for Delivery"}).status_code == 400
    assert client.patch(f"/api/owner/orders/{oid_cod}/status", headers=owner, json={"status": "Delivered"}).status_code == 400
    assert client.patch(f"/api/owner/orders/{oid_cod}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    # Reassign resets accepted_at / picked_up_at / delivered_at
    assert client.post(f"/api/owner/orders/{oid_cod}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200
    db = SessionLocal()
    try:
        d_re = db.query(DeliveryItem).filter(DeliveryItem.id == did).first()
        assert d_re.status == "Assigned"
        assert d_re.accepted_at is None
        assert d_re.picked_up_at is None
        assert d_re.delivered_at is None
    finally:
        db.close()


def test_multi_item_cod_shared_payment_accounting_and_corrupt_refs():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    p1_id, p1_hdr = _ensure_partner(f"p56.cod.{uuid.uuid4().hex[:5]}@example.com", "COD Rider")
    prod_a = _create_product(stock=10, price=1000.0)
    prod_b = _create_product(stock=10, price=1500.0)

    # 1. Two COD orders sharing one Payment row
    chk = _place_cod_cart(cust, [
        {"product_id": prod_a, "size": "8", "quantity": 1},
        {"product_id": prod_b, "size": "8", "quantity": 1},
    ])
    o1_id, o2_id = chk["orders"][0]["id"], chk["orders"][1]["id"]
    pay_ref = chk["payment"]["checkout_ref"]

    for oid in (o1_id, o2_id):
        assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
        assert client.post(f"/api/owner/orders/{oid}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200

    # 2. Collect ONLY first order -> shared Payment MUST remain COD_Pending!
    c1 = client.post(f"/api/delivery/orders/{o1_id}/confirm-cod", headers=p1_hdr)
    assert c1.status_code == 200, c1.text
    # Repeat confirmation of first order BEFORE second order is collected must be idempotent
    c1_rep = client.post(f"/api/delivery/orders/{o1_id}/confirm-cod", headers=p1_hdr)
    assert c1_rep.status_code == 200 and c1_rep.json()["already_collected"] is True
    db = SessionLocal()
    try:
        o1 = db.query(Order).filter(Order.id == o1_id).first()
        o2 = db.query(Order).filter(Order.id == o2_id).first()
        pay = db.query(Payment).filter(Payment.checkout_ref == pay_ref).first()
        assert o1.payment_status == "Paid"
        assert o2.payment_status == "COD"
        assert pay.status == "COD_Pending"
        assert pay.paid_at is None
    finally:
        db.close()

    # 3. Collect second order -> shared Payment now transitions to Paid!
    c2 = client.post(f"/api/delivery/orders/{o2_id}/confirm-cod", headers=p1_hdr)
    assert c2.status_code == 200, c2.text
    db = SessionLocal()
    try:
        pay = db.query(Payment).filter(Payment.checkout_ref == pay_ref).first()
        assert pay.status == "Paid"
        assert pay.verified_via == "cod_collected"
        first_paid_at = pay.paid_at
        assert first_paid_at is not None
        assert db.query(Payment).filter(Payment.checkout_ref == pay_ref).count() == 1
    finally:
        db.close()

    # 4. Repeated confirmation is idempotent and preserves paid_at
    rep = client.post(f"/api/delivery/orders/{o2_id}/confirm-cod", headers=p1_hdr)
    assert rep.status_code == 200 and rep.json()["already_collected"] is True
    db = SessionLocal()
    try:
        assert db.query(Payment).filter(Payment.checkout_ref == pay_ref).first().paid_at == first_paid_at
    finally:
        db.close()

    # 5. Already-paid non-COD order rejected
    prod_c = _create_product(stock=5)
    chk_paid = _place_cod_cart(cust, [{"product_id": prod_c, "size": "8", "quantity": 1}])
    o3_id = chk_paid["orders"][0]["id"]
    p3_ref = chk_paid["payment"]["checkout_ref"]
    assert client.patch(f"/api/owner/orders/{o3_id}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    assert client.post(f"/api/owner/orders/{o3_id}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200
    db = SessionLocal()
    try:
        db.query(Order).filter(Order.id == o3_id).first().payment_status = "Paid"
        p3 = db.query(Payment).filter(Payment.checkout_ref == p3_ref).first()
        p3.status = "Paid"
        p3.verified_via = "signature+api"
        db.commit()
    finally:
        db.close()
    assert client.post(f"/api/delivery/orders/{o3_id}/confirm-cod", headers=owner).status_code == 400

    # 6. Missing / invalid order ID in payment.order_ids fails closed (400)
    chk_bad = _place_cod_cart(cust, [{"product_id": prod_c, "size": "8", "quantity": 1}])
    o4_id = chk_bad["orders"][0]["id"]
    p4_ref = chk_bad["payment"]["checkout_ref"]
    assert client.patch(f"/api/owner/orders/{o4_id}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    assert client.post(f"/api/owner/orders/{o4_id}/assign-delivery", headers=owner, json={"partner_id": p1_id}).status_code == 200
    db = SessionLocal()
    try:
        db.query(Payment).filter(Payment.checkout_ref == p4_ref).first().order_ids = json.dumps([o4_id, 999999])
        db.commit()
    finally:
        db.close()
    assert client.post(f"/api/delivery/orders/{o4_id}/confirm-cod", headers=p1_hdr).status_code == 400
    db = SessionLocal()
    try:
        assert db.query(Order).filter(Order.id == o4_id).first().payment_status == "COD"
        assert db.query(Payment).filter(Payment.checkout_ref == p4_ref).first().status == "COD_Pending"
    finally:
        db.close()


def test_product_archival_and_mrp_validation():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")

    # MRP < price rejected on create and partial update (Edge Case B)
    assert client.post("/api/owner/products", headers=owner, json={"name": "Bad MRP Pair", "price": 1500, "mrp": 1200, "stock": 5}).status_code == 422
    ok = client.post("/api/owner/products", headers=owner, json={"name": "Good MRP Pair", "price": 1200, "mrp": 1500, "stock": 5})
    assert ok.status_code == 200
    pid = ok.json()["id"]
    assert client.put(f"/api/owner/products/{pid}", headers=owner, json={"mrp": 1000}).status_code == 422
    assert client.put(f"/api/owner/products/{pid}", headers=owner, json={"price": 1800}).status_code == 422

    # NaN / Inf stringified JSON rejected by API
    for raw_bad in ('{"name":"NaN Test","price":NaN,"stock":1}', '{"name":"Inf Test","price":Infinity,"stock":1}'):
        res = client.post("/api/owner/products", headers={**owner, "Content-Type": "application/json"}, content=raw_bad)
        assert res.status_code in (400, 422)

    # Product referenced by historical order is archived (not hard-deleted, no 500) (Edge Case A)
    chk = _place_cod_cart(cust, [{"product_id": pid, "size": "8", "quantity": 1}])
    oid = chk["orders"][0]["id"]
    del_res = client.delete(f"/api/owner/products/{pid}", headers=owner)
    assert del_res.status_code == 200, del_res.text
    assert del_res.json()["archived"] is True and del_res.json()["deleted"] is False
    assert all(p["id"] != pid for p in client.get("/api/customer/products").json())
    assert client.get(f"/api/orders/{oid}", headers=owner).json()["product_id"] == pid


def test_proxy_trust_validation_and_bounded_bucket_eviction(monkeypatch):
    def _req(peer, xff):
        return Request({
            "type": "http", "method": "POST", "path": "/api/auth/login",
            "headers": [(b"x-forwarded-for", xff.encode("latin-1"))] if xff else [],
            "client": (peer, 5000),
        })

    # TRUST_PROXY_HEADERS=True WITHOUT TRUSTED_PROXY_IPS never trusts forwarded headers
    monkeypatch.setattr(auth_routes.settings, "TRUST_PROXY_HEADERS", True)
    monkeypatch.setattr(auth_routes.settings, "TRUSTED_PROXY_IPS", "")
    assert auth_routes._client_ip(_req("203.0.113.10", "1.1.1.1")) == "203.0.113.10"

    # Untrusted peer cannot spoof X-Forwarded-For even with TRUSTED_PROXY_IPS populated
    monkeypatch.setattr(auth_routes.settings, "TRUSTED_PROXY_IPS", "10.0.0.0/8")
    assert auth_routes._client_ip(_req("203.0.113.99", "1.1.1.1")) == "203.0.113.99"

    # Trusted peer walks right-to-left skipping trusted hops
    assert auth_routes._client_ip(_req("10.0.0.2", "1.2.3.4, 198.51.100.7, 10.0.0.5")) == "198.51.100.7"

    # Saturated active buckets fail closed (429) without exceeding cap or evicting active attackers
    with auth_routes._RATE_LOCK:
        auth_routes._ATTEMPTS.clear()
        import time
        now = time.monotonic()
        for i in range(auth_routes._MAX_RATE_BUCKETS):
            auth_routes._ATTEMPTS[f"active:{i}"] = deque([now])
    try:
        try:
            auth_routes._check_rate_limit("brand-new-key", limit=5, window_seconds=300)
            assert False, "Expected HTTP 429 when bucket table is saturated with active entries"
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 429
        assert len(auth_routes._ATTEMPTS) == auth_routes._MAX_RATE_BUCKETS
    finally:
        with auth_routes._RATE_LOCK:
            auth_routes._ATTEMPTS.clear()


def test_secret_key_periodic_and_subprocess_fail_closed():
    for bad in ("changeme-changeme-changeme-chang", "abcdabcdabcdabcdabcdabcdabcdabcd", "secret_default_password_example_key"):
        cfg = Settings(ENVIRONMENT="staging", SECRET_KEY=bad, DATABASE_URL="postgresql://u:p@h/sanand_staging")
        try:
            validate_runtime_security(cfg)
            assert False, f"Weak secret should have been rejected: length={len(bad)}"
        except RuntimeError as exc:
            assert bad not in str(exc)

    # Subprocess import of backend.app.main with ENVIRONMENT=staging & weak SECRET_KEY fails closed
    env = os.environ.copy()
    env["ENVIRONMENT"] = "staging"
    env["DATABASE_URL"] = "postgresql://u:p@localhost/sanand_staging"
    env["SECRET_KEY"] = "changeme-changeme-changeme-chang"
    res = subprocess.run(
        [sys.executable, "-c", "import backend.app.main"],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res.returncode != 0
    assert "SECRET_KEY" in (res.stderr + res.stdout)
    assert "changeme-changeme-changeme-chang" not in (res.stderr + res.stdout)
