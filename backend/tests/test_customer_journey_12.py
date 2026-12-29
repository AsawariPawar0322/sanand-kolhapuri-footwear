"""
Phase 12 — Complete 12-Step Customer Journey, Security & Payment Integrity Tests.
Runs against isolated temporary SQLite database via conftest.py.
"""
import hashlib
import hmac
import json
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.models import Payment, Product

client = TestClient(app)


def test_security_and_customer_journey_suite():
    # --- Security checks ---
    # 1. Legacy mock/test JS files are blocked publicly
    assert client.get("/test_orders.js").status_code == 404
    assert client.get("/script.js").status_code == 404

    # 2. Security headers & dynamic sitemap XML are active
    hp = client.get("/")
    assert hp.status_code == 200
    assert "Content-Security-Policy" in hp.headers
    assert hp.headers.get("X-Content-Type-Options") == "nosniff"
    sm = client.get("/sitemap.xml")
    assert sm.status_code == 200
    assert "application/xml" in sm.headers.get("content-type", "")
    assert "http" in sm.text and "product.html?id=1" in sm.text

    # 3. Password minimum aligned to 8 chars on registration
    weak_reg = client.post("/api/auth/register", json={
        "name": "Weak Test",
        "email": "weakpwd@example.com",
        "password": "short",
        "phone": "9876543210",
    })
    assert weak_reg.status_code == 422

    # --- TEST 1 & 3: New customer registers, logs in, browses product ---
    reg_res = client.post("/api/auth/register", json={
        "name": "Meera Kulkarni",
        "email": "meera.journey@example.com",
        "password": "StrongPassword123",
        "phone": "+91 98220 55443",
    })
    assert reg_res.status_code == 200, reg_res.text
    meera_token = reg_res.json()["access_token"]
    meera_headers = {"Authorization": f"Bearer {meera_token}"}

    # Relogin works with mixed-case email
    relogin = client.post("/api/auth/login", json={
        "email": "Meera.Journey@Example.com",
        "password": "StrongPassword123",
    })
    assert relogin.status_code == 200
    meera_headers = {"Authorization": f"Bearer {relogin.json()['access_token']}"}

    # Fetch live products
    prods = client.get("/api/customer/products").json()
    assert len(prods) >= 6
    classic = next(p for p in prods if "Classic" in p["name"])
    orig_stock = classic["stock"]

    # --- TEST 10: Invalid size & out-of-stock cannot be purchased ---
    bad_size = client.post("/api/payments/create-order", headers=meera_headers, json={
        "items": [{"product_id": classic["id"], "size": "99", "quantity": 1}],
        "delivery_address": "14 Shahupuri Lane",
        "city": "Kolhapur",
        "state": "Maharashtra",
        "pincode": "416001",
        "customer_phone": "9822055443",
        "payment_method": "COD",
    })
    assert bad_size.status_code == 400
    assert "size" in bad_size.json()["detail"].lower()

    bad_pin = client.post("/api/payments/create-order", headers=meera_headers, json={
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
        "delivery_address": "14 Shahupuri Lane",
        "city": "Kolhapur",
        "state": "Maharashtra",
        "pincode": "123",
        "customer_phone": "9822055443",
        "payment_method": "COD",
    })
    assert bad_pin.status_code == 400

    over_stock = client.post("/api/payments/create-order", headers=meera_headers, json={
        "items": [{"product_id": classic["id"], "size": "8", "quantity": orig_stock + 50}],
        "delivery_address": "14 Shahupuri Lane",
        "city": "Kolhapur",
        "state": "Maharashtra",
        "pincode": "416001",
        "customer_phone": "9822055443",
        "payment_method": "COD",
    })
    assert over_stock.status_code == 400

    # --- TEST 2, 4 & 5: Qty 2 checkout with idempotency key (duplicate retry prevented) ---
    idem_key = "chk_test_idempotency_001"
    checkout_payload = {
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 2}],
        "delivery_address": "14 Shahupuri Lane, Near Rankala",
        "city": "Kolhapur",
        "state": "Maharashtra",
        "pincode": "416001",
        "customer_phone": "9822055443",
        "customer_note": "Call before delivery",
        "payment_method": "COD",
        "idempotency_key": idem_key,
    }
    res1 = client.post("/api/payments/create-order", headers=meera_headers, json=checkout_payload)
    assert res1.status_code == 200, res1.text
    data1 = res1.json()
    assert data1["checkout_mode"] == "cod"
    assert data1["payment"]["status"] == "COD_Pending"
    assert data1["payment"]["amount"] == classic["price"] * 2
    order1 = data1["orders"][0]
    assert order1["payment_status"] == "COD"
    assert order1["total_amount"] == classic["price"] * 2
    assert "416001" in order1["delivery_address"] if "delivery_address" in order1 else True

    # Replay exact same idempotency key — MUST NOT duplicate order or deduct stock again
    res_replay = client.post("/api/payments/create-order", headers=meera_headers, json=checkout_payload)
    assert res_replay.status_code == 200
    assert res_replay.json().get("idempotent_replay") is True
    assert res_replay.json()["orders"][0]["order_number"] == order1["order_number"]

    after_cod_stock = client.get(f"/api/customer/products/{classic['id']}").json()["stock"]
    assert after_cod_stock == orig_stock - 2

    # --- Legacy bypass closed: /api/customer/orders never forges "Paid" ---
    legacy = client.post("/api/customer/orders", headers=meera_headers, json={
        "product_id": classic["id"],
        "size": "8",
        "quantity": 1,
        "delivery_address": "14 Shahupuri Lane, Kolhapur",
    })
    assert legacy.status_code == 200
    assert legacy.json()["payment_status"] != "Paid"
    legacy_id = legacy.json()["id"]

    # --- TEST 6 & 7: Refresh / relogin persistence ---
    relogin2 = client.post("/api/auth/login", json={
        "email": "meera.journey@example.com",
        "password": "StrongPassword123",
    })
    meera_headers2 = {"Authorization": f"Bearer {relogin2.json()['access_token']}"}
    my_orders = client.get("/api/customer/my-orders", headers=meera_headers2).json()
    assert any(o["order_number"] == order1["order_number"] for o in my_orders)

    # --- TEST 8: Owner sees exact same order; Owner reject restores stock ---
    owner_login = client.post("/api/auth/login", json={"email": "bhanudas@artisanos.com", "password": "bhanudas123"})
    owner_headers = {"Authorization": f"Bearer {owner_login.json()['access_token']}"}
    owner_orders = client.get("/api/owner/orders", headers=owner_headers).json()
    match_owner = next((o for o in owner_orders if o["order_number"] == order1["order_number"]), None)
    assert match_owner is not None
    assert match_owner["total_amount"] == order1["total_amount"]
    assert match_owner["payment_status"] == "COD"

    # Reject legacy order -> stock restored cleanly!
    stock_before_rej = client.get(f"/api/customer/products/{classic['id']}").json()["stock"]
    rej_res = client.post(f"/api/owner/orders/{legacy_id}/reject", headers=owner_headers)
    assert rej_res.status_code == 200
    stock_after_rej = client.get(f"/api/customer/products/{classic['id']}").json()["stock"]
    assert stock_after_rej == stock_before_rej + 1

    # --- TEST 9: Customer isolation — Asawari cannot access Meera's order or receipt ---
    asawari_login = client.post("/api/auth/login", json={"email": "asawari@gmail.com", "password": "customer123"})
    asawari_headers = {"Authorization": f"Bearer {asawari_login.json()['access_token']}"}
    assert client.get(f"/api/customer/orders/{order1['id']}", headers=asawari_headers).status_code == 403
    assert client.get(f"/api/customer/orders/{order1['id']}/receipt", headers=asawari_headers).status_code == 403
    assert client.get(f"/api/customer/track/{order1['order_number']}", headers=asawari_headers).status_code == 403

    # --- TEST 11: Failed / cancelled online payment does NOT create paid order & restores stock ---
    stock_before_online = client.get(f"/api/customer/products/{classic['id']}").json()["stock"]
    online_res = client.post("/api/payments/create-order", headers=meera_headers2, json={
        "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
        "delivery_address": "14 Shahupuri Lane",
        "city": "Kolhapur",
        "state": "Maharashtra",
        "pincode": "416001",
        "customer_phone": "9822055443",
        "payment_method": "ONLINE",
    })
    assert online_res.status_code == 200
    online_data = online_res.json()
    chk_ref = online_data["payment"]["checkout_ref"]
    assert online_data["orders"][0]["payment_status"] == "Pending"

    cancel_res = client.post("/api/payments/cancel", headers=meera_headers2, json={
        "checkout_ref": chk_ref,
        "reason": "Simulated failed payment",
    })
    assert cancel_res.status_code == 200
    assert cancel_res.json()["payment"]["status"] == "Failed"
    assert cancel_res.json()["orders"][0]["status"] == "Cancelled"
    assert cancel_res.json()["orders"][0]["payment_status"] == "Failed"

    stock_after_fail = client.get(f"/api/customer/products/{classic['id']}").json()["stock"]
    assert stock_after_fail == stock_before_online

    # Cannot verify a Failed payment as Paid later
    bad_verify = client.post("/api/payments/verify", headers=meera_headers2, json={
        "checkout_ref": chk_ref,
        "razorpay_order_id": online_data["razorpay_order_id"],
        "razorpay_payment_id": "pay_fake_attempt",
    })
    assert bad_verify.status_code == 400
