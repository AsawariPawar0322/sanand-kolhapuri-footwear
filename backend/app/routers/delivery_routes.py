from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from typing import List, Optional
import datetime

from ..database import get_db, utcnow_naive
from ..models import User, DeliveryItem, Order
from ..schemas import DeliveryStatusUpdate, DeliveryOut, DeliveryRejectRequest
from ..auth import require_roles, check_delivery_ownership
from ..delivery_service import reject_delivery_service
from ..order_utils import (
    confirm_cod_payment_collected,
    lock_order_with_payments,
    lock_query,
    validate_delivery_transition,
    validate_order_transition,
)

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
        meta = db.query(DeliveryItem.id, DeliveryItem.order_id).filter(DeliveryItem.order_id == order_id).first()
    else:
        meta = db.query(DeliveryItem.id, DeliveryItem.order_id).filter(DeliveryItem.id == delivery_id).first()

    if not meta:
        raise HTTPException(status_code=404, detail="Delivery record not found")

    deliv_id, linked_order_id = int(meta[0]), int(meta[1])
    need_siblings = bool(status_in is not None and status_in.status == "Delivered" and status_in.cod_collected is True)
    # Acquire canonical locks: Payment (id ASC) -> Order [+ siblings if COD collected] (id ASC) -> DeliveryItem
    order, _ = lock_order_with_payments(db, linked_order_id, lock_sibling_orders=need_siblings)
    delivery = lock_query(db.query(DeliveryItem).filter(DeliveryItem.id == deliv_id), db).first()
    if not delivery:
        raise HTTPException(status_code=404, detail="Delivery record not found")

    # Resource-level authorization: ensure this delivery is assigned to current delivery partner
    check_delivery_ownership(delivery, current_user)

    if status_in is None:
        raise HTTPException(status_code=400, detail="Missing delivery status payload.")

    # Enforce explicit lifecycle state machine (prevents jumps, duplicate completion, and invalid states)
    validate_delivery_transition(delivery.status, status_in.status)

    # Guard EVERY delivery status update against cancelled orders and unpaid online orders
    if order.status == "Cancelled":
        raise HTTPException(status_code=400, detail="Cannot update delivery for a cancelled order.")
    if order.status == "Delivered":
        raise HTTPException(status_code=400, detail="Order is already delivered and cannot be modified.")
    if order.payment_status in ("Pending", "Failed"):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot progress delivery while order payment status is '{order.payment_status}'.",
        )

    # Validate corresponding Order transition before mutating either record
    target_order_status = {
        "Picked Up": "Assigned to Delivery",
        "Out for Delivery": "Out for Delivery",
        "Delivered": "Delivered",
    }.get(status_in.status)
    if status_in.status == "Accepted" and order.status not in ("Ready for Dispatch", "Assigned to Delivery"):
        raise HTTPException(
            status_code=400,
            detail=f"Delivery cannot be accepted while order is in status '{order.status}'.",
        )
    if target_order_status is not None:
        validate_order_transition(order.status, target_order_status)

    delivery.status = status_in.status
    if status_in.notes:
        delivery.notes = status_in.notes

    cod_collected = False
    now = utcnow_naive()
    # Synchronize timestamps and Order atomically
    if status_in.status == "Accepted":
        delivery.accepted_at = now
        order.delivery_status = f"Accepted by {current_user.name}"
        order.updated_at = now
    elif status_in.status == "Picked Up":
        delivery.picked_up_at = now
        order.status = "Assigned to Delivery"
        order.delivery_status = f"Picked Up from Workshop by {current_user.name}"
        order.updated_at = now
    elif status_in.status == "Out for Delivery":
        order.status = "Out for Delivery"
        order.delivery_status = f"Out for Delivery by {current_user.name}"
        order.updated_at = now
    elif status_in.status == "Delivered":
        delivery.status = "Delivered"
        if delivery.delivered_at is None:
            delivery.delivered_at = now
        order.status = "Delivered"
        order.delivery_status = "Delivered to Customer"
        order.updated_at = now
        # IMPORTANT: Never auto-mark a COD order as collected simply because it is Delivered.
        if order.payment_status == "COD" and status_in.cod_collected is True:
            confirm_cod_payment_collected(db, order, locks_held=True)
            cod_collected = True

    db.commit()
    db.refresh(delivery)

    return {
        "message": f"Delivery #{delivery.delivery_code} updated to '{delivery.status}'",
        "delivery_code": delivery.delivery_code,
        "status": delivery.status,
        "order_status": order.status,
        "payment_status": order.payment_status,
        "cod_collected": cod_collected,
    }


# --- 3b. Explicit COD Cash Collection Confirmation ---
@router.post("/orders/{order_id}/confirm-cod")
@router.post("/{delivery_id}/confirm-cod")
def confirm_cod_collection(
    delivery_id: Optional[int] = None,
    order_id: Optional[int] = None,
    current_user: User = Depends(require_roles("DELIVERY_MAN", "OWNER")),
    db: Session = Depends(get_db),
):
    """Explicitly record Cash on Delivery collection after ownership verification under canonical locks."""
    if order_id is not None:
        meta = db.query(DeliveryItem.id, DeliveryItem.order_id).filter(DeliveryItem.order_id == order_id).first()
    else:
        meta = db.query(DeliveryItem.id, DeliveryItem.order_id).filter(DeliveryItem.id == delivery_id).first()

    if not meta:
        raise HTTPException(status_code=404, detail="Delivery record not found")

    deliv_id, linked_order_id = int(meta[0]), int(meta[1])
    # Acquire canonical locks: Payment (id ASC) -> Order + siblings (id ASC) -> DeliveryItem
    order, _ = lock_order_with_payments(db, linked_order_id, lock_sibling_orders=True)
    delivery = lock_query(db.query(DeliveryItem).filter(DeliveryItem.id == deliv_id), db).first()
    if not delivery:
        raise HTTPException(status_code=404, detail="Delivery record not found")

    check_delivery_ownership(delivery, current_user)
    if delivery.status == "Rejected":
        raise HTTPException(status_code=400, detail="Cannot confirm COD collection on a rejected delivery.")

    result = confirm_cod_payment_collected(db, order, locks_held=True)
    if not result.get("already_collected"):
        db.commit()
        db.refresh(order)

    return {
        "message": (
            f"COD collection was already recorded for Order #{order.order_number}."
            if result.get("already_collected")
            else f"COD payment collected and recorded for Order #{order.order_number}."
        ),
        "delivery_code": delivery.delivery_code,
        "order_number": order.order_number,
        "payment_status": order.payment_status,
        "cod_collected": True,
        "already_collected": bool(result.get("already_collected")),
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
