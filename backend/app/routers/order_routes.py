from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func
from typing import List, Optional
import datetime

from ..database import get_db
from ..models import User, Product, Order, ProductionItem, DeliveryItem
from ..schemas import OrderItemCreate, OrderCreateByOwner, OrderStatusUpdate, OrderOut
from ..auth import get_current_user, require_roles, check_order_ownership
from ..order_utils import generate_unique_order_number

router = APIRouter(prefix="/orders", tags=["Centralized Orders"])

@router.post("", response_model=OrderOut)
@router.post("/", response_model=OrderOut)
def create_central_order(
    order_in: OrderItemCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Centralized Order Creation Endpoint.
    Derives authenticated identity from JWT session/token.
    Enforces that customer_id is tied to the logged-in customer.
    """
    product_id = order_in.product_id
    product_name = order_in.product_name or "Classic Kolhapuri Chappal"
    size = order_in.size or "8"
    quantity = order_in.quantity or 1
    unit_price = order_in.unit_price or 0.0

    if order_in.items and len(order_in.items) > 0:
        first_item = order_in.items[0]
        product_id = first_item.product_id or product_id
        product_name = first_item.product_name or product_name
        size = first_item.size or size
        quantity = first_item.quantity or quantity
        unit_price = first_item.unit_price or unit_price

    # Validate stock if tied to a product catalog item
    prod = None
    if product_id:
        prod = db.query(Product).filter(Product.id == product_id).first()
    elif product_name:
        prod = db.query(Product).filter(Product.name.ilike(product_name.strip())).first()

    if prod:
        if prod.stock < quantity:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only {prod.stock} pairs available in stock for '{prod.name}'"
            )
        prod.stock -= quantity
        product_id = prod.id
        product_name = prod.name
        unit_price = prod.price

    order_number = generate_unique_order_number(db)
    total_amount = round(unit_price * quantity, 2)

    new_order = Order(
        order_number=order_number,
        customer_id=current_user.id,
        customer_name=current_user.name,
        customer_phone=order_in.customer_phone or current_user.phone or "",
        delivery_address=order_in.delivery_address or "Kolhapur Workshop Delivery",
        product_id=product_id,
        product_name=product_name,
        size=str(size),
        quantity=quantity,
        unit_price=unit_price,
        total_amount=total_amount,
        status="Pending",
        payment_status="Paid",
        delivery_status="Awaiting Artisan Confirmation"
    )
    db.add(new_order)

    if current_user.profile:
        current_user.profile.total_orders = (current_user.profile.total_orders or 0) + 1

    db.commit()
    db.refresh(new_order)
    return new_order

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

    order.status = status_in.status
    order.updated_at = datetime.datetime.utcnow()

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
        order.delivery_item.delivered_at = datetime.datetime.utcnow()

    db.commit()
    db.refresh(order)
    return order
