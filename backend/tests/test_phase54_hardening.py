import math
import uuid
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from backend.app.main import app
from backend.app.config import Settings, _DEFAULT_SECRET_KEY, validate_runtime_security
from backend.app.database import SessionLocal
from backend.app.models import DeliveryItem, DeliveryPartnerProfile, Order, Payment, Product, User
from backend.app.order_utils import DELIVERY_TRANSITIONS, ORDER_TRANSITIONS, validate_order_transition
from backend.app.routers import auth_routes
from backend.app.auth import get_password_hash
from backend.tests.auth_helpers import cached_auth_headers


client = TestClient(app)


def _headers(email: str, password: str) -> dict:
    return cached_auth_headers(client, email, password)


def _create_isolated_product(stock: int = 10, price: float = 1299.0) -> int:
    db = SessionLocal()
    try:
        p = Product(
            name=f"Hardening Test Pair {uuid.uuid4().hex[:6]}",
            design="Test Bota",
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


def _place_cod_order(cust_headers: dict, product_id: int, qty: int = 2) -> dict:
    res = client.post(
        "/api/payments/create-order",
        headers={**cust_headers, "Idempotency-Key": f"p54-{uuid.uuid4().hex}"},
        json={
            "items": [{"product_id": product_id, "size": "8", "quantity": qty}],
            "delivery_address": "123 Rajwada Road",
            "area": "Rajwada",
            "city": "Kolhapur",
            "state": "Maharashtra",
            "pincode": "416001",
            "customer_phone": "9822012345",
            "payment_method": "COD",
        },
    )
    assert res.status_code == 200, res.text
    return res.json()


def _ensure_partner(email: str, name: str, area: str = "Kolhapur, Rajwada") -> tuple[int, dict]:
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.email == email).first()
        if not u:
            u = User(
                name=name,
                email=email,
                phone="9800000001",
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
                    service_areas=area,
                    max_active_deliveries=10,
                )
            )
            db.commit()
        pid = u.id
    finally:
        db.close()
    return pid, _headers(email, "PartnerPass!123")


def test_order_transition_matrix_exhaustive():
    all_statuses = list(ORDER_TRANSITIONS.keys())
    for cur in all_statuses:
        for nxt in all_statuses:
            if nxt == cur or nxt in ORDER_TRANSITIONS[cur]:
                validate_order_transition(cur, nxt)
            else:
                with pytest.raises(Exception) as exc_info:
                    validate_order_transition(cur, nxt)
                assert getattr(exc_info.value, "status_code", None) == 400

    # Unknown status must fail with 400
    with pytest.raises(Exception) as exc_info:
        validate_order_transition("Pending", "InventedStatus")
    assert getattr(exc_info.value, "status_code", None) == 400


def test_order_lifecycle_blocks_reopen_and_restores_stock_once():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    pid = _create_isolated_product(stock=10)

    # Order 1: Cancel -> cannot return to production or reopen, stock restored once
    chk = _place_cod_order(cust, pid, qty=3)
    oid = chk["orders"][0]["id"]
    assert _product_stock(pid) == 7

    # Pending -> Out for Delivery / Delivered invalid
    assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Out for Delivery"}).status_code == 400
    assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Delivered"}).status_code == 400

    # Legitimate cancel restores stock once
    c1 = client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Cancelled"})
    assert c1.status_code == 200
    assert _product_stock(pid) == 10

    # Repeated cancel is idempotent and never double-restores
    c2 = client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Cancelled"})
    assert c2.status_code == 200
    assert _product_stock(pid) == 10

    # Reject endpoint on cancelled order does not double-restore
    c3 = client.post(f"/api/owner/orders/{oid}/reject", headers=owner)
    assert c3.status_code == 200
    assert _product_stock(pid) == 10

    # Cancelled order cannot return to production / confirmed / pending
    for bad in ("Pending", "Confirmed", "In Production", "Ready for Dispatch", "Delivered"):
        r = client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": bad})
        assert r.status_code == 400, f"Cancelled -> {bad} should be blocked"
    assert client.post(f"/api/owner/orders/{oid}/accept", headers=owner).status_code == 400

    # Order 2: Delivered is terminal (cannot reopen or cancel via status patch or delete)
    chk2 = _place_cod_order(cust, pid, qty=1)
    oid2 = chk2["orders"][0]["id"]
    for st in ("Confirmed", "In Production", "Ready for Dispatch", "Assigned to Delivery", "Out for Delivery", "Delivered"):
        assert client.patch(f"/api/owner/orders/{oid2}/status", headers=owner, json={"status": st}).status_code == 200
    for bad in ("Pending", "In Production", "Ready for Dispatch", "Cancelled"):
        assert client.patch(f"/api/owner/orders/{oid2}/status", headers=owner, json={"status": bad}).status_code == 400
    assert client.delete(f"/api/owner/orders/{oid2}", headers=owner).status_code == 400


