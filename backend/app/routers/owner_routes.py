from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func
from typing import List, Optional
import datetime

from ..database import get_db
from ..models import User, Product, InventoryItem, Order, ProductionItem, DeliveryItem, DeliveryPartnerProfile, CustomerProfile
from ..schemas import (
    ProductCreate, ProductUpdate, ProductOut,
    InventoryCreate, InventoryUpdate, InventoryOut,
    OrderCreateByOwner, OrderStatusUpdate, OrderOut,
    ProductionCreate, ProductionUpdate, ProductionOut,
    DeliveryAssign, DeliveryAssignRequest, AvailablePartnersResponse, DeliveryOut,
    DeliveryPartnerCreate, DeliveryPartnerUpdate
)
from ..auth import require_roles, get_password_hash
from ..order_utils import generate_unique_order_number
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
    today_start = datetime.datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    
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
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    # Collision-proof sequential order number generator
    order_number = generate_unique_order_number(db)

    # Find or use customer
    customer = db.query(User).filter(User.name == order_in.customer_name).first()
    customer_id = customer.id if customer else current_user.id

    price = order_in.unit_price or 1299.0
    total_amount = price * order_in.quantity

    status_val = order_in.status or "Pending"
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

    new_order = Order(
        order_number=order_number,
        customer_id=customer_id,
        customer_name=order_in.customer_name,
        customer_phone=order_in.customer_phone or "",
        delivery_address=order_in.delivery_address or "Workshop Pickup",
        product_id=order_in.product_id,
        product_name=order_in.product_name,
        size=order_in.size,
        quantity=order_in.quantity,
        unit_price=price,
        total_amount=total_amount,
        status=status_val,
        payment_status="Paid",
        delivery_status=status_desc.get(status_val, "Pending Confirmation")
    )
    db.add(new_order)
    db.flush()

    # Keep workbench queue in sync when walk-in orders start in production
    if status_val == "In Production":
        db.add(ProductionItem(
            order_id=new_order.id,
            product_name=new_order.product_name,
            quantity=new_order.quantity,
            completed_quantity=0,
            leather_required=round(2.5 * new_order.quantity, 1),
            sole_required=new_order.quantity,
            thread_required=round(0.2 * new_order.quantity, 1),
            status="In Progress",
            notes="Initiated from walk-in workshop order"
        ))

    db.commit()
    db.refresh(new_order)
    return new_order

@router.patch("/orders/{order_id}/status", response_model=OrderOut)
def update_order_status(
    order_id: int,
    status_in: OrderStatusUpdate,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    order.status = status_in.status
    order.updated_at = datetime.datetime.utcnow()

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

    # Workflow synchronization:
    # If order moves to "In Production", auto-register on production workbench if not already present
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
                notes="Initiated from Order management"
            )
            db.add(new_prod)

    # If marked Delivered, update delivery status
    if status_in.status == "Delivered" and order.delivery_item:
        order.delivery_item.status = "Delivered"
        order.delivery_item.delivered_at = datetime.datetime.utcnow()

    # If cancelled, close linked production and active delivery records so fleet stops fulfillment
    if status_in.status == "Cancelled":
        if order.production_item and order.production_item.status != "Completed":
            order.production_item.status = "Cancelled"
        if order.delivery_item and order.delivery_item.status not in ["Delivered", "Rejected"]:
            order.delivery_item.status = "Rejected"
            order.delivery_item.rejection_reason = "Order cancelled by workshop"

    db.commit()
    db.refresh(order)
    return order

@router.post("/orders/{order_id}/accept", response_model=OrderOut)
def accept_customer_order(
    order_id: int,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.status in ["Delivered", "Cancelled"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Order #{order.order_number} cannot be accepted from status '{order.status}'"
        )

    if order.payment_status in ["Pending", "Failed"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Order #{order.order_number} cannot be accepted until payment is completed (current payment status: '{order.payment_status}')."
        )

    order.status = "In Production"
    order.delivery_status = "Accepted by Bhanudas — In Handcrafted Production"
    order.updated_at = datetime.datetime.utcnow()

    # Automatically register into workbench queue with calculated Bill of Materials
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
            notes="Accepted by Bhanudas from Customer Order Stream"
        )
        db.add(new_prod)

    db.commit()
    db.refresh(order)
    return order

@router.post("/orders/{order_id}/reject", response_model=OrderOut)
def reject_customer_order(
    order_id: int,
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db)
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.status == "Delivered":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Order #{order.order_number} is already delivered and cannot be rejected"
        )

    order.status = "Cancelled"
    order.delivery_status = "Rejected by Workshop (Material Constraint / Capacity)"
    order.updated_at = datetime.datetime.utcnow()

    # If linked to production or delivery, mark Cancelled / Rejected
    prod = db.query(ProductionItem).filter(ProductionItem.order_id == order.id).first()
    if prod:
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
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    db.delete(order)
    db.commit()
    return {"message": f"Order #{order.order_number} deleted successfully"}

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

    for field, val in prod_in.dict(exclude_unset=True).items():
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
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    db.delete(product)
    db.commit()
    return {"message": "Product removed successfully"}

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

    for field, val in item_in.dict(exclude_unset=True).items():
        setattr(item, field, val)

    item.last_updated = datetime.datetime.utcnow()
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
    prod = db.query(ProductionItem).filter(ProductionItem.id == prod_id).first()
    if not prod:
        raise HTTPException(status_code=404, detail="Production record not found")

    if prod_in.completed_quantity is not None:
        prod.completed_quantity = prod_in.completed_quantity
    if prod_in.status is not None:
        prod.status = prod_in.status
        if prod_in.status == "Completed" and prod.order:
            prod.order.status = "Ready for Dispatch"
            prod.order.delivery_status = "Ready for Delivery Assignment"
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
        last_active_at=datetime.datetime.utcnow(),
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

    profile.last_active_at = datetime.datetime.utcnow()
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
