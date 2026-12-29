"""
Phase 3 — Multi-Product Cart, Different Sizes, Structured Address, Shipping Rules,
Order Confirmation & Password Consistency Tests.
Runs against isolated temporary SQLite DB via conftest.py.
"""
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import Product

client = TestClient(app)


def _login(email: str, password: str) -> dict:
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    assert "password" not in r.text.lower() or "hashed" not in r.text.lower()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_phase3_multi_product_sizes_address_and_confirmation():
    # Password consistency: < 8 chars rejected on register and password NOT echoed back
    bad_reg = client.post("/api/auth/register", json={
        "name": "Priya Deshmukh", "email": "priya.p3@example.com",
        "password": "seven77", "phone": "9822012345",
    })
    assert bad_reg.status_code == 422
    assert "seven77" not in bad_reg.text

    # Valid 8+ char password succeeds; password not exposed
    reg = client.post("/api/auth/register", json={
        "name": "Priya Deshmukh", "email": "priya.p3@example.com",
        "password": "ValidPassword8", "phone": "9822012345",
    })
    assert reg.status_code == 200, reg.text
    assert "ValidPassword8" not in reg.text
    assert "hashed_password" not in reg.text
    priya = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    # Password consistency: < 8 chars rejected on change-password and NOT echoed back
    bad_chg = client.post("/api/auth/change-password", headers=priya, json={
        "current_password": "ValidPassword8", "new_password": "tiny7",
    })
    assert bad_chg.status_code == 422
    assert "tiny7" not in bad_chg.text

    # Ensure deterministic stock in the isolated test DB regardless of earlier test order
    prods = client.get("/api/customer/products").json()
    classic = next(p for p in prods if "Classic" in p["name"])
    bota = next(p for p in prods if "Bota" in p["name"])
    db = SessionLocal()
    try:
        for pid in (classic["id"], bota["id"]):
            row = db.query(Product).filter(Product.id == pid).first()
            row.stock = 20
        db.commit()
    finally:
        db.close()

    # Password consistency: < 8 chars rejected on delivery partner creation schema too
    import pytest
    from pydantic import ValidationError
    from backend.app.schemas import DeliveryPartnerCreate
    with pytest.raises(ValidationError):
        DeliveryPartnerCreate(name="Short Pwd Rider", email="rider@example.com", password="seven77")

    # Invalid / missing PIN rejected
    for bad_pin in ("", "12345", "016001", "41600A"):
        rp = client.post("/api/payments/create-order", headers=priya, json={
            "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
            "delivery_address": "14 Shahupuri Lane", "area": "Shahupuri",
            "city": "Kolhapur", "state": "Maharashtra", "pincode": bad_pin,
            "customer_phone": "9822012345", "payment_method": "COD",
        })
        assert rp.status_code == 400, f"Expected 400 for pin={bad_pin!r}, got {rp.status_code}"

    # Invalid size rejected
    rs = client.post("/api/payments/create-order", headers=priya, json={
        "items": [{"product_id": classic["id"], "size": "15", "quantity": 1}],
        "delivery_address": "14 Shahupuri Lane", "area": "Shahupuri",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
        "customer_phone": "9822012345", "payment_method": "COD",
    })
    assert rs.status_code == 400

    # Multi-product cart with TWO DIFFERENT SIZES of Classic + one Bota + price manipulation ignored
    # Also test cumulative shipping calculation using env rule
    expected_subtotal = round(classic["price"] * 1 + classic["price"] * 2 + bota["price"] * 1, 2)
    with patch.object(settings, "STANDARD_SHIPPING_FEE", 120.0), patch.object(settings, "FREE_SHIPPING_THRESHOLD", 10000.0):
        res = client.post("/api/payments/create-order", headers={**priya, "Idempotency-Key": "p3-multi-001"}, json={
            "items": [
                {"product_id": classic["id"], "size": "7", "quantity": 1, "price": 1.0},
                {"product_id": classic["id"], "size": "9", "quantity": 2, "price": 1.0},
                {"product_id": bota["id"], "size": "8", "quantity": 1, "price": 1.0},
            ],
            "delivery_address": "Flat 402, Rajwada Residency",
            "landmark": "Rankala Lake",
            "area": "Shivaji Park",
            "city": "Kolhapur",
            "state": "Maharashtra",
            "pincode": "416001",
            "customer_phone": "9822012345",
            "payment_method": "COD",
        })
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["payment"]["subtotal"] == expected_subtotal
        assert data["payment"]["shipping_amount"] == 120.0
        assert data["payment"]["amount"] == round(expected_subtotal + 120.0, 2)
        assert len(data["orders"]) == 3
        for o in data["orders"]:
            assert "Rankala Lake" in o["delivery_address"]
            assert "Shivaji Park" in o["delivery_address"]
            assert "416001" in o["delivery_address"]
            assert o["created_at"] != ""
            assert o["payment_status"] == "COD"

        # Duplicate checkout replay returns identical order set
        replay = client.post("/api/payments/create-order", headers={**priya, "Idempotency-Key": "p3-multi-001"}, json={
            "items": [
                {"product_id": classic["id"], "size": "7", "quantity": 1},
                {"product_id": classic["id"], "size": "9", "quantity": 2},
                {"product_id": bota["id"], "size": "8", "quantity": 1},
            ],
            "delivery_address": "Flat 402, Rajwada Residency",
            "landmark": "Rankala Lake",
            "area": "Shivaji Park",
            "city": "Kolhapur",
            "state": "Maharashtra",
            "pincode": "416001",
            "customer_phone": "9822012345",
            "payment_method": "COD",
        })
        assert replay.status_code == 200 and replay.json().get("idempotent_replay") is True

    # Free-shipping threshold waives fee cleanly
    with patch.object(settings, "STANDARD_SHIPPING_FEE", 120.0), patch.object(settings, "FREE_SHIPPING_THRESHOLD", 500.0):
        free_res = client.post("/api/payments/create-order", headers={**priya, "Idempotency-Key": "p3-free-ship-001"}, json={
            "items": [{"product_id": classic["id"], "size": "8", "quantity": 1}],
            "delivery_address": "Flat 402, Rajwada Residency", "area": "Shivaji Park",
            "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
            "customer_phone": "9822012345", "payment_method": "COD",
        })
        assert free_res.status_code == 200
        assert free_res.json()["payment"]["shipping_amount"] == 0.0
        assert free_res.json()["payment"]["amount"] == classic["price"]

    # Inactive product cannot be purchased
    db = SessionLocal()
    try:
        inactive = Product(
            name="Archived Prototype Chappal", design="Proto", category="Men Classic",
            material="Leather", available_sizes="8", price=999.0, stock=5, is_active=False,
        )
        db.add(inactive)
        db.commit()
        db.refresh(inactive)
        inactive_id = inactive.id
    finally:
        db.close()

    r_inact = client.post("/api/payments/create-order", headers=priya, json={
        "items": [{"product_id": inactive_id, "size": "8", "quantity": 1}],
        "delivery_address": "14 Shahupuri Lane", "area": "Shahupuri",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
        "customer_phone": "9822012345", "payment_method": "COD",
    })
    assert r_inact.status_code == 404

    # Out-of-stock product rejected
    db = SessionLocal()
    try:
        oos = Product(
            name="Sold Out Edition Chappal", design="Limited", category="Men Classic",
            material="Leather", available_sizes="8", price=999.0, stock=0, is_active=True,
        )
        db.add(oos)
        db.commit()
        db.refresh(oos)
        oos_id = oos.id
    finally:
        db.close()

    r_oos = client.post("/api/payments/create-order", headers=priya, json={
        "items": [{"product_id": oos_id, "size": "8", "quantity": 1}],
        "delivery_address": "14 Shahupuri Lane", "area": "Shahupuri",
        "city": "Kolhapur", "state": "Maharashtra", "pincode": "416001",
        "customer_phone": "9822012345", "payment_method": "COD",
    })
    assert r_oos.status_code == 400

    # Logout / change-password / relogin persistence check
    chg = client.post("/api/auth/change-password", headers=priya, json={
        "current_password": "ValidPassword8", "new_password": "NewValidPassword9",
    })
    assert chg.status_code == 200
    priya2 = _login("priya.p3@example.com", "NewValidPassword9")
    hist = client.get("/api/customer/my-orders", headers=priya2).json()
    order_nums = {o["order_number"] for o in hist}
    for created in data["orders"]:
        assert created["order_number"] in order_nums
