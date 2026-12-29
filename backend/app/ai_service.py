import datetime
from sqlalchemy.orm import Session
import pandas as pd
import numpy as np
from sklearn.linear_model import LinearRegression

from .database import utcnow_naive
from .models import Order, InventoryItem, ProductionItem, Product

class ArtisanAIEngine:
    def __init__(self, db: Session):
        self.db = db

    # 1. Demand Prediction Engine
    def predict_demand(self) -> dict:
        orders = self.db.query(Order).filter(Order.status != "Cancelled").all()
        products = self.db.query(Product).all()

        if not orders:
            return {"forecast": [], "summary": "Insufficient order history to generate predictions."}

        data = []
        for o in orders:
            data.append({
                "product": o.product_name,
                "quantity": o.quantity,
                "created_at": o.created_at
            })

        df = pd.DataFrame(data)
        predictions = []

        for p in products:
            p_df = df[df["product"] == p.name]
            historical_sales = int(p_df["quantity"].sum()) if not p_df.empty else 0
            order_frequency = len(p_df)

            # Realistic ML regression or moving trend forecast
            if len(p_df) >= 3:
                # Group by day index
                p_df = p_df.copy()
                p_df["day"] = (p_df["created_at"] - p_df["created_at"].min()).dt.days
                daily = p_df.groupby("day")["quantity"].sum().reset_index()

                if len(daily) > 1:
                    X = daily[["day"]].values
                    y = daily["quantity"].values
                    model = LinearRegression()
                    model.fit(X, y)
                    next_day = np.array([[daily["day"].max() + 7]])
                    pred_qty = max(int(np.round(model.predict(next_day)[0] * 7)), 2)
                    trend = "Increasing" if model.coef_[0] > 0 else "Steady"
                else:
                    pred_qty = max(int(np.ceil(historical_sales * 1.25)), 2)
                    trend = "Increasing"
            else:
                pred_qty = max(historical_sales + 2, 3)
                trend = "Moderate Demand"

            confidence = min(88 + order_frequency * 2, 96)

            predictions.append({
                "product_name": p.name,
                "current_stock": p.stock,
                "past_orders_count": order_frequency,
                "historical_units_sold": historical_sales,
                "predicted_next_week_demand": int(pred_qty),
                "trend": trend,
                "confidence_score": f"{confidence}%",
                "recommendation": (
                    f"Consider crafting {max(pred_qty - p.stock, 0)} additional pairs. "
                    f"{'Stock is currently healthy.' if p.stock >= pred_qty else 'Shortage likely next week.'}"
                )
            })

        # Find top trending
        sorted_preds = sorted(predictions, key=lambda x: x["predicted_next_week_demand"], reverse=True)
        top_product = sorted_preds[0]["product_name"] if sorted_preds else "Classic Kolhapuri"

        return {
            "forecast": sorted_preds,
            "highlight": f"Demand for '{top_product}' is projected to be highest next week based on recent workshop orders."
        }

    # 2. Inventory Shortage Prediction
    def predict_inventory_risks(self) -> dict:
        inventory = self.db.query(InventoryItem).all()
        pending_orders = self.db.query(Order).filter(Order.status.in_(["Pending", "Confirmed", "In Production"])).all()

        # Calculate required raw materials for pending & in-production orders
        total_leather_needed = sum(o.quantity * 2.5 for o in pending_orders)
        total_soles_needed = sum(o.quantity for o in pending_orders)
        total_thread_needed = sum(o.quantity * 0.2 for o in pending_orders)

        risks = []
        for item in inventory:
            is_critical = False
            needed = 0.0
            
            if "Leather" in item.name:
                needed = total_leather_needed
            elif "Sole" in item.name:
                needed = total_soles_needed
            elif "Thread" in item.name:
                needed = total_thread_needed

            remaining_after_queue = round(item.quantity - needed, 1)

            if item.quantity <= 0:
                status_label = "OUT OF STOCK"
                action = f"Immediate restock of {item.name} required. Production halted for dependent designs."
                is_critical = True
            elif item.quantity <= item.min_stock:
                status_label = "LOW STOCK ALERT"
                action = f"Current stock ({item.quantity} {item.unit}) is below minimum threshold ({item.min_stock} {item.unit})."
                is_critical = True
            elif remaining_after_queue < item.min_stock:
                status_label = "PROJECTED SHORTAGE"
                action = f"Fulfilling all pending workshop orders will deplete stock to {remaining_after_queue} {item.unit}."
                is_critical = True
            else:
                status_label = "OPTIMAL"
                action = "Stock levels sufficient for active production queue."

            risks.append({
                "material_name": item.name,
                "current_stock": item.quantity,
                "unit": item.unit,
                "min_threshold": item.min_stock,
                "allocated_for_queue": needed,
                "projected_remaining": remaining_after_queue,
                "status": status_label,
                "is_critical": is_critical,
                "action_recommendation": action,
                "supplier": item.supplier
            })

        critical_count = sum(1 for r in risks if r["is_critical"])
        return {
            "risks": risks,
            "critical_count": critical_count,
            "summary": f"{critical_count} materials require Bhanudas's attention for restocking." if critical_count > 0 else "All workshop materials are at healthy operating levels."
        }

    # 3. Production Planning & Schedule Optimization
    def generate_production_plan(self) -> dict:
        pending_orders = self.db.query(Order).filter(Order.status.in_(["Pending", "Confirmed", "In Production"])).all()
        inventory = {i.name: i.quantity for i in self.db.query(InventoryItem).all()}

        if not pending_orders:
            return {"plan": [], "summary": "No pending orders requiring workbench scheduling."}

        plan = []
        now = utcnow_naive()

        for o in pending_orders:
            days_waiting = (now - o.created_at).total_seconds() / 86400.0
            
            # Check material availability
            leather_avail = inventory.get("Buff Leather Hide", 0) >= (o.quantity * 2.5)
            soles_avail = inventory.get("Hand-cut Leather Soles", 0) >= o.quantity
            materials_ready = leather_avail and soles_avail

            # Heuristic priority score: higher = craft first
            score = (days_waiting * 3.0) + (10.0 if materials_ready else 0.0) + (o.quantity * 1.5)

            urgency = "High Priority" if days_waiting > 1.5 or not materials_ready else "Normal Priority"

            plan.append({
                "order_id": o.id,
                "order_number": o.order_number,
                "customer_name": o.customer_name,
                "product_name": o.product_name,
                "size": o.size,
                "quantity": o.quantity,
                "current_status": o.status,
                "days_in_queue": round(days_waiting, 1),
                "materials_available": materials_ready,
                "priority_score": round(score, 1),
                "urgency": urgency,
                "recommended_action": (
                    "Begin hand-cutting and sole stitching immediately." if materials_ready else
                    "Procure leather/soles before starting crafting."
                )
            })

        # Sort by priority score descending
        plan.sort(key=lambda x: x["priority_score"], reverse=True)

        return {
            "plan": plan,
            "recommended_next_order": plan[0]["order_number"] if plan else None,
            "summary": f"Prioritized {len(plan)} active orders based on lead time, customer commitment, and workshop material availability."
        }

    # 4. Intelligent AI Assistant for Bhanudas
    def query_assistant(self, query: str) -> dict:
        q = query.lower().strip()

        orders = self.db.query(Order).all()
        pending = [o for o in orders if o.status == "Pending"]
        in_prod = [o for o in orders if o.status == "In Production"]
        completed = [o for o in orders if o.status in ["Completed", "Delivered"]]
        materials = self.db.query(InventoryItem).all()
        low_stock = [m for m in materials if m.quantity <= m.min_stock]
        active_deliv = self.db.query(Order).filter(Order.status.in_(["Assigned to Delivery", "Out for Delivery"])).all()

        # Question Intent Resolution
        if any(w in q for w in ["pending", "how many orders", "order status", "pending orders"]):
            msg = f"Namaste Bhanudas ji. You currently have {len(pending)} pending order(s) awaiting crafting."
            if pending:
                order_details = ", ".join([f"#{o.order_number} ({o.customer_name} - {o.product_name})" for o in pending])
                msg += f" These include: {order_details}."
            return {"answer": msg, "context": {"pending_count": len(pending)}}

        elif any(w in q for w in ["low stock", "material", "inventory", "leather", "shortage", "which material"]):
            if low_stock:
                items = [f"{m.name} ({m.quantity} {m.unit}, min {m.min_stock})" for m in low_stock]
                msg = f"Attention Bhanudas ji: {len(low_stock)} material(s) are below minimum safe stock: {', '.join(items)}. We recommend contacting your Kolhapur supplier today."
            else:
                msg = "Good news, Bhanudas ji! All raw materials in the workshop are currently above their minimum safety thresholds."
            return {"answer": msg, "context": {"low_stock_count": len(low_stock)}}

        elif any(w in q for w in ["produce", "craft first", "priority", "schedule", "workbench", "what to make"]):
            plan = self.generate_production_plan()
            if plan["plan"]:
                top = plan["plan"][0]
                msg = (
                    f"Based on pending wait times and leather availability, your highest priority order is "
                    f"#{top['order_number']} for {top['customer_name']} ({top['quantity']}x {top['product_name']}, Size {top['size']}). "
                    f"{top['recommended_action']}"
                )
            else:
                msg = "There are no pending orders on the workbench right now. All orders are completed or dispatched."
            return {"answer": msg, "context": {"recommended_order": plan.get("recommended_next_order")}}

        elif any(w in q for w in ["delivery", "deliveries", "dispatch", "courier", "ravi"]):
            msg = f"There are {len(active_deliv)} active deliveries out with your delivery partner."
            if active_deliv:
                details = ", ".join([f"#{o.order_number} to {o.customer_name} ({o.status})" for o in active_deliv])
                msg += f" Shipments: {details}."
            return {"answer": msg, "context": {"active_deliveries": len(active_deliv)}}

        elif any(w in q for w in ["revenue", "sales", "earnings", "income", "money"]):
            total_rev = sum(o.total_amount for o in orders if o.status != "Cancelled")
            msg = f"Your total workshop gross revenue across all recorded orders is ₹{total_rev:,.2f} from {len(orders)} customer orders."
            return {"answer": msg, "context": {"total_revenue": total_rev}}

        else:
            msg = (
                f"Namaste Bhanudas ji! I can help you with your workshop operations. "
                f"You have {len(pending)} pending orders, {len(in_prod)} in production, "
                f"and {len(low_stock)} materials needing restock. "
                f"Ask me questions like: 'How many orders are pending?', 'Which materials are low?', "
                f"'What should I produce first?', or 'What is our delivery status?'"
            )
            return {"answer": msg, "context": {"summary": True}}
