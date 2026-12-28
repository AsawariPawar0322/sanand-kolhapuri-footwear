from fastapi.testclient import TestClient
from backend.app.main import app

client = TestClient(app)

def test_customer_order_acceptance_and_rejection():
    print("\n--- Test Customer Order Placement & Owner Accept/Reject Flow ---")
    
    # 1. Customer logs in
    cust_res = client.post("/api/auth/login", json={"email": "asawari@gmail.com", "password": "customer123"})
    assert cust_res.status_code == 200
    cust_token = cust_res.json()["access_token"]
    cust_headers = {"Authorization": f"Bearer {cust_token}"}

    # 2. Customer places Order 1 (To be Accepted)
    order1_data = {
        "product_name": "Traditional Leather Bota",
        "size": "9",
        "quantity": 1,
        "unit_price": 1499.0,
        "delivery_address": "Shivaji Park, Kolhapur"
    }
    res1 = client.post("/api/customer/orders", json=order1_data, headers=cust_headers)
    assert res1.status_code == 200
    order1 = res1.json()
    assert order1["status"] == "Pending"
    print(f"[OK] Customer placed Order #{order1['order_number']} (Status: Pending)")

    # 3. Customer places Order 2 (To be Rejected)
    order2_data = {
        "product_name": "Kapashi Antique Design",
        "size": "10",
        "quantity": 5,
        "unit_price": 1399.0,
        "delivery_address": "Kothrud, Pune"
    }
    res2 = client.post("/api/customer/orders", json=order2_data, headers=cust_headers)
    assert res2.status_code == 200
    order2 = res2.json()
    assert order2["status"] == "Pending"
    print(f"[OK] Customer placed Order #{order2['order_number']} (Status: Pending)")

    # 4. Owner Bhanudas logs in
    owner_res = client.post("/api/auth/login", json={"email": "bhanudas@artisanos.com", "password": "bhanudas123"})
    assert owner_res.status_code == 200
    owner_token = owner_res.json()["access_token"]
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    # 5. Bhanudas checks pending incoming orders
    pending_orders = client.get("/api/owner/orders?status_filter=Pending", headers=owner_headers).json()
    pending_ids = [o["id"] for o in pending_orders]
    assert order1["id"] in pending_ids
    assert order2["id"] in pending_ids
    print(f"[OK] Owner received {len(pending_orders)} pending customer orders in review queue")

    # 6. Bhanudas ACCEPTS Order 1
    accept_res = client.post(f"/api/owner/orders/{order1['id']}/accept", headers=owner_headers)
    assert accept_res.status_code == 200
    accepted_order = accept_res.json()
    assert accepted_order["status"] == "In Production"
    assert "Accepted by Bhanudas" in accepted_order["delivery_status"]
    print(f"[OK] Owner ACCEPTED Order #{order1['order_number']} -> Status moved to 'In Production'")

    # Verify workbench queue contains Order 1
    queue = client.get("/api/owner/production", headers=owner_headers).json()
    queue_order_ids = [item["order_id"] for item in queue]
    assert order1["id"] in queue_order_ids
    print(f"[OK] Order #{order1['order_number']} automatically added to Workbench crafting queue with raw materials allocated")

    # 7. Bhanudas REJECTS Order 2 (e.g. insufficient buffer hide or capacity)
    reject_res = client.post(f"/api/owner/orders/{order2['id']}/reject", headers=owner_headers)
    assert reject_res.status_code == 200
    rejected_order = reject_res.json()
    assert rejected_order["status"] == "Cancelled"
    assert "Rejected by Workshop" in rejected_order["delivery_status"]
    print(f"[OK] Owner REJECTED Order #{order2['order_number']} -> Status moved to 'Cancelled'")

    # 8. Customer tracks both orders
    track1 = client.get(f"/api/customer/track/{order1['order_number']}", headers=cust_headers).json()
    assert track1["current_status"] == "In Production"
    print(f"[OK] Customer sees live tracking for Order #{order1['order_number']}: 'In Production' (Accepted)")

    track2 = client.get(f"/api/customer/track/{order2['order_number']}", headers=cust_headers).json()
    assert track2["current_status"] == "Cancelled"
    print(f"[OK] Customer sees live tracking for Order #{order2['order_number']}: 'Cancelled' (Rejected)")

    print("\n=======================================================")
    print("CUSTOMER-PLACED ORDER RECEIPT, ACCEPT & REJECT FLOW PASSED!")
    print("=======================================================")

if __name__ == "__main__":
    test_customer_order_acceptance_and_rejection()
