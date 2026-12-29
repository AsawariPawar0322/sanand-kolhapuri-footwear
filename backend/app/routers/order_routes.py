from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session
from typing import List, Optional

from ..database import get_db, utcnow_naive
from ..models import User, Order, ProductionItem, DeliveryItem
from ..schemas import OrderItemCreate, OrderStatusUpdate, OrderOut
from ..auth import get_current_user, require_roles, check_order_ownership
from ..order_service import create_direct_cod_order
from ..order_utils import restore_stock_and_update_refund

router = APIRouter(prefix="/orders", tags=["Centralized Orders"])

@router.post("", response_model=OrderOut)
@router.post("/", response_model=OrderOut)
def create_central_order(
    order_in: OrderItemCreate,
    request: Request,
    current_user: User = Depends(require_roles("CUSTOMER", "OWNER")),
    db: Session = Depends(get_db)
):
    """
    Centralized Direct COD Order Creation Endpoint.
    Online payments must use POST /api/payments/create-order.
    Enforces global `(user_id, idempotency_key)` protection across all routes.
    """
    idem_key = (request.headers.get("Idempotency-Key") or "").strip()[:80] or None
    product_id = order_in.product_id
    product_name = order_in.product_name or ""
    size = order_in.size or ""
    quantity = order_in.quantity or 1

    if order_in.items and len(order_in.items) > 0:
        first_item = order_in.items[0]
        product_id = first_item.product_id or product_id
        product_name = first_item.product_name or product_name
        size = first_item.size or size
        quantity = first_item.quantity or quantity

    return create_direct_cod_order(
        db,
        actor=current_user,
        route="central_orders",
        idem_key=idem_key,
        product_id=product_id,
        product_name=product_name,
        size=size,
        quantity=quantity,
        payment_method=order_in.payment_method or "COD",
        customer_id=current_user.id,
        customer_name=current_user.name,
        customer_phone=order_in.customer_phone or current_user.phone or "",
        delivery_address=order_in.delivery_address or "Kolhapur Workshop Delivery",
        customer_note=(order_in.customer_note or "").strip(),
        increment_profile_orders=True,
    )

@router.get("/my-orders", response_model=List[OrderOut])
def get_my_orders_central(
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    """
    Returns only the authenticated customer's orders from the database.
    """
    return db.query(Order).filter(Order.customer_id == current_user.id).order_by(Order.created_at.desc()).all()

@router.get("", response_model=List[OrderOut])
@router.get("/", response_model=List[OrderOut])
def get_orders_central(
    status_filter: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Role-aware orders retrieval:
    - OWNER: gets all business orders
    - CUSTOMER: gets strictly their own orders
    - DELIVERY_MAN: gets assigned orders
    """
    if current_user.role == "OWNER":
        query = db.query(Order).order_by(Order.created_at.desc())
        if status_filter and status_filter.lower() != "all":
            query = query.filter(Order.status == status_filter)
        return query.all()

    if current_user.role == "CUSTOMER":
        query = db.query(Order).filter(Order.customer_id == current_user.id).order_by(Order.created_at.desc())
        if status_filter and status_filter.lower() != "all":
            query = query.filter(Order.status == status_filter)
        return query.all()

    if current_user.role == "DELIVERY_MAN":
        query = db.query(Order).join(DeliveryItem).filter(DeliveryItem.delivery_man_id == current_user.id).order_by(Order.created_at.desc())
        return query.all()

    raise HTTPException(status_code=403, detail="Unauthorized role")

@router.get("/{order_identifier}", response_model=OrderOut)
def get_single_order_central(
    order_identifier: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Retrieve single order by integer ID or order_number.
    Enforces strict authorization: customers cannot access another customer's order.
    """
    query = db.query(Order)
    if order_identifier.isdigit():
        order = query.filter(Order.id == int(order_identifier)).first()
    else:
        order = query.filter(Order.order_number == order_identifier).first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    check_order_ownership(order, current_user)
    return order

@router.patch("/{order_identifier}/status", response_model=OrderOut)
def update_order_status_central(
    order_identifier: str,
    status_in: OrderStatusUpdate,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    """
    Owner updates order status, synchronizing production and delivery items.
    """
    query = db.query(Order)
    if order_identifier.isdigit():
        order = query.filter(Order.id == int(order_identifier)).first()
    else:
        order = query.filter(Order.order_number == order_identifier).first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    was_cancelled = (order.status == "Cancelled")
    order.status = status_in.status
    order.updated_at = utcnow_naive()

    # Synchronize delivery status description
    status_desc = {
        "Pending": "Awaiting Artisan Confirmation",
        "Confirmed": "Confirmed by Artisan",
        "In Production": "In Handcrafted Production",
        "Ready for Dispatch": "Ready for Dispatch / Pickup",
        "Assigned to Delivery": "Assigned to Delivery Fleet",
        "Out for Delivery": "Out for Delivery",
        "Delivered": "Delivered to Customer",
        "Cancelled": "Cancelled by Workshop"
    }
    if status_in.status in status_desc:
        order.delivery_status = status_desc[status_in.status]

    # If status becomes In Production, register on workbench queue
    if status_in.status == "In Production":
        prod = db.query(ProductionItem).filter(ProductionItem.order_id == order.id).first()
        if not prod:
            new_prod = ProductionItem(
                order_id=order.id,
                product_name=order.product_name,
                quantity=order.quantity,
                completed_quantity=0,
                leather_required=round(2.5 * order.quantity, 1),
                sole_required=order.quantity,
                thread_required=round(0.2 * order.quantity, 1),
                status="In Progress",
                notes="Central Order Flow update"
            )
            db.add(new_prod)

    if status_in.status == "Delivered" and order.delivery_item:
        order.delivery_item.status = "Delivered"
        order.delivery_item.delivered_at = utcnow_naive()

    if status_in.status == "Cancelled" and not was_cancelled:
        restore_stock_and_update_refund(db, order, reason="Cancelled by Workshop")
        if order.production_item and order.production_item.status != "Completed":
            order.production_item.status = "Cancelled"
        if order.delivery_item and order.delivery_item.status not in ["Delivered", "Rejected"]:
            order.delivery_item.status = "Rejected"
            order.delivery_item.rejection_reason = "Order cancelled by workshop"

    db.commit()
    db.refresh(order)
    return order
