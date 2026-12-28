"""
Comprehensive Verification Test for ArtisanOS Order Flow:
1. Customer order creation and DB persistence.
2. Order appears in Customer Order History.
3. Order appears identically in Bhanudas (Owner) Order Stream.
4. Second order creation with different products gets a new unique ID without reusing old order data.
5. Authorization checks: customer cannot access another customer's order.
6. Relogin and refresh persistence verification.
"""
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.database import SessionLocal
from backend.app.models import Order

client = TestClient(app)

def test_full_order_flow_and_persistence():
    print("\n=======================================================")
    print("STARTING ARTISANOS ORDER PERSISTENCE & SYNC VERIFICATION")
    print("=======================================================")

    # -----------------------------------------------------------------
    # SCENARIO 1: Customer (Asawari) places First Order
    # -----------------------------------------------------------------
    print("\n--- TEST 1: Customer logs in & places Order 1 ---")
    cust_res = client.post("/api/auth/login", json={"email": "asawari@gmail.com", "password": "customer123"})
    assert cust_res.status_code == 200, f"Customer login failed: {cust_res.text}"
    cust_token = cust_res.json()["access_token"]
    cust_headers = {"Authorization": f"Bearer {cust_token}"}
    customer_user = cust_res.json()["user"]
    print(f"Logged in as Customer: {customer_user['name']} (ID: {customer_user['id']})")

    # Get product: Classic Kolhapuri Chappal
    prods = client.get("/api/customer/products", headers=cust_headers).json()
    classic_prod = next((p for p in prods if "Classic" in p["name"]), prods[0])

    order1_payload = {
        "product_id": classic_prod["id"],
        "product_name": classic_prod["name"],
        "size": "8",
        "quantity": 2,
        "unit_price": classic_prod["price"],
        "delivery_address": "Flat 402, Rajwada Residency, Shivaji Park, Kolhapur",
        "customer_phone": "+91 98765 43210"
    }

    create1_res = client.post("/api/customer/orders", json=order1_payload, headers=cust_headers)
    assert create1_res.status_code == 200, f"Order 1 creation failed: {create1_res.text}"
    order1 = create1_res.json()
    order1_id = order1["id"]
    order1_num = order1["order_number"]
    assert order1["status"] == "Pending"
    assert order1["customer_id"] == customer_user["id"]
    assert order1["customer_name"] == customer_user["name"]
    assert order1["quantity"] == 2
    assert order1["size"] == "8"
    assert order1["total_amount"] == classic_prod["price"] * 2
    print(f"[PASSED] Order 1 Created: ID={order1_id}, Number={order1_num}, Status={order1['status']}, Total=Rs.{order1['total_amount']}")

    # -----------------------------------------------------------------
    # SCENARIO 2: Customer Order History Verification (simulating refresh)
    # -----------------------------------------------------------------
    print("\n--- TEST 2: Customer Order History contains Order 1 ---")
    my_orders_res = client.get("/api/customer/my-orders", headers=cust_headers)
    assert my_orders_res.status_code == 200
    my_orders = my_orders_res.json()
    found_order1 = next((o for o in my_orders if o["order_number"] == order1_num), None)
    assert found_order1 is not None, f"Order {order1_num} not found in customer order history!"
    assert found_order1["product_name"] == classic_prod["name"]
    assert found_order1["size"] == "8"
    assert found_order1["quantity"] == 2
    assert found_order1["status"] == "Pending"
    print(f"[PASSED] Customer History verified: {order1_num} correctly retrieved from database")

    # -----------------------------------------------------------------
    # SCENARIO 3: Simulated Relogin
    # -----------------------------------------------------------------
    print("\n--- TEST 3: Relogin customer & verify persistence ---")
    cust_res2 = client.post("/api/auth/login", json={"email": "asawari@gmail.com", "password": "customer123"})
    cust_token2 = cust_res2.json()["access_token"]
    my_orders_res2 = client.get("/api/customer/my-orders", headers={"Authorization": f"Bearer {cust_token2}"})
    assert my_orders_res2.status_code == 200
    found_after_relogin = next((o for o in my_orders_res2.json() if o["order_number"] == order1_num), None)
    assert found_after_relogin is not None, "Order disappeared after relogin!"
    print(f"[PASSED] Order {order1_num} persists across relogin/reauthentication")

    # -----------------------------------------------------------------
    # SCENARIO 4: Owner Bhanudas Visibility
    # -----------------------------------------------------------------
    print("\n--- TEST 4: Owner (Bhanudas) sees the exact same order in Order Stream ---")
    owner_res = client.post("/api/auth/login", json={"email": "bhanudas@artisanos.com", "password": "bhanudas123"})
    assert owner_res.status_code == 200
    owner_token = owner_res.json()["access_token"]
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    owner_orders_res = client.get("/api/owner/orders", headers=owner_headers)
    assert owner_orders_res.status_code == 200
    owner_orders = owner_orders_res.json()
    owner_found1 = next((o for o in owner_orders if o["order_number"] == order1_num), None)
    assert owner_found1 is not None, f"Owner cannot see order {order1_num} in owner orders list!"

    # Verify identical data
    assert owner_found1["id"] == order1["id"]
    assert owner_found1["customer_name"] == order1["customer_name"]
    assert owner_found1["product_name"] == order1["product_name"]
    assert owner_found1["size"] == order1["size"]
    assert owner_found1["quantity"] == order1["quantity"]
    assert owner_found1["total_amount"] == order1["total_amount"]
    assert owner_found1["status"] == "Pending"
    print(f"[PASSED] Owner Bhanudas sees identical Order #{order1_num} for customer {owner_found1['customer_name']} (Rs.{owner_found1['total_amount']})")

    # Also verify Owner Dashboard Pending Orders list includes it
    owner_dash = client.get("/api/owner/dashboard", headers=owner_headers).json()
    dash_found = next((o for o in owner_dash["pending_review_orders"] if o["order_number"] == order1_num), None)
    assert dash_found is not None, f"Order {order1_num} missing from owner dashboard pending review queue"
    print(f"[PASSED] Order #{order1_num} present on Owner Dashboard Pending Review queue")

    # -----------------------------------------------------------------
    # SCENARIO 5: Create Second Order with Different Products (Order 1 ≠ Order 2)
    # -----------------------------------------------------------------
    print("\n--- TEST 5: Customer places Order 2 (Different Products, New Unique ID) ---")
    # Choose different product
    bota_prod = next((p for p in prods if "Bota" in p["name"]), prods[1])

    order2_payload = {
        "product_id": bota_prod["id"],
        "product_name": bota_prod["name"],
        "size": "10",
        "quantity": 3,
        "unit_price": bota_prod["price"],
        "delivery_address": "Plot 15, Near Rankala Lake, Kolhapur",
        "customer_phone": "+91 98765 43210"
    }

    create2_res = client.post("/api/customer/orders", json=order2_payload, headers=cust_headers)
    assert create2_res.status_code == 200, f"Order 2 creation failed: {create2_res.text}"
    order2 = create2_res.json()
    order2_id = order2["id"]
    order2_num = order2["order_number"]

    # Verify Order 1 != Order 2
    assert order1_id != order2_id, "Order IDs must be distinct!"
    assert order1_num != order2_num, "Order numbers must be distinct!"
    assert order2["product_name"] == bota_prod["name"]
    assert order2["size"] == "10"
    assert order2["quantity"] == 3
    assert order2["total_amount"] == bota_prod["price"] * 3
    assert order2["delivery_address"] == "Plot 15, Near Rankala Lake, Kolhapur"
    print(f"[PASSED] Order 2 Created: ID={order2_id}, Number={order2_num}, Size={order2['size']}, Qty={order2['quantity']}, Total=Rs.{order2['total_amount']}")
    print(f"[PASSED] Verified: Order 1 ({order1_num}) != Order 2 ({order2_num}). No old order data reused!")

    # Verify BOTH appear in Customer History
    my_orders_both = client.get("/api/customer/my-orders", headers=cust_headers).json()
    nums_cust = [o["order_number"] for o in my_orders_both]
    assert order1_num in nums_cust and order2_num in nums_cust
    print(f"[PASSED] Both orders appear in Customer History: {order2_num}, {order1_num}")

    # Verify BOTH appear in Owner Orders
    owner_orders_both = client.get("/api/owner/orders", headers=owner_headers).json()
    nums_owner = [o["order_number"] for o in owner_orders_both]
    assert order1_num in nums_owner and order2_num in nums_owner
    print(f"[PASSED] Both orders appear in Owner Bhanudas's Orders: {order2_num}, {order1_num}")

    # -----------------------------------------------------------------
    # SCENARIO 6: Status Transitions & Shared State Synchronization
    # -----------------------------------------------------------------
    print("\n--- TEST 6: Owner updates status -> Customer sees identical updated status ---")
    # Owner confirms & accepts Order 1
    accept_res = client.post(f"/api/owner/orders/{order1_id}/accept", headers=owner_headers)
    assert accept_res.status_code == 200
    assert accept_res.json()["status"] == "In Production"
    print(f"[PASSED] Owner accepted {order1_num} -> Status: In Production")

    # Customer checks live tracking
    track_res = client.get(f"/api/customer/track/{order1_num}", headers=cust_headers)
    assert track_res.status_code == 200
    assert track_res.json()["current_status"] == "In Production"
    print(f"[PASSED] Customer sees identical status for {order1_num}: 'In Production'")

    # -----------------------------------------------------------------
    # SCENARIO 7: Centralized /orders Endpoints & Authorization
    # -----------------------------------------------------------------
    print("\n--- TEST 7: Centralized /orders endpoints & Resource-Level Authorization ---")
    # GET /api/orders as Customer -> returns only their orders
    cust_orders_central = client.get("/api/orders", headers=cust_headers).json()
    assert all(o["customer_id"] == customer_user["id"] for o in cust_orders_central)
    print(f"[PASSED] GET /api/orders for Customer returns ONLY their own {len(cust_orders_central)} orders")

    # Another customer (Arya) tries to view Asawari's order
    arya_login = client.post("/api/auth/login", json={"email": "arya@gmail.com", "password": "customer123"}).json()
    arya_headers = {"Authorization": f"Bearer {arya_login['access_token']}"}

    forbidden_res = client.get(f"/api/orders/{order1_id}", headers=arya_headers)
    assert forbidden_res.status_code == 403
    print(f"[PASSED] Unauthorized customer receives 403 Forbidden when accessing another's order")

    # Direct database verification
    db = SessionLocal()
    try:
        db_order = db.query(Order).filter(Order.order_number == order1_num).first()
        assert db_order is not None
        assert db_order.customer_id == customer_user["id"]
        assert db_order.status == "In Production"
        print(f"[PASSED] Database record verified directly via SQLAlchemy session in artisanos.db")
    finally:
        db.close()

    print("\n=======================================================")
    print("ALL ORDER PERSISTENCE & SYNC VERIFICATION TESTS PASSED!")
    print("=======================================================")

if __name__ == "__main__":
    test_full_order_flow_and_persistence()
