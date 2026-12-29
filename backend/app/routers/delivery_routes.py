from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from typing import List, Optional
import datetime

from ..database import get_db, utcnow_naive
from ..models import User, DeliveryItem, Order
from ..schemas import DeliveryStatusUpdate, DeliveryOut, DeliveryRejectRequest
from ..auth import require_roles, check_delivery_ownership
from ..delivery_service import reject_delivery_service

router = APIRouter(prefix="/delivery", tags=["Delivery Partner Portal"])

# --- 1. Delivery Dashboard ---
@router.get("/dashboard")
def get_delivery_dashboard(
    current_user: User = Depends(require_roles("DELIVERY_MAN")),
    db: Session = Depends(get_db)
):
    deliveries = db.query(DeliveryItem).filter(DeliveryItem.delivery_man_id == current_user.id).all()
    assigned = [d for d in deliveries if d.status == "Assigned"]
    picked_up = [d for d in deliveries if d.status in ["Accepted", "Picked Up"]]
    out_for_delivery = [d for d in deliveries if d.status == "Out for Delivery"]
    delivered = [d for d in deliveries if d.status == "Delivered"]

    return {
        "partner_name": current_user.name,
        "phone": current_user.phone,
        "service_areas": current_user.delivery_profile.service_areas if current_user.delivery_profile else "",
        "metrics": {
            "total_assigned": len(assigned),
            "picked_up": len(picked_up),
            "out_for_delivery": len(out_for_delivery),
            "delivered": len(delivered),
            "today_total": len(deliveries)
        },
        "active_deliveries": [
            {
                "id": d.id,
                "delivery_code": d.delivery_code,
                "order_id": d.order_id,
                "order_number": d.order.order_number if d.order else "",
                "product_name": d.order.product_name if d.order else "",
                "size": d.order.size if d.order else "",
                "quantity": d.order.quantity if d.order else 1,
                "customer_name": d.customer_name,
                "customer_phone": d.customer_phone,
                "delivery_address": d.delivery_address,
                "status": d.status,
                "payment_status": d.order.payment_status if d.order else "Paid",
                "total_amount": d.order.total_amount if d.order else 0.0,
                "notes": d.notes,
                "assigned_at": d.assigned_at.strftime("%d %b, %I:%M %p") if d.assigned_at else "—"
            }
            for d in deliveries if d.status not in ["Delivered", "Rejected"]
        ]
    }

# --- 2. Assigned Deliveries List ---
@router.get("/assigned-orders")
@router.get("/assigned")
def get_assigned_deliveries(
    current_user: User = Depends(require_roles("DELIVERY_MAN")),
    db: Session = Depends(get_db)
):
    # Strict resource scoping: Delivery personnel only see deliveries assigned to them
    deliveries = db.query(DeliveryItem).filter(
        DeliveryItem.delivery_man_id == current_user.id,
        DeliveryItem.status.in_(["Assigned", "Accepted", "Picked Up", "Out for Delivery"])
    ).order_by(DeliveryItem.assigned_at.desc()).all()

    return [
        {
            "id": d.id,
            "delivery_code": d.delivery_code,
            "order_id": d.order_id,
            "order_number": d.order.order_number if d.order else "",
            "product_name": d.order.product_name if d.order else "",
            "size": d.order.size if d.order else "",
            "quantity": d.order.quantity if d.order else 1,
            "customer_name": d.customer_name,
            "customer_phone": d.customer_phone,
            "delivery_address": d.delivery_address,
            "status": d.status,
            "payment_status": d.order.payment_status if d.order else "Paid",
            "total_amount": d.order.total_amount if d.order else 0.0,
            "notes": d.notes,
            "assigned_at": d.assigned_at.strftime("%d %b %Y, %I:%M %p") if d.assigned_at else "—"
        }
        for d in deliveries
    ]

