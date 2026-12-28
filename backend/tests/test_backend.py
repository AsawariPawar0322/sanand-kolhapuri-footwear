import pytest
from fastapi.testclient import TestClient
from backend.app.main import app

client = TestClient(app)

def test_healthcheck():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"

def test_login_owner():
    response = client.post("/api/auth/login", json={
        "email": "bhanudas@artisanos.com",
        "password": "bhanudas123"
    })
    assert response.status_code == 200
    data = response.json()
    assert "access_token" in data
    assert data["user"]["role"] == "OWNER"
    assert data["user"]["name"] == "Bhanudas"

def test_login_customer():
    response = client.post("/api/auth/login", json={
        "email": "asawari@gmail.com",
        "password": "customer123"
    })
    assert response.status_code == 200
    data = response.json()
    assert "access_token" in data
    assert data["user"]["role"] == "CUSTOMER"

def test_login_delivery_man():
    response = client.post("/api/auth/login", json={
        "email": "ravi.delivery@artisanos.com",
        "password": "delivery123"
    })
    assert response.status_code == 200
    data = response.json()
    assert "access_token" in data
    assert data["user"]["role"] == "DELIVERY_MAN"

def test_invalid_login():
    response = client.post("/api/auth/login", json={
        "email": "bhanudas@artisanos.com",
        "password": "wrongpassword"
    })
    assert response.status_code == 401
    assert "Invalid email or password" in response.json()["detail"]

def test_role_authorization_customer_cannot_access_owner():
    # Login as Customer
    cust_res = client.post("/api/auth/login", json={
        "email": "asawari@gmail.com",
        "password": "customer123"
    })
    cust_token = cust_res.json()["access_token"]
    headers = {"Authorization": f"Bearer {cust_token}"}

    # Try to access Owner Dashboard
    resp = client.get("/api/owner/dashboard", headers=headers)
    assert resp.status_code == 403
    assert "Access forbidden" in resp.json()["detail"]

    # Try to access Owner Inventory
    resp_inv = client.get("/api/owner/inventory", headers=headers)
    assert resp_inv.status_code == 403

def test_role_authorization_delivery_cannot_access_owner():
    # Login as Delivery
    deliv_res = client.post("/api/auth/login", json={
        "email": "ravi.delivery@artisanos.com",
        "password": "delivery123"
    })
    deliv_token = deliv_res.json()["access_token"]
    headers = {"Authorization": f"Bearer {deliv_token}"}

    # Try to access Owner Orders
    resp = client.get("/api/owner/orders", headers=headers)
    assert resp.status_code == 403

def test_resource_level_authorization_orders():
    # Customer Asawari login
    asawari_res = client.post("/api/auth/login", json={
        "email": "asawari@gmail.com",
        "password": "customer123"
    })
    asawari_token = asawari_res.json()["access_token"]

    # Customer Arya login
    arya_res = client.post("/api/auth/login", json={
        "email": "arya@gmail.com",
        "password": "customer123"
    })
    arya_token = arya_res.json()["access_token"]

    # Get Arya's orders
    arya_orders = client.get("/api/customer/my-orders", headers={"Authorization": f"Bearer {arya_token}"}).json()
    assert len(arya_orders) > 0
    arya_order_id = arya_orders[0]["id"]

    # Asawari tries to directly access Arya's order ID
    forbidden_resp = client.get(f"/api/customer/orders/{arya_order_id}", headers={"Authorization": f"Bearer {asawari_token}"})
    assert forbidden_resp.status_code == 403
    assert "another customer's order" in forbidden_resp.json()["detail"]

def test_ai_assistant_live_data():
    owner_res = client.post("/api/auth/login", json={
        "email": "bhanudas@artisanos.com",
        "password": "bhanudas123"
    })
    owner_token = owner_res.json()["access_token"]
    headers = {"Authorization": f"Bearer {owner_token}"}

    # Query AI Assistant
    ai_resp = client.post("/api/ai/assistant", json={"question": "How many orders are pending?"}, headers=headers)
    assert ai_resp.status_code == 200
    answer = ai_resp.json()["answer"]
    assert "pending" in answer.lower()
    assert "bhanudas" in answer.lower()

if __name__ == "__main__":
    test_healthcheck()
    test_login_owner()
    test_login_customer()
    test_login_delivery_man()
    test_invalid_login()
    test_role_authorization_customer_cannot_access_owner()
    test_role_authorization_delivery_cannot_access_owner()
    test_resource_level_authorization_orders()
    test_ai_assistant_live_data()
    print("ALL 9 SECURITY, AUTHENTICATION & AI BACKEND TESTS PASSED!")
