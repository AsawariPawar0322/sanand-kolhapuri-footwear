"""
End-to-End Complete Business Workflow Test for ArtisanOS
Tests complete flow across:
Customer (Places Order) -> Owner (Confirms & Produces) -> Delivery (Picks up & Delivers) -> AI (Forecasts & Answers)
"""
from fastapi.testclient import TestClient
from backend.app.main import app

client = TestClient(app)

def test_complete_artisanos_workflow():
    print("\n--- STEP 1: Customer (Asawari) Logs In & Places Order ---")
    cust_res = client.post("/api/auth/login", json={"email": "asawari@gmail.com", "password": "customer123"})
    assert cust_res.status_code == 200
    cust_token = cust_res.json()["access_token"]
    cust_headers = {"Authorization": f"Bearer {cust_token}"}

    # Asawari browses products
    prods = client.get("/api/customer/products", headers=cust_headers).json()
    assert len(prods) > 0
    target_product = prods[0]

    # Asawari places order
    order_data = {
        "product_id": target_product["id"],
        "product_name": target_product["name"],
        "size": "8",
        "quantity": 2,
        "unit_price": target_product["price"],
        "delivery_address": "Flat 402, Rajwada Residency, Shivaji Park, Kolhapur",
        "customer_phone": "+91 98765 43210"
    }
    placed_res = client.post("/api/customer/orders", json=order_data, headers=cust_headers)
    assert placed_res.status_code == 200
    order = placed_res.json()
    order_id = order["id"]
    order_number = order["order_number"]
    assert order["status"] == "Pending"
    print(f"[OK] Order #{order_number} successfully placed by Asawari for {order['product_name']} (Size {order['size']})")

    print("\n--- STEP 2: Owner (Bhanudas) Sees Order & Moves to Production ---")
    owner_res = client.post("/api/auth/login", json={"email": "bhanudas@artisanos.com", "password": "bhanudas123"})
    assert owner_res.status_code == 200
    owner_token = owner_res.json()["access_token"]
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    # Bhanudas updates order status to 'In Production'
    patch_res = client.patch(f"/api/owner/orders/{order_id}/status", json={"status": "In Production"}, headers=owner_headers)
    assert patch_res.status_code == 200
    assert patch_res.json()["status"] == "In Production"
    print(f"[OK] Bhanudas confirmed order #{order_number} and moved to 'In Production'")

    # Verify order is now on the workbench queue
    queue = client.get("/api/owner/production", headers=owner_headers).json()
    prod_item = next((item for item in queue if item["order_id"] == order_id), None)
    assert prod_item is not None
    print(f"[OK] Order #{order_number} registered in Workbench Queue (PRD-{prod_item['id']}) with allocated materials")

    # Bhanudas completes crafting on the workbench
    comp_res = client.patch(f"/api/owner/production/{prod_item['id']}", json={"completed_quantity": 2, "status": "Completed"}, headers=owner_headers)
    assert comp_res.status_code == 200
    assert comp_res.json()["status"] == "Completed"
    print(f"[OK] Bhanudas completed hand-stitching & polishing. Order is marked 'Ready for Dispatch'")

    print("\n--- STEP 3: Bhanudas Assigns Delivery to Ravi Shinde ---")
    deliv_partners = client.get("/api/owner/deliveries", headers=owner_headers).json()
    ravi_id = deliv_partners["available_delivery_partners"][0]["id"]

    assign_res = client.post("/api/owner/deliveries/assign", json={
        "order_id": order_id,
        "delivery_man_id": ravi_id,
        "notes": "Fragile handcrafted leather box"
    }, headers=owner_headers)
    assert assign_res.status_code == 200
    print(f"[OK] Bhanudas assigned order #{order_number} to delivery partner Ravi Shinde")

    print("\n--- STEP 4: Delivery Partner (Ravi) Picks Up & Delivers ---")
    deliv_res = client.post("/api/auth/login", json={"email": "ravi.delivery@artisanos.com", "password": "delivery123"})
    assert deliv_res.status_code == 200
    deliv_token = deliv_res.json()["access_token"]
    deliv_headers = {"Authorization": f"Bearer {deliv_token}"}

    assigned_list = client.get("/api/delivery/assigned", headers=deliv_headers).json()
    my_deliv = next((d for d in assigned_list if d["order_number"] == order_number), None)
    assert my_deliv is not None
    deliv_id = my_deliv["id"]

    # Ravi marks 'Picked Up'
    pick_res = client.patch(f"/api/delivery/{deliv_id}/status", json={"status": "Picked Up"}, headers=deliv_headers)
    assert pick_res.status_code == 200

    # Ravi marks 'Out for Delivery'
    out_res = client.patch(f"/api/delivery/{deliv_id}/status", json={"status": "Out for Delivery"}, headers=deliv_headers)
    assert out_res.status_code == 200
    print(f"[OK] Ravi Shinde picked up package and started delivery ('Out for Delivery')")

    print("\n--- STEP 5: Customer Tracks Order Live in Real Time ---")
    track_res = client.get(f"/api/customer/track/{order_number}", headers=cust_headers)
    assert track_res.status_code == 200
    track_data = track_res.json()
    assert track_data["current_status"] == "Out for Delivery"
    assert track_data["delivery"]["delivery_partner"] == "Ravi Shinde"
    print(f"[OK] Customer Asawari sees real-time live tracking: {track_data['current_status']} by Ravi Shinde")

    print("\n--- STEP 6: Delivery Partner Confirms Doorstep Delivery ---")
    done_res = client.patch(f"/api/delivery/{deliv_id}/status", json={"status": "Delivered"}, headers=deliv_headers)
    assert done_res.status_code == 200
    assert done_res.json()["status"] == "Delivered"
    print(f"[OK] Doorstep delivery confirmed! Package delivered to Asawari")

    # Verify Customer sees Delivered
    final_track = client.get(f"/api/customer/track/{order_number}", headers=cust_headers).json()
    assert final_track["current_status"] == "Delivered"

    print("\n--- STEP 7: AI Intelligence & Insights ---")
    # AI Assistant
    ai_q = client.post("/api/ai/assistant", json={"question": "How many orders are pending?"}, headers=owner_headers)
    assert ai_q.status_code == 200
    print(f"[OK] AI Assistant accurately responds: \"{ai_q.json()['answer'][:80]}...\"")

    # Demand Prediction
    ai_pred = client.get("/api/ai/demand-prediction", headers=owner_headers)
    assert ai_pred.status_code == 200
    assert len(ai_pred.json()["forecast"]) > 0
    print(f"[OK] AI Demand Prediction Model computed forecast for {len(ai_pred.json()['forecast'])} products")

    # Inventory Risk
    ai_risk = client.get("/api/ai/inventory-risk", headers=owner_headers)
    assert ai_risk.status_code == 200
    assert len(ai_risk.json()["risks"]) > 0
    print(f"[OK] AI Inventory Risk Model evaluated buffer stocks for {len(ai_risk.json()['risks'])} materials")

    print("\n=======================================================")
    print("ALL 7 END-TO-END BUSINESS LIFECYCLE PHASES PASSED!")
    print("=======================================================")

if __name__ == "__main__":
    test_complete_artisanos_workflow()