# --- 3. Update Delivery Status (Workflow Synchronization) ---
@router.patch("/orders/{order_id}/status")
@router.patch("/{delivery_id}/status")
def update_delivery_status(
    delivery_id: Optional[int] = None,
    order_id: Optional[int] = None,
    status_in: DeliveryStatusUpdate = None,
    current_user: User = Depends(require_roles("DELIVERY_MAN")),
    db: Session = Depends(get_db)
):
    if order_id is not None:
        delivery = db.query(DeliveryItem).filter(DeliveryItem.order_id == order_id).first()
    else:
        delivery = db.query(DeliveryItem).filter(DeliveryItem.id == delivery_id).first()

    if not delivery:
        raise HTTPException(status_code=404, detail="Delivery record not found")

    # Resource-level authorization: ensure this delivery is assigned to current delivery partner
    check_delivery_ownership(delivery, current_user)

    valid_statuses = ["Assigned", "Accepted", "Picked Up", "Out for Delivery", "Delivered"]
    if status_in.status not in valid_statuses:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {', '.join(valid_statuses)}")

    delivery.status = status_in.status
    if status_in.notes:
        delivery.notes = status_in.notes

    # Synchronize timestamps and with Order
    if status_in.status == "Accepted":
        delivery.accepted_at = utcnow_naive()
        if delivery.order:
            delivery.order.delivery_status = f"Accepted by {current_user.name}"
    elif status_in.status == "Picked Up":
        delivery.picked_up_at = utcnow_naive()
        if delivery.order:
            delivery.order.status = "Assigned to Delivery"
            delivery.order.delivery_status = f"Picked Up from Workshop by {current_user.name}"
    elif status_in.status == "Out for Delivery":
        if delivery.order:
            delivery.order.status = "Out for Delivery"
            delivery.order.delivery_status = f"Out for Delivery by {current_user.name}"
    elif status_in.status == "Delivered":
        delivery.status = "Delivered"
        delivery.delivered_at = utcnow_naive()
        if delivery.order:
            delivery.order.status = "Delivered"
            delivery.order.delivery_status = "Delivered to Customer"

    db.commit()
    db.refresh(delivery)

    return {
        "message": f"Delivery #{delivery.delivery_code} updated to '{delivery.status}'",
        "delivery_code": delivery.delivery_code,
        "status": delivery.status,
        "order_status": delivery.order.status if delivery.order else ""
    }

# --- 4. Reject Delivery Assignment (Reassignment Workflow) ---
@router.post("/orders/{order_id}/reject")
@router.post("/{delivery_id}/reject")
def reject_delivery_endpoint(
    delivery_id: Optional[int] = None,
    order_id: Optional[int] = None,
    reject_in: DeliveryRejectRequest = DeliveryRejectRequest(),
    current_user: User = Depends(require_roles("DELIVERY_MAN")),
    db: Session = Depends(get_db)
):
    if order_id is not None:
        return reject_delivery_service(db, order_id, current_user, reject_in.reason, by_order_id=True)
    return reject_delivery_service(db, delivery_id, current_user, reject_in.reason, by_order_id=False)

# --- 4. Delivery History ---
@router.get("/history")
def get_delivery_history(
    current_user: User = Depends(require_roles("DELIVERY_MAN")),
    db: Session = Depends(get_db)
):
    deliveries = db.query(DeliveryItem).filter(
        DeliveryItem.delivery_man_id == current_user.id,
        DeliveryItem.status == "Delivered"
    ).order_by(DeliveryItem.delivered_at.desc()).all()

    return [
        {
            "id": d.id,
            "delivery_code": d.delivery_code,
            "order_number": d.order.order_number if d.order else "",
            "product_name": d.order.product_name if d.order else "",
            "size": d.order.size if d.order else "",
            "quantity": d.order.quantity if d.order else 1,
            "customer_name": d.customer_name,
            "customer_phone": d.customer_phone,
            "delivery_address": d.delivery_address,
            "delivered_at": d.delivered_at.strftime("%d %b %Y, %I:%M %p") if d.delivered_at else "—",
            "notes": d.notes
        }
        for d in deliveries
    ]
