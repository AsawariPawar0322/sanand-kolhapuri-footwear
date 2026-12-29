"""
Phase 3.5 — Order Integrity (Idempotency Across Every Order Creation Route, Concurrency),
Security Regression (Cross-Customer, Unassigned Delivery, Owner APIs, Price Tampering,
Password Redaction, Production Mode Sandbox Lock).
Runs against isolated temporary SQLite DB via conftest.py.
"""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import DeliveryItem, Order, Payment, Product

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


def test_p35_order_integrity_idempotency_and_concurrency():
    cust = _login("asawari@gmail.com", "customer123")
    owner = _login("bhanudas@artisanos.com", "bhanudas123")

    prods = client.get("/api/customer/products").json()
    classic = next(p for p in prods if "Classic" in p["name"])
    _set_stock(classic["id"], 20)

    # 1. COD duplicate submissions with same Idempotency-Key on /api/payments/create-order
    cod_hdr = {**cust, "Idempotency-Key": "p35-cod-dup-001"}
    cod_body = {
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 2, "price": 1.0}],
        "delivery_address": "Flat 402, Rajwada Residency", "area": "Shivaji Park",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
        "customer_phone": "9822012345", "payment_method": "COD",
    }
    r1 = client.post("/api/payments/create-order", headers=cod_hdr, json=cod_body)
    r2 = client.post("/api/payments/create-order", headers=cod_hdr, json=cod_body)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.json().get("idempotent_replay") is True
    assert r1.json()["orders"][0]["order_number"] == r2.json()["orders"][0]["order_number"]
    assert r1.json()["orders"][0]["unit_price"] == classic["price"]  # no price tampering
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 18

    # 2. Online payment duplicate submissions with same Idempotency-Key
    onl_hdr = {**cust, "Idempotency-Key": "p35-onl-dup-001"}
    onl_body = {**cod_body, "payment_method": "ONLINE"}
    o1 = client.post("/api/payments/create-order", headers=onl_hdr, json=onl_body)
    o2 = client.post("/api/payments/create-order", headers=onl_hdr, json=onl_body)
    assert o1.status_code == 200 and o2.status_code == 200
    assert o2.json().get("idempotent_replay") is True
    assert o1.json()["payment"]["checkout_ref"] == o2.json()["payment"]["checkout_ref"]
    assert o1.json()["orders"][0]["payment_status"] == "Pending"
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 16

    # Cancel failed online payment -> stock restored, never Paid
    cf = client.post("/api/payments/cancel", headers=cust, json={
        "checkout_ref": o1.json()["payment"]["checkout_ref"], "reason": "Payment declined"
    })
    assert cf.status_code == 200
    assert cf.json()["payment"]["status"] == "Failed"
    assert cf.json()["orders"][0]["payment_status"] == "Failed"
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 18

    # 3. Simultaneous checkout requests with SAME Idempotency-Key (only 1 order & 1 stock deduction)
    _set_stock(classic["id"], 10)
    def _post_same_key(_):
        c = TestClient(app)
        return c.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": "p35-race-same-001"}, json={
            **cod_body, "items": [{"product_id": classic["id"], "size": "8", "quantity": 2}],
        })

    with ThreadPoolExecutor(max_workers=4) as ex:
        res_same = list(ex.map(_post_same_key, range(4)))
    statuses_same = [r.status_code for r in res_same]
    assert all(s == 200 for s in statuses_same), f"Race statuses={statuses_same}, bodies={[r.text[:120] for r in res_same]}"
    order_nums = {r.json()["orders"][0]["order_number"] for r in res_same}
    assert len(order_nums) == 1, f"Duplicate orders created on same key race: {order_nums}"
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 8

    # 4. Simultaneous checkout requests with DIFFERENT keys competing for last 2 pairs (zero oversell!)
    _set_stock(classic["id"], 2)
    def _post_diff_key(i):
        c = TestClient(app)
        return c.post("/api/payments/create-order", headers={**cust, "Idempotency-Key": f"p35-race-diff-{i}"}, json={
            **cod_body, "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
        })

    with ThreadPoolExecutor(max_workers=5) as ex:
        res_diff = list(ex.map(_post_diff_key, range(5)))
    ok_count = sum(1 for r in res_diff if r.status_code == 200)
    fail_count = sum(1 for r in res_diff if r.status_code == 400)
    assert ok_count == 2 and fail_count == 3, f"Expected 2 ok / 3 oos, got statuses={[r.status_code for r in res_diff]}"
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 0

    # 5. Idempotency across /api/customer/orders, /api/orders, and /api/owner/orders
    _set_stock(classic["id"], 10)
    c_body = {
        "product_id": classic["id"], "size": "8", "quantity": 1, "unit_price": 1.0,
        "delivery_address": "Flat 402, Rajwada Residency, Kolhapur", "payment_method": "COD",
    }
    co1 = client.post("/api/customer/orders", headers={**cust, "Idempotency-Key": "p35-cust-route-1"}, json=c_body)
    co2 = client.post("/api/customer/orders", headers={**cust, "Idempotency-Key": "p35-cust-route-1"}, json=c_body)
    assert co1.status_code == 200 and co2.status_code == 200
    assert co1.json()["order_number"] == co2.json()["order_number"], "Duplicate created on /api/customer/orders retry!"
    assert co1.json()["unit_price"] == classic["price"]
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 9

    cent1 = client.post("/api/orders", headers={**cust, "Idempotency-Key": "p35-central-route-1"}, json=c_body)
    cent2 = client.post("/api/orders", headers={**cust, "Idempotency-Key": "p35-central-route-1"}, json=c_body)
    assert cent1.status_code == 200 and cent2.status_code == 200
    assert cent1.json()["order_number"] == cent2.json()["order_number"], "Duplicate created on /api/orders retry!"
    assert cent1.json()["unit_price"] == classic["price"]
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 8

    # Cancelling via PATCH /api/orders/{id}/status must restore stock exactly once
    canc = client.patch(f"/api/orders/{cent1.json()['id']}/status", headers=owner, json={"status": "Cancelled"})
    assert canc.status_code == 200
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 9

    own_body = {
        "customer_name": "Walk-In Guest", "customer_phone": "9822011223",
        "delivery_address": "Workshop Pickup", "product_id": classic["id"],
        "product_name": classic["name"], "size": "8", "quantity": 1, "unit_price": 1.0,
        "payment_method": "COD",
    }
    ow1 = client.post("/api/owner/orders", headers={**owner, "Idempotency-Key": "p35-owner-route-1"}, json=own_body)
    ow2 = client.post("/api/owner/orders", headers={**owner, "Idempotency-Key": "p35-owner-route-1"}, json=own_body)
    assert ow1.status_code == 200 and ow2.status_code == 200
    assert ow1.json()["order_number"] == ow2.json()["order_number"], "Duplicate created on /api/owner/orders retry!"
    assert ow1.json()["unit_price"] == classic["price"]
    assert client.get(f"/api/customer/products/{classic['id']}").json()["stock"] == 8