def test_order_delete_archives_safely_without_removing_records():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    pid = _create_isolated_product(stock=8)
    chk = _place_cod_order(cust, pid, qty=2)
    oid = chk["orders"][0]["id"]
    pay_ref = chk["payment"]["checkout_ref"]
    assert _product_stock(pid) == 6

    d1 = client.delete(f"/api/owner/orders/{oid}", headers=owner)
    assert d1.status_code == 200
    body = d1.json()
    assert body["archived"] is True and body["deleted"] is False
    assert body["status"] == "Cancelled"
    assert body["stock_restored"] is True
    assert _product_stock(pid) == 8

    # Record and payment still exist in DB
    db = SessionLocal()
    try:
        assert db.query(Order).filter(Order.id == oid).first() is not None
        assert db.query(Payment).filter(Payment.checkout_ref == pay_ref).first() is not None
    finally:
        db.close()

    # Repeated DELETE is idempotent and does not double-restore stock
    d2 = client.delete(f"/api/owner/orders/{oid}", headers=owner)
    assert d2.status_code == 200
    assert _product_stock(pid) == 8


def test_delivery_lifecycle_ownership_and_explicit_cod_collection():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")
    cust = _headers("asawari@gmail.com", "customer123")
    p1_id, p1_hdr = _ensure_partner(f"p54.r1.{uuid.uuid4().hex[:5]}@example.com", "Rider One")
    _, p2_hdr = _ensure_partner(f"p54.r2.{uuid.uuid4().hex[:5]}@example.com", "Rider Two")

    pid = _create_isolated_product(stock=10)
    chk = _place_cod_order(cust, pid, qty=1)
    oid = chk["orders"][0]["id"]
    pay_ref = chk["payment"]["checkout_ref"]

    assert client.patch(f"/api/owner/orders/{oid}/status", headers=owner, json={"status": "Ready for Dispatch"}).status_code == 200
    assign = client.post("/api/owner/orders/{}/assign-delivery".format(oid), headers=owner, json={"partner_id": p1_id})
    assert assign.status_code == 200, assign.text

    db = SessionLocal()
    try:
        did = db.query(DeliveryItem).filter(DeliveryItem.order_id == oid).first().id
    finally:
        db.close()

    # Unassigned partner cannot update or confirm COD
    assert client.patch(f"/api/delivery/{did}/status", headers=p2_hdr, json={"status": "Accepted"}).status_code == 403
    assert client.post(f"/api/delivery/{did}/confirm-cod", headers=p2_hdr).status_code == 403

    # Arbitrary jumps & direct Rejected via status PATCH must fail
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Out for Delivery"}).status_code == 400
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Delivered"}).status_code == 400
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Rejected"}).status_code == 400

    # Valid progression: Assigned -> Accepted -> Picked Up -> Out for Delivery -> Delivered (NO cod_collected!)
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Accepted"}).status_code == 200
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Picked Up"}).status_code == 200
    # Cannot reject after pickup
    assert client.post(f"/api/delivery/{did}/reject", headers=p1_hdr, json={"reason": "late"}).status_code == 400
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Out for Delivery"}).status_code == 200

    done = client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Delivered"})
    assert done.status_code == 200
    # COD MUST NOT be silently marked collected/Paid just because Delivered!
    assert done.json()["cod_collected"] is False
    assert done.json()["payment_status"] == "COD"

    # Duplicate Delivered completion must fail
    assert client.patch(f"/api/delivery/{did}/status", headers=p1_hdr, json={"status": "Delivered"}).status_code == 400
    assert client.post(f"/api/delivery/{did}/reject", headers=p1_hdr, json={"reason": "too late"}).status_code == 400

    db = SessionLocal()
    try:
        assert db.query(Order).filter(Order.id == oid).first().payment_status == "COD"
        assert db.query(Payment).filter(Payment.checkout_ref == pay_ref).first().status == "COD_Pending"
    finally:
        db.close()

    # Explicit COD confirmation records Paid once and preserves paid_at on repeat
    c_ok = client.post(f"/api/delivery/{did}/confirm-cod", headers=p1_hdr)
    assert c_ok.status_code == 200
    assert c_ok.json()["payment_status"] == "Paid"
    assert c_ok.json()["already_collected"] is False

    db = SessionLocal()
    try:
        p_row = db.query(Payment).filter(Payment.checkout_ref == pay_ref).first()
        first_paid_at = p_row.paid_at
        assert p_row.status == "Paid" and p_row.verified_via == "cod_collected"
    finally:
        db.close()

    c_dup = client.post(f"/api/delivery/{did}/confirm-cod", headers=p1_hdr)
    assert c_dup.status_code == 200
    assert c_dup.json()["already_collected"] is True
    db = SessionLocal()
    try:
        assert db.query(Payment).filter(Payment.checkout_ref == pay_ref).first().paid_at == first_paid_at
    finally:
        db.close()


