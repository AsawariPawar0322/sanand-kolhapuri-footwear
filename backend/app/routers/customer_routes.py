from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy import func
from typing import List, Optional
import datetime

from ..database import get_db, utcnow_naive
from ..models import User, Product, Order, CustomerProfile, DeliveryItem, Payment, WishlistItem, ProductReview
from ..schemas import ProductOut, OrderItemCreate, OrderOut, CustomerProfileUpdate, ReviewCreate
from ..auth import require_roles, get_current_user, check_order_ownership
from ..config import settings
from ..order_service import create_direct_cod_order
from ..order_utils import (
    restore_stock_and_update_refund,
    validate_indian_pincode,
)

router = APIRouter(prefix="/customer", tags=["Customer Portal"])

# --- 1. Product Browsing ---
@router.get("/products", response_model=List[ProductOut])
def get_available_products(
    search: Optional[str] = None,
    category: Optional[str] = None,
    db: Session = Depends(get_db)
):
    query = db.query(Product).filter(Product.is_active == True)
    if search:
        query = query.filter(Product.name.ilike(f"%{search}%") | Product.design.ilike(f"%{search}%"))
    if category and category.lower() != "all":
        query = query.filter(Product.category == category)
    return query.all()

@router.get("/products/{product_id}", response_model=ProductOut)
def get_product_detail(product_id: int, db: Session = Depends(get_db)):
    product = db.query(Product).filter(Product.id == product_id, Product.is_active == True).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found or currently unavailable")
    return product