def test_p35_security_regressions():
    asawari = _login("asawari@gmail.com", "customer123")
    arya = _login("arya@gmail.com", "customer123")
    ravi = _login("ravi.delivery@artisanos.com", "delivery123")
    sachin = _login("sachin.delivery@artisanos.com", "delivery123")
    owner = _login("bhanudas@artisanos.com", "bhanudas123")

    # Customer A cannot access Customer B's order, receipt, track, cancel, central order, or payment
    arya_orders = client.get("/api/customer/my-orders", headers=arya).json()
    assert len(arya_orders) >= 1
    b_ord = arya_orders[0]
    assert client.get(f"/api/customer/orders/{b_ord['id']}", headers=asawari).status_code == 403
    assert client.get(f"/api/customer/orders/{b_ord['id']}/receipt", headers=asawari).status_code == 403
    assert client.get(f"/api/customer/track/{b_ord['order_number']}", headers=asawari).status_code == 403
    assert client.post(f"/api/customer/orders/{b_ord['id']}/cancel", headers=asawari).status_code == 403
    assert client.get(f"/api/orders/{b_ord['id']}", headers=asawari).status_code == 403

    # Delivery partner Sachin cannot access orders assigned to Ravi (or unassigned orders)
    ravi_delivs = client.get("/api/delivery/assigned-orders", headers=ravi).json()
    assert len(ravi_delivs) >= 1
    rd = ravi_delivs[0]
    assert client.get(f"/api/orders/{rd['order_id']}", headers=sachin).status_code == 403
    assert client.get(f"/api/customer/track/{rd['order_number']}", headers=sachin).status_code == 403
    assert client.get(f"/api/customer/orders/{rd['order_id']}/receipt", headers=sachin).status_code == 403
    assert client.patch(f"/api/delivery/{rd['id']}/status", headers=sachin, json={"status": "Delivered"}).status_code == 403
    assert client.post(f"/api/delivery/{rd['id']}/reject", headers=sachin, json={"reason": "hijack"}).status_code == 403
    sachin_ids = {d["id"] for d in client.get("/api/delivery/assigned-orders", headers=sachin).json()}
    assert rd["id"] not in sachin_ids

    # Customers cannot access owner APIs
    for path in (
        "/api/owner/dashboard", "/api/owner/orders", "/api/owner/products",
        "/api/owner/customers", "/api/owner/deliveries", "/api/owner/analytics",
        "/api/payments/all",
    ):
        assert client.get(path, headers=asawari).status_code == 403, f"Customer accessed {path}!"
    assert client.post("/api/ai/assistant", headers=asawari, json={"question": "revenue"}).status_code == 403

    # Passwords/secrets never echoed on 422 validation errors
    bad_dp = client.post("/api/owner/delivery-partners", headers=owner, json={
        "name": "Bad Rider", "email": "badrider@example.com", "password": "pw5"
    })
    assert bad_dp.status_code == 422 and "pw5" not in bad_dp.text

    # Production mode blocks demo-accounts and sandbox payment_mode EVEN if DEMO_MODE=True accidentally
    with patch.object(settings, "ENVIRONMENT", "production"), patch.object(settings, "DEMO_MODE", True), \
         patch.object(settings, "RAZORPAY_KEY_ID", ""), patch.object(settings, "RAZORPAY_KEY_SECRET", ""):
        assert client.get("/api/auth/demo-accounts").status_code == 404
        cfg = client.get("/api/config/public").json()
        assert cfg["demo_mode"] is False
        assert cfg["payment_mode"] == "disabled", f"Production allowed sandbox payment_mode={cfg['payment_mode']}"