def test_secret_key_validation_fails_closed_without_leaking_value():
    for env_name in ("staging", "production"):
        for bad_secret in ("", _DEFAULT_SECRET_KEY, "too-short-secret-1234", "a" * 40, "changeme"):
            cfg = Settings(ENVIRONMENT=env_name, SECRET_KEY=bad_secret, DATABASE_URL="postgresql://u:p@h/sanand_staging")
            with pytest.raises(RuntimeError) as exc_info:
                validate_runtime_security(cfg)
            msg = str(exc_info.value)
            if bad_secret:
                assert bad_secret not in msg

        good = Settings(
            ENVIRONMENT=env_name,
            SECRET_KEY="X9v!2mK8qL4pR7tW3yB6nC5zD1fG0hJ2",
            DATABASE_URL="postgresql://u:p@h/sanand_staging",
        )
        validate_runtime_security(good)

    # Local dev remains functional with default secret
    dev_cfg = Settings(ENVIRONMENT="development", SECRET_KEY=_DEFAULT_SECRET_KEY)
    validate_runtime_security(dev_cfg)


def test_product_and_inventory_validation():
    owner = _headers("bhanudas@artisanos.com", "bhanudas123")

    # Invalid prices / stock / names rejected with 422
    assert client.post("/api/owner/products", headers=owner, json={"name": "Bad Price", "price": 0, "stock": 5}).status_code == 422
    assert client.post("/api/owner/products", headers=owner, json={"name": "Neg Price", "price": -100, "stock": 5}).status_code == 422
    assert client.post("/api/owner/products", headers=owner, json={"name": "Neg Stock", "price": 999, "stock": -1}).status_code == 422
    assert client.post("/api/owner/products", headers=owner, json={"name": "Bad MRP", "price": 999, "mrp": 0, "stock": 1}).status_code == 422
    assert client.post("/api/owner/products", headers=owner, json={"name": "A", "price": 999, "stock": 1}).status_code == 422

    # Valid product with stock=0 succeeds
    ok = client.post("/api/owner/products", headers=owner, json={"name": "Zero Stock Valid", "price": 999, "stock": 0})
    assert ok.status_code == 200, ok.text
    pid = ok.json()["id"]

    # Invalid updates rejected
    assert client.put(f"/api/owner/products/{pid}", headers=owner, json={"price": 0}).status_code == 422
    assert client.put(f"/api/owner/products/{pid}", headers=owner, json={"stock": -5}).status_code == 422
    assert client.put(f"/api/owner/products/{pid}", headers=owner, json={"stock": 4}).status_code == 200

    # Negative inventory values rejected
    assert client.post("/api/owner/inventory", headers=owner, json={"name": "Neg Hide", "quantity": -1, "min_stock": 5}).status_code == 422
    assert client.post("/api/owner/inventory", headers=owner, json={"name": "Neg Min", "quantity": 5, "min_stock": -2}).status_code == 422


def test_auth_rate_limit_blocks_spoofed_xff_and_uses_rightmost_hop(monkeypatch):
    # Clear only inside this isolated test
    with auth_routes._RATE_LOCK:
        auth_routes._ATTEMPTS.clear()

    def _mk_req(client_host: str, xff: str) -> Request:
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/login",
            "headers": [(b"x-forwarded-for", xff.encode("latin-1"))] if xff else [],
            "client": (client_host, 12345),
        }
        return Request(scope)

    # Default TRUST_PROXY_HEADERS=False ignores spoofed X-Forwarded-For
    monkeypatch.setattr(auth_routes.settings, "TRUST_PROXY_HEADERS", False)
    assert auth_routes._client_ip(_mk_req("10.0.0.5", "1.2.3.4, 5.6.7.8")) == "10.0.0.5"

    # When TRUST_PROXY_HEADERS=True AND peer is in TRUSTED_PROXY_IPS, take first untrusted hop from right
    monkeypatch.setattr(auth_routes.settings, "TRUST_PROXY_HEADERS", True)
    monkeypatch.setattr(auth_routes.settings, "TRUSTED_PROXY_IPS", "10.0.0.0/8")
    assert auth_routes._client_ip(_mk_req("10.0.0.5", "9.9.9.9, 203.0.113.7")) == "203.0.113.7"

    # Rotating spoofed X-Forwarded-For cannot bypass per-account limit (20 attempts)
    email = f"throttle.{uuid.uuid4().hex[:6]}@example.com"
    statuses = []
    for i in range(22):
        r = client.post(
            "/api/auth/login",
            headers={"X-Forwarded-For": f"198.51.100.{i + 1}"},
            json={"email": email, "password": "wrong-password"},
        )
        statuses.append(r.status_code)
    assert 429 in statuses, f"Expected HTTP 429 from account throttling, got {statuses}"