# --- 2. Customer Dashboard & Orders ---
@router.get("/dashboard")
def get_customer_dashboard(
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    orders = db.query(Order).filter(Order.customer_id == current_user.id).order_by(Order.created_at.desc()).all()
    active_orders = [o for o in orders if o.status not in ["Delivered", "Cancelled"]]
    delivered_orders = [o for o in orders if o.status == "Delivered"]

    return {
        "customer_name": current_user.name,
        "active_orders_count": len(active_orders),
        "delivered_orders_count": len(delivered_orders),
        "total_orders_count": len(orders),
        "recent_orders": orders[:4]
    }

@router.post("/orders", response_model=OrderOut)
def place_order(
    item_in: OrderItemCreate,
    request: Request,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    idem_key = (request.headers.get("Idempotency-Key") or "").strip()[:80] or None
    product_id = item_in.product_id
    product_name = item_in.product_name or "Handcrafted Kolhapuri Chappal"
    size = item_in.size or "8"
    quantity = item_in.quantity or 1

    if item_in.items and len(item_in.items) > 0:
        first_item = item_in.items[0]
        product_id = first_item.product_id or product_id
        product_name = first_item.product_name or product_name
        size = first_item.size or size
        quantity = first_item.quantity or quantity

    return create_direct_cod_order(
        db,
        actor=current_user,
        route="customer_orders",
        idem_key=idem_key,
        product_id=product_id,
        product_name=product_name,
        size=size,
        quantity=quantity,
        payment_method=item_in.payment_method or "COD",
        customer_id=current_user.id,
        customer_name=current_user.name,
        customer_phone=item_in.customer_phone or current_user.phone or "",
        delivery_address=item_in.delivery_address,
        customer_note=(item_in.customer_note or "").strip(),
        increment_profile_orders=True,
    )

@router.get("/my-orders", response_model=List[OrderOut])
def get_my_orders(
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    # Security: Customer can ONLY retrieve their own orders
    return db.query(Order).filter(Order.customer_id == current_user.id).order_by(Order.created_at.desc()).all()

@router.get("/orders/{order_id}", response_model=OrderOut)
def get_customer_order_detail(
    order_id: str,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    query = db.query(Order)
    if order_id.isdigit():
        order = query.filter(Order.id == int(order_id)).first()
    else:
        order = query.filter(Order.order_number == order_id).first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    # Resource-level authorization: ensure customer owns this order
    check_order_ownership(order, current_user)
    return order

# --- 3. Live Order Tracking ---
@router.get("/track/{order_number}")
def track_order(
    order_number: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    order = db.query(Order).filter(Order.order_number == order_number).first()
    if not order:
        raise HTTPException(status_code=404, detail=f"Order '{order_number}' not found")

    check_order_ownership(order, current_user)

    # Workflow steps mapping
    steps = [
        {"key": "Placed", "title": "Order Placed", "completed": True},
        {"key": "Confirmed", "title": "Confirmed by Artisan", "completed": order.status in ["Confirmed", "In Production", "Ready for Dispatch", "Assigned to Delivery", "Out for Delivery", "Delivered"]},
        {"key": "Production", "title": "In Handcrafted Production", "completed": order.status in ["In Production", "Ready for Dispatch", "Assigned to Delivery", "Out for Delivery", "Delivered"]},
        {"key": "Ready", "title": "Ready for Dispatch", "completed": order.status in ["Ready for Dispatch", "Assigned to Delivery", "Out for Delivery", "Delivered"]},
        {"key": "Dispatched", "title": "Out for Delivery", "completed": order.status in ["Out for Delivery", "Delivered"]},
        {"key": "Delivered", "title": "Delivered to Customer", "completed": order.status == "Delivered"}
    ]

    delivery_info = None
    if order.delivery_item:
        delivery_info = {
            "status": order.delivery_item.status,
            "delivery_code": order.delivery_item.delivery_code,
            "delivery_partner": order.delivery_item.delivery_man.name if order.delivery_item.delivery_man else "Workshop Fleet"
        }

    return {
        "order_number": order.order_number,
        "product_name": order.product_name,
        "quantity": order.quantity,
        "size": order.size,
        "total_amount": order.total_amount,
        "current_status": order.status,
        "delivery_status": order.delivery_status,
        "created_at": order.created_at.strftime("%d %b %Y, %I:%M %p"),
        "delivery_address": order.delivery_address,
        "steps": steps,
        "delivery": delivery_info
    }

# --- 4. Profile Management ---
@router.get("/profile")
def get_customer_profile(
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    profile = db.query(CustomerProfile).filter(CustomerProfile.user_id == current_user.id).first()
    return {
        "id": current_user.id,
        "name": current_user.name,
        "email": current_user.email,
        "phone": current_user.phone,
        "address": profile.address if profile else "",
        "city": profile.city if profile else "Kolhapur",
        "state": (getattr(profile, "state", None) or "Maharashtra") if profile else "Maharashtra",
        "pincode": profile.pincode if profile else "",
        "total_orders": profile.total_orders if profile else 0
    }

@router.put("/profile")
def update_customer_profile(
    profile_in: CustomerProfileUpdate,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    if profile_in.name:
        current_user.name = profile_in.name.strip()
    if profile_in.phone is not None:
        current_user.phone = profile_in.phone.strip()

    profile = db.query(CustomerProfile).filter(CustomerProfile.user_id == current_user.id).first()
    if not profile:
        profile = CustomerProfile(user_id=current_user.id)
        db.add(profile)

    if profile_in.address is not None:
        profile.address = profile_in.address.strip()
    if profile_in.city is not None:
        profile.city = profile_in.city.strip()
    if profile_in.state is not None:
        profile.state = profile_in.state.strip()
    if profile_in.pincode is not None:
        profile.pincode = validate_indian_pincode(profile_in.pincode)

    db.commit()
    return {"message": "Profile updated successfully"}

# --- 5. Cancel Pending Order (Restores Stock) ---
@router.post("/orders/{order_id}/cancel")
def cancel_pending_order(
    order_id: int,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    check_order_ownership(order, current_user)

    if order.status != "Pending":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Only Pending orders can be cancelled before crafting starts (current status: '{order.status}')."
        )

    order.status = "Cancelled"
    order.delivery_status = "Cancelled by Customer"
    order.updated_at = utcnow_naive()

    # Exact-once stock restoration & separate refund_status tracking
    restore_stock_and_update_refund(db, order, reason="Cancelled by Customer")
    refund_note = (
        " Refund is pending via Razorpay (5–7 business days)."
        if order.refund_status == "Refund_Pending"
        else ""
    )

    db.commit()
    db.refresh(order)
    return {
        "message": f"Order #{order.order_number} cancelled and stock restored.{refund_note}",
        "order_number": order.order_number,
        "status": order.status,
        "payment_status": order.payment_status,
        "refund_status": order.refund_status,
        "stock_restored": order.stock_restored,
    }

# --- 6. Order Receipt / Printable Invoice ---
@router.get("/orders/{order_id}/receipt")
def get_order_receipt(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    check_order_ownership(order, current_user)

    import json
    matched_payment = None
    payments = db.query(Payment).filter(Payment.customer_id == order.customer_id).order_by(Payment.created_at.desc()).all()
    for p in payments:
        try:
            ids = [int(x) for x in json.loads(p.order_ids or "[]")]
        except (ValueError, TypeError):
            ids = []
        if order.id in ids:
            matched_payment = {
                "checkout_ref": p.checkout_ref,
                "provider": p.provider,
                "method": p.method,
                "shipping_amount": getattr(p, "shipping_amount", 0.0) or 0.0,
                "payment_id": p.provider_payment_id or "",
                "status": p.status,
                "paid_at": p.paid_at.strftime("%d %b %Y, %I:%M %p") if p.paid_at else "",
            }
            break

    from ..config import settings
    return {
        "workshop": {
            "name": settings.PROJECT_NAME,
            "location": settings.WORKSHOP_ADDRESS,
            "email": settings.CONTACT_EMAIL,
            "phone": settings.CONTACT_PHONE,
        },
        "order": {
            "id": order.id,
            "order_number": order.order_number,
            "customer_name": order.customer_name,
            "customer_phone": order.customer_phone,
            "delivery_address": order.delivery_address,
            "product_name": order.product_name,
            "size": order.size,
            "quantity": order.quantity,
            "unit_price": order.unit_price,
            "total_amount": order.total_amount,
            "status": order.status,
            "payment_status": order.payment_status,
            "refund_status": getattr(order, "refund_status", "None") or "None",
            "delivery_status": order.delivery_status,
            "customer_note": order.customer_note or "",
            "created_at": order.created_at.strftime("%d %b %Y, %I:%M %p") if order.created_at else "",
        },
        "payment": matched_payment,
    }

# --- 7. Wishlist / Saved Pairs ---
@router.get("/wishlist")
def get_wishlist(
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    items = (
        db.query(WishlistItem)
        .filter(WishlistItem.user_id == current_user.id)
        .order_by(WishlistItem.created_at.desc())
        .all()
    )
    results = []
    for w in items:
        p = w.product
        if not p or not p.is_active:
            continue
        results.append({
            "wishlist_id": w.id,
            "product_id": p.id,
            "name": p.name,
            "design": p.design,
            "category": p.category,
            "material": p.material,
            "available_sizes": p.available_sizes,
            "price": p.price,
            "mrp": p.mrp,
            "stock": p.stock,
            "image_url": p.image_url,
            "description": p.description,
        })
    return results

@router.post("/wishlist/{product_id}")
def add_to_wishlist(
    product_id: int,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    prod = db.query(Product).filter(Product.id == product_id, Product.is_active == True).first()
    if not prod:
        raise HTTPException(status_code=404, detail="Product not found")

    existing = db.query(WishlistItem).filter(
        WishlistItem.user_id == current_user.id,
        WishlistItem.product_id == product_id
    ).first()
    if not existing:
        db.add(WishlistItem(user_id=current_user.id, product_id=product_id))
        db.commit()
    return {"saved": True, "product_id": product_id}

@router.delete("/wishlist/{product_id}")
def remove_from_wishlist(
    product_id: int,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    item = db.query(WishlistItem).filter(
        WishlistItem.user_id == current_user.id,
        WishlistItem.product_id == product_id
    ).first()
    if item:
        db.delete(item)
        db.commit()
    return {"saved": False, "product_id": product_id}

# --- 8. Verified Product Reviews & Star Ratings ---
@router.get("/products/{product_id}/reviews")
def get_product_reviews(product_id: int, db: Session = Depends(get_db)):
    rows = (
        db.query(ProductReview)
        .filter(ProductReview.product_id == product_id)
        .order_by(ProductReview.created_at.desc())
        .all()
    )
    count = len(rows)
    avg = round(sum(r.rating for r in rows) / count, 1) if count else 0.0
    return {
        "product_id": product_id,
        "average_rating": avg,
        "review_count": count,
        "reviews": [
            {
                "id": r.id,
                "rating": r.rating,
                "comment": r.comment or "",
                "customer_name": r.user.name if r.user else "Verified Buyer",
                "verified_purchase": bool(r.order_id),
                "created_at": r.created_at.strftime("%d %b %Y") if r.created_at else "",
            }
            for r in rows
        ],
    }

@router.post("/products/{product_id}/reviews")
def submit_product_review(
    product_id: int,
    review_in: ReviewCreate,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db)
):
    prod = db.query(Product).filter(Product.id == product_id).first()
    if not prod:
        raise HTTPException(status_code=404, detail="Product not found")

    delivered_order = (
        db.query(Order)
        .filter(
            Order.customer_id == current_user.id,
            Order.status == "Delivered",
            (Order.product_id == product_id) | (Order.product_name.ilike(prod.name)),
        )
        .order_by(Order.created_at.desc())
        .first()
    )
    if not delivered_order:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only customers with a delivered order for this pair can leave a verified review."
        )

    existing = db.query(ProductReview).filter(
        ProductReview.user_id == current_user.id,
        ProductReview.product_id == product_id,
    ).first()
    if existing:
        existing.rating = review_in.rating
        existing.comment = (review_in.comment or "").strip()
        existing.order_id = delivered_order.id
        existing.created_at = utcnow_naive()
        target = existing
    else:
        target = ProductReview(
            product_id=product_id,
            user_id=current_user.id,
            order_id=delivered_order.id,
            rating=review_in.rating,
            comment=(review_in.comment or "").strip(),
        )
        db.add(target)

    db.commit()
    db.refresh(target)
    return {
        "message": "Thank you! Your review has been published.",
        "review": {
            "id": target.id,
            "product_id": product_id,
            "rating": target.rating,
            "comment": target.comment,
            "verified_purchase": True,
        },
    }
