from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy import func
from typing import List, Optional
import datetime
import json

from ..database import get_db, utcnow_naive
from ..models import User, Product, InventoryItem, Order, ProductionItem, DeliveryItem, DeliveryPartnerProfile, CustomerProfile, Payment, WishlistItem, ProductReview
from ..schemas import (
    ProductCreate, ProductUpdate, ProductOut,
    InventoryCreate, InventoryUpdate, InventoryOut,
    OrderCreateByOwner, OrderStatusUpdate, OrderOut,
    ProductionCreate, ProductionUpdate, ProductionOut,
    DeliveryAssign, DeliveryAssignRequest, AvailablePartnersResponse, DeliveryOut,
    DeliveryPartnerCreate, DeliveryPartnerUpdate
)
from ..auth import require_roles, get_password_hash
from ..order_service import create_direct_cod_order
from ..order_utils import (
    lock_order_with_payments,
    lock_query,
    restore_stock_and_update_refund,
    sync_order_status_change,
    validate_order_transition,
)
from ..delivery_service import (
    get_available_partners_service,
    assign_order_delivery_service,
    calculate_partner_availability
)

router = APIRouter(prefix="/owner", tags=["Owner / Artisan Management"])

# --- 1. Dashboard Overview Metrics ---
@router.get("/dashboard")
def get_owner_dashboard(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    today_start = utcnow_naive().replace(hour=0, minute=0, second=0, microsecond=0)
    
    total_orders = db.query(Order).count()
    today_orders = db.query(Order).filter(Order.created_at >= today_start).count()
    pending_orders = db.query(Order).filter(Order.status == "Pending").count()
    in_production = db.query(Order).filter(Order.status == "In Production").count()
    completed_orders = db.query(Order).filter(Order.status.in_(["Completed", "Delivered"])).count()
    cancelled_orders = db.query(Order).filter(Order.status == "Cancelled").count()

    total_products = db.query(Product).count()
    out_of_stock_products = db.query(Product).filter(Product.stock <= 0).count()

    total_materials = db.query(InventoryItem).count()
    low_stock_materials = db.query(InventoryItem).filter(InventoryItem.quantity <= InventoryItem.min_stock).count()

    active_production = db.query(ProductionItem).filter(ProductionItem.status == "In Progress").count()
    active_deliveries = db.query(DeliveryItem).filter(DeliveryItem.status.in_(["Assigned", "Accepted", "Picked Up", "Out for Delivery"])).count()
    total_customers = db.query(User).filter(User.role == "CUSTOMER").count()

    # Total workshop revenue
    revenue_sum = db.query(func.sum(Order.total_amount)).filter(Order.status != "Cancelled").scalar() or 0.0

    recent_orders = db.query(Order).order_by(Order.created_at.desc()).limit(10).all()
    pending_review_orders = (
        db.query(Order)
        .filter(Order.status == "Pending", Order.payment_status.in_(["Paid", "COD"]))
        .order_by(Order.created_at.desc())
        .all()
    )

    return {
        "artisan_name": current_user.name,
        "metrics": {
            "today_orders": today_orders,
            "pending_orders": pending_orders,
            "in_production": in_production,
            "completed_orders": completed_orders,
            "cancelled_orders": cancelled_orders,
            "total_orders": total_orders,
            "total_products": total_products,
            "out_of_stock_products": out_of_stock_products,
            "total_materials": total_materials,
            "low_stock_materials": low_stock_materials,
            "active_production": active_production,
            "active_deliveries": active_deliveries,
            "total_customers": total_customers,
            "revenue": round(revenue_sum, 2)
        },
        "recent_orders": recent_orders,
        "pending_review_orders": pending_review_orders
    }

def _restore_stock_and_flag_refund(db: Session, order: Order, locked_payments: Optional[List[Payment]] = None) -> None:
    """Delegate to centralized exact-once stock restoration & separate refund tracking helper."""
    restore_stock_and_update_refund(db, order, locked_payments=locked_payments)

# --- 2. Order Management ---
@router.get("/orders", response_model=List[OrderOut])
def get_all_orders(
    status_filter: Optional[str] = None,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    query = db.query(Order).order_by(Order.created_at.desc())
    if status_filter and status_filter.lower() != "all":
        query = query.filter(Order.status == status_filter)
    return query.all()

@router.post("/orders", response_model=OrderOut)
def create_order_by_owner(
    order_in: OrderCreateByOwner,
    request: Request,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    idem_key = (request.headers.get("Idempotency-Key") or "").strip()[:80] or None
    customer = db.query(User).filter(User.name == order_in.customer_name).first()
    customer_id = customer.id if customer else current_user.id

    return create_direct_cod_order(
        db,
        actor=current_user,
        route="owner_orders",
        idem_key=idem_key,
        product_id=order_in.product_id,
        product_name=order_in.product_name,
        size=order_in.size,
        quantity=order_in.quantity,
        payment_method=order_in.payment_method or "COD",
        customer_id=customer_id,
        customer_name=order_in.customer_name,
        customer_phone=order_in.customer_phone or "",
        delivery_address=order_in.delivery_address or "Workshop Pickup",
        status_val=order_in.status or "Pending",
        create_production_if_started=True,
    )

@router.patch("/orders/{order_id}/status", response_model=OrderOut)
def update_order_status(
    order_id: int,
    status_in: OrderStatusUpdate,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    order, locked_payments = lock_order_with_payments(
        db, order_id, lock_sibling_orders=(status_in.status or "").strip() == "Cancelled"
    )
    prev_status = order.status
    sync_order_status_change(
        db,
        order,
        status_in.status,
        cancel_reason="Cancelled by Workshop",
        production_note="Initiated from Order management",
        locked_payments=locked_payments,
    )
    if order.status != prev_status:
        db.commit()
        db.refresh(order)
    return order

@router.post("/orders/{order_id}/accept", response_model=OrderOut)
def accept_customer_order(
    order_id: int,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    order, _ = lock_order_with_payments(db, order_id)

    validate_order_transition(order.status, "In Production")

    if order.payment_status in ["Pending", "Failed"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Order #{order.order_number} cannot be accepted until payment is completed (current payment status: '{order.payment_status}')."
        )

    order.status = "In Production"
    order.delivery_status = "Accepted by Bhanudas — In Handcrafted Production"
    order.updated_at = utcnow_naive()

    # Automatically register into workbench queue with calculated Bill of Materials
    prod = db.query(ProductionItem).filter(ProductionItem.order_id == order.id).first()
    if not prod:
        try:
            with db.begin_nested():
                db.add(ProductionItem(
                    order_id=order.id,
                    product_name=order.product_name,
                    quantity=order.quantity,
                    completed_quantity=0,
                    leather_required=round(2.5 * order.quantity, 1),
                    sole_required=order.quantity,
                    thread_required=round(0.2 * order.quantity, 1),
                    status="In Progress",
                    notes="Accepted by Bhanudas from Customer Order Stream"
                ))
                db.flush()
        except IntegrityError:
            pass  # Concurrent accept already created the unique ProductionItem

    db.commit()
    db.refresh(order)
    return order

@router.post("/orders/{order_id}/reject", response_model=OrderOut)
def reject_customer_order(
    order_id: int,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    order, locked_payments = lock_order_with_payments(db, order_id, lock_sibling_orders=True)

    if order.status == "Delivered":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Order #{order.order_number} is already delivered and cannot be rejected"
        )

    if order.status == "Cancelled":
        return order

    order.status = "Cancelled"
    order.delivery_status = "Rejected by Workshop (Material Constraint / Capacity)"
    order.updated_at = utcnow_naive()
    _restore_stock_and_flag_refund(db, order, locked_payments=locked_payments)

    # If linked to production or delivery, preserve completed production history
    prod = db.query(ProductionItem).filter(ProductionItem.order_id == order.id).first()
    if prod and prod.status != "Completed":
        prod.status = "Cancelled"
    if order.delivery_item and order.delivery_item.status not in ["Delivered", "Rejected"]:
        order.delivery_item.status = "Rejected"
        order.delivery_item.rejection_reason = "Rejected by workshop"

    db.commit()
    db.refresh(order)
    return order

@router.delete("/orders/{order_id}")
def delete_order(
    order_id: int,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    """
    Safe archival / cancellation replacement for hard order deletion.
    Never permanently deletes orders, linked payments, or audit history.
    """
    order, locked_payments = lock_order_with_payments(db, order_id, lock_sibling_orders=True)

    if order.status == "Delivered":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Order #{order.order_number} has been delivered and cannot be deleted or archived via this endpoint.",
        )

    already_cancelled = (order.status == "Cancelled")
    if not already_cancelled:
        order.status = "Cancelled"
        order.delivery_status = "Archived / Cancelled by Workshop"
        order.updated_at = utcnow_naive()
        _restore_stock_and_flag_refund(db, order, locked_payments=locked_payments)
        if order.production_item and order.production_item.status != "Completed":
            order.production_item.status = "Cancelled"
        if order.delivery_item and order.delivery_item.status not in ["Delivered", "Rejected"]:
            order.delivery_item.status = "Rejected"
            order.delivery_item.rejection_reason = "Order archived / cancelled by workshop"
        db.commit()
        db.refresh(order)

    return {
        "message": (
            f"Order #{order.order_number} is already cancelled and preserved for history."
            if already_cancelled
            else f"Order #{order.order_number} cancelled and archived safely (record preserved)."
        ),
        "archived": True,
        "deleted": False,
        "order_number": order.order_number,
        "status": order.status,
        "payment_status": order.payment_status,
        "refund_status": getattr(order, "refund_status", "None") or "None",
        "stock_restored": bool(getattr(order, "stock_restored", False)),
    }

# --- 3. Product Management ---
@router.get("/products", response_model=List[ProductOut])
def get_owner_products(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    return db.query(Product).order_by(Product.id.asc()).all()

@router.post("/products", response_model=ProductOut)
def create_product(
    prod_in: ProductCreate,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    new_product = Product(
        name=prod_in.name,
        design=prod_in.design,
        category=prod_in.category,
        material=prod_in.material,
        available_sizes=prod_in.available_sizes,
        price=prod_in.price,
        mrp=prod_in.mrp,
        stock=prod_in.stock,
        image_url=prod_in.image_url,
        description=prod_in.description,
        is_active=prod_in.is_active
    )
    db.add(new_product)
    db.commit()
    db.refresh(new_product)
    return new_product

@router.put("/products/{product_id}", response_model=ProductOut)
def update_product(
    product_id: int,
    prod_in: ProductUpdate,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    updates = prod_in.model_dump(exclude_unset=True)
    next_price = updates.get("price", product.price)
    next_mrp = updates.get("mrp", product.mrp)
    if next_mrp is not None and next_price is not None and next_mrp < next_price:
        raise HTTPException(status_code=422, detail="MRP must be greater than or equal to selling price.")

    for field, val in updates.items():
        setattr(product, field, val)

    db.commit()
    db.refresh(product)
    return product

@router.delete("/products/{product_id}")
def delete_product(
    product_id: int,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    """Safely archive/deactivate a product instead of hard-deleting historical references."""
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    has_orders = db.query(Order).filter(Order.product_id == product.id).first() is not None
    has_wishlist = db.query(WishlistItem).filter(WishlistItem.product_id == product.id).first() is not None
    has_reviews = db.query(ProductReview).filter(ProductReview.product_id == product.id).first() is not None

    # Archive/deactivate cleanly so orders, wishlists, and reviews stay intact on PostgreSQL & SQLite
    product.is_active = False
    db.commit()
    db.refresh(product)
    return {
        "message": (
            "Product archived (deactivated) to preserve historical orders and references."
            if (has_orders or has_wishlist or has_reviews)
            else "Product archived (deactivated) safely."
        ),
        "archived": True,
        "deleted": False,
        "product_id": product.id,
        "is_active": False,
    }

# --- 4. Inventory Management ---
@router.get("/inventory", response_model=List[InventoryOut])
def get_inventory(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    return db.query(InventoryItem).order_by(InventoryItem.quantity.asc()).all()

@router.post("/inventory", response_model=InventoryOut)
def add_inventory_item(
    item_in: InventoryCreate,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    item = InventoryItem(
        name=item_in.name,
        category=item_in.category,
        quantity=item_in.quantity,
        unit=item_in.unit,
        min_stock=item_in.min_stock,
        supplier=item_in.supplier
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item

@router.put("/inventory/{item_id}", response_model=InventoryOut)
def update_inventory_item(
    item_id: int,
    item_in: InventoryUpdate,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    item = db.query(InventoryItem).filter(InventoryItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Inventory item not found")

    for field, val in item_in.model_dump(exclude_unset=True).items():
        setattr(item, field, val)

    item.last_updated = utcnow_naive()
    db.commit()
    db.refresh(item)
    return item

# --- 5. Customers Directory ---
@router.get("/customers")
def get_customers_directory(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    customers = db.query(User).filter(User.role == "CUSTOMER").all()
    results = []
    for c in customers:
        order_count = db.query(Order).filter(Order.customer_id == c.id).count()
        last_order = db.query(Order).filter(Order.customer_id == c.id).order_by(Order.created_at.desc()).first()
        results.append({
            "id": c.id,
            "name": c.name,
            "email": c.email,
            "phone": c.phone,
            "address": c.profile.address if c.profile else "",
            "city": c.profile.city if c.profile else "",
            "total_orders": order_count,
            "last_order_product": last_order.product_name if last_order else "None",
            "last_order_date": last_order.created_at.strftime("%d %b %Y") if last_order else "—"
        })
    return results

# --- 6. Production Management ---
@router.get("/production", response_model=List[ProductionOut])
def get_production_queue(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    return db.query(ProductionItem).order_by(ProductionItem.start_date.desc()).all()

@router.patch("/production/{prod_id}", response_model=ProductionOut)
def update_production_item(
    prod_id: int,
    prod_in: ProductionUpdate,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    # Locate parent order ID first so locks follow canonical order: Payment -> Order -> ProductionItem
    prod_meta = db.query(ProductionItem.id, ProductionItem.order_id).filter(ProductionItem.id == prod_id).first()
    if not prod_meta:
        raise HTTPException(status_code=404, detail="Production record not found")

    order, _ = lock_order_with_payments(db, int(prod_meta[1]))
    prod = lock_query(db.query(ProductionItem).filter(ProductionItem.id == prod_id), db).first()
    if not prod:
        raise HTTPException(status_code=404, detail="Production record not found")

    # Terminal order states never permit production modifications
    if order.status in ("Cancelled", "Delivered"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot modify production for Order #{order.order_number} in terminal status '{order.status}'.",
        )

    # Cancelled production records are completely immutable (even if incoming status is Cancelled/None)
    if prod.status == "Cancelled":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cancelled production records are immutable and cannot be modified or reopened.",
        )

    # Completed production records are immutable; repeat Completed request is a true no-op
    if prod.status == "Completed":
        if prod_in.status == "Completed":
            return prod
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Completed production records are immutable and cannot be edited or downgraded.",
        )

    # Explicit upper bound: completed_quantity can never exceed ordered production quantity
    if prod_in.completed_quantity is not None and prod_in.completed_quantity > prod.quantity:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"completed_quantity ({prod_in.completed_quantity}) cannot exceed production quantity ({prod.quantity}).",
        )

    if prod_in.status == "Completed":
        effective_qty = (
            prod_in.completed_quantity
            if prod_in.completed_quantity is not None
            else (prod.completed_quantity or 0)
        )
        if effective_qty != prod.quantity:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Cannot mark production Completed when completed_quantity ({effective_qty}) "
                    f"does not equal ordered quantity ({prod.quantity})."
                ),
            )
        if order.payment_status in ("Pending", "Failed"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Order #{order.order_number} cannot complete production while payment status is '{order.payment_status}'.",
            )
        if order.status not in ("Pending", "Confirmed", "In Production"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot complete production for Order #{order.order_number} from status '{order.status}'.",
            )
        validate_order_transition(order.status, "Ready for Dispatch")

    if prod_in.completed_quantity is not None:
        prod.completed_quantity = prod_in.completed_quantity
    if prod_in.status is not None:
        prod.status = prod_in.status
        if prod_in.status == "Completed":
            order.status = "Ready for Dispatch"
            order.delivery_status = "Ready for Delivery Assignment"
            order.updated_at = utcnow_naive()
    if prod_in.notes is not None:
        prod.notes = prod_in.notes

    db.commit()
    db.refresh(prod)
    return prod

# --- 7. Deliveries Management & Fleet Assignment ---
@router.get("/deliveries")
def get_all_deliveries(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    deliveries = db.query(DeliveryItem).order_by(DeliveryItem.assigned_at.desc()).all()
    delivery_personnel = db.query(User).filter(User.role == "DELIVERY_MAN").all()
    enriched_partners = [calculate_partner_availability(db, dp) for dp in delivery_personnel]

    return {
        "deliveries": [
            {
                "id": d.id,
                "delivery_code": d.delivery_code,
                "order_id": d.order_id,
                "order_number": d.order.order_number if d.order else "",
                "product_name": d.order.product_name if d.order else "",
                "delivery_man_id": d.delivery_man_id,
                "delivery_man_name": d.delivery_man.name if d.delivery_man else "Unassigned",
                "customer_name": d.customer_name,
                "customer_phone": d.customer_phone,
                "delivery_address": d.delivery_address,
                "status": d.status,
                "assigned_at": d.assigned_at.strftime("%d %b %Y, %I:%M %p") if d.assigned_at else "—",
                "delivered_at": d.delivered_at.strftime("%d %b %Y, %I:%M %p") if d.delivered_at else "—",
                "notes": d.notes,
                "rejection_reason": d.rejection_reason
            }
            for d in deliveries
        ],
        "available_delivery_partners": enriched_partners
    }

@router.get("/delivery-partners/available", response_model=AvailablePartnersResponse)
def get_available_delivery_partners(
    order_id: Optional[int] = None,
    area: Optional[str] = None,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    """
    Returns verified active delivery partners filtered and ranked by service-area matching,
    current real active workload, remaining capacity, and availability state.
    """
    return get_available_partners_service(db, order_id=order_id, area=area)

@router.get("/deliveries/personnel")
def get_delivery_personnel_list(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    return get_available_partners_service(db)

@router.post("/delivery-partners")
def create_delivery_partner(
    partner_in: DeliveryPartnerCreate,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    email_norm = partner_in.email.strip().lower()
    if db.query(User).filter(User.email == email_norm).first():
        raise HTTPException(status_code=400, detail="An account with this email already exists.")

    avail_status = partner_in.availability_status or "Available"
    if avail_status not in ("Available", "Busy", "Offline"):
        raise HTTPException(status_code=400, detail="availability_status must be Available, Busy, or Offline.")

    user = User(
        name=partner_in.name.strip(),
        email=email_norm,
        phone=(partner_in.phone or "").strip(),
        hashed_password=get_password_hash(partner_in.password),
        role="DELIVERY_MAN",
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    profile = DeliveryPartnerProfile(
        user_id=user.id,
        is_active=True,
        availability_status=avail_status,
        service_areas=(partner_in.service_areas or "Kolhapur").strip(),
        max_active_deliveries=partner_in.max_active_deliveries or 5,
        vehicle_type=(partner_in.vehicle_type or "Motorcycle").strip(),
        current_location=(partner_in.current_location or "Kolhapur Central Workshop").strip(),
        last_active_at=utcnow_naive(),
    )
    db.add(profile)
    db.commit()
    return calculate_partner_availability(db, user)

@router.patch("/delivery-partners/{partner_id}")
def update_delivery_partner(
    partner_id: int,
    update_in: DeliveryPartnerUpdate,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    partner = db.query(User).filter(User.id == partner_id, User.role == "DELIVERY_MAN").first()
    if not partner:
        raise HTTPException(status_code=404, detail="Delivery partner not found.")

    profile = db.query(DeliveryPartnerProfile).filter(DeliveryPartnerProfile.user_id == partner.id).first()
    if not profile:
        profile = DeliveryPartnerProfile(user_id=partner.id)
        db.add(profile)
        db.flush()

    if update_in.availability_status is not None:
        if update_in.availability_status not in ("Available", "Busy", "Offline"):
            raise HTTPException(status_code=400, detail="availability_status must be Available, Busy, or Offline.")
        profile.availability_status = update_in.availability_status
    if update_in.is_active is not None:
        profile.is_active = update_in.is_active
    if update_in.service_areas is not None:
        profile.service_areas = update_in.service_areas.strip()
    if update_in.max_active_deliveries is not None:
        profile.max_active_deliveries = update_in.max_active_deliveries
    if update_in.vehicle_type is not None:
        profile.vehicle_type = update_in.vehicle_type.strip()
    if update_in.current_location is not None:
        profile.current_location = update_in.current_location.strip()
    if update_in.phone is not None:
        partner.phone = update_in.phone.strip()

    profile.last_active_at = utcnow_naive()
    db.commit()
    return calculate_partner_availability(db, partner)

@router.post("/orders/{order_id}/assign-delivery")
def assign_order_delivery_endpoint(
    order_id: int,
    assign_in: DeliveryAssignRequest,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    """
    Primary delivery assignment endpoint:
    Assigns the existing customer order to the selected delivery partner.
    Validates readiness, partner availability, and capacity.
    Preserves the original order ID and customer details.
    """
    return assign_order_delivery_service(
        db, order_id=order_id, partner_id=assign_in.partner_id, notes=assign_in.notes, current_user=current_user
    )

@router.post("/deliveries/assign")
def assign_order_delivery(
    assign_in: DeliveryAssign,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    """
    Legacy assignment endpoint preserved for backwards compatibility.
    """
    return assign_order_delivery_service(
        db, order_id=assign_in.order_id, partner_id=assign_in.delivery_man_id, notes=assign_in.notes, current_user=current_user
    )

# --- 8. Business Analytics ---
@router.get("/analytics")
def get_business_analytics(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    orders = db.query(Order).filter(Order.status != "Cancelled").all()
    
    # Product distribution
    design_counts = {}
    for o in orders:
        design_counts[o.product_name] = design_counts.get(o.product_name, 0) + o.quantity

    sorted_designs = sorted(design_counts.items(), key=lambda x: x[1], reverse=True)

    # Status distribution
    status_counts = {}
    for o in db.query(Order).all():
        status_counts[o.status] = status_counts.get(o.status, 0) + 1

    return {
        "total_revenue": sum(o.total_amount for o in orders),
        "total_units_sold": sum(o.quantity for o in orders),
        "best_sellers": [{"product": k, "units": v} for k, v in sorted_designs[:5]],
        "status_breakdown": status_counts,
        "average_order_value": round(sum(o.total_amount for o in orders) / max(len(orders), 1), 2)
    }
