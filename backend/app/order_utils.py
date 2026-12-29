import json
import re
from typing import List
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from .models import Order, Payment, Product
from .config import settings


SUPPORTED_PAYMENT_METHODS = ("ONLINE", "COD")


def generate_unique_order_number(db: Session) -> str:
    """
    Generate a strictly unique, sequential order number (e.g. ORD-105, ORD-106, ...).
    """
    all_order_numbers = db.query(Order.order_number).all()
    max_num = 100
    for (num_str,) in all_order_numbers:
        if num_str and num_str.startswith("ORD-"):
            try:
                val = int(num_str.split("-")[1])
                if val > max_num:
                    max_num = val
            except (ValueError, IndexError):
                pass

    next_num = max_num + 1
    while db.query(Order).filter(Order.order_number == f"ORD-{next_num}").first():
        next_num += 1

    return f"ORD-{next_num}"


def get_valid_sizes(product: Product) -> List[str]:
    return [s.strip() for s in str(product.available_sizes or "").split(",") if s.strip()]


def validate_product_size(product: Product, requested_size: str) -> str:
    """Reject missing or invalid sizes against the authoritative product record."""
    size_clean = str(requested_size or "").strip()
    valid_sizes = get_valid_sizes(product)
    if not size_clean:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Please select a valid UK size for '{product.name}' ({', '.join(valid_sizes)}).",
        )
    if valid_sizes and size_clean not in valid_sizes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Size '{size_clean}' is not available for '{product.name}'. Available sizes: {', '.join(valid_sizes)}.",
        )
    return size_clean


def validate_indian_pincode(pincode: str) -> str:
    clean = str(pincode or "").strip()
    if clean and not re.match(r"^[1-9]\d{5}$", clean):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid 6-digit Indian PIN code.",
        )
    return clean


def validate_payment_method(method: str) -> str:
    clean = str(method or "COD").strip().upper()
    if clean not in SUPPORTED_PAYMENT_METHODS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported payment method '{method}'. Allowed: ONLINE, COD.",
        )
    if clean == "COD" and not settings.COD_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cash on Delivery is currently disabled.",
        )
    return clean


def calculate_shipping_fee(subtotal: float) -> float:
    fee = max(0.0, float(settings.STANDARD_SHIPPING_FEE or 0.0))
    if fee <= 0.0:
        return 0.0
    threshold = float(settings.FREE_SHIPPING_THRESHOLD or 0.0)
    if threshold > 0.0 and subtotal >= threshold:
        return 0.0
    return round(fee, 2)


def atomic_reserve_stock(db: Session, product: Product, quantity: int) -> None:
    """
    Conditionally decrement stock in SQL so concurrent checkouts cannot oversell below 0.
    Raises HTTP 400 if insufficient stock remains.
    """
    if quantity <= 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Quantity must be greater than zero.")
    updated = (
        db.query(Product)
        .filter(Product.id == product.id, Product.is_active == True, Product.stock >= quantity)
        .update({Product.stock: Product.stock - quantity}, synchronize_session=False)
    )
    if updated != 1:
        db.refresh(product)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Only {product.stock} pairs available in stock for '{product.name}'.",
        )
    db.expire(product, ["stock"])


def restore_stock_and_update_refund(db: Session, order: Order, reason: str = "") -> bool:
    """
    Restore reserved stock EXACTLY ONCE per order using `order.stock_restored`,
    and record `refund_status` separately from `payment_status`.
    Never marks a refund as completed ('Refunded') without provider webhook confirmation.
    """
    restored_now = False
    if not getattr(order, "stock_restored", False) and order.product_id:
        marked = (
            db.query(Order)
            .filter(Order.id == order.id, Order.stock_restored == False)
            .update({Order.stock_restored: True}, synchronize_session=False)
        )
        if marked == 1:
            db.query(Product).filter(Product.id == order.product_id).update(
                {Product.stock: Product.stock + order.quantity},
                synchronize_session=False,
            )
            order.stock_restored = True
            restored_now = True

    # Find linked payment records
    linked_payments: List[Payment] = []
    payments = db.query(Payment).filter(Payment.customer_id == order.customer_id).all()
    for p in payments:
        try:
            ids = [int(x) for x in json.loads(p.order_ids or "[]")]
        except (ValueError, TypeError):
            ids = []
        if order.id in ids:
            linked_payments.append(p)

    # Track refund_status strictly SEPARATELY from payment_status
    if order.payment_status == "Paid":
        order.refund_status = "Refund_Pending"
        for p in linked_payments:
            if p.status == "Paid" and getattr(p, "refund_status", "None") != "Refunded":
                p.refund_status = "Refund_Pending"
    elif order.payment_status == "COD":
        # COD cancellations never generate fake refunds
        order.refund_status = "Not_Required"
        for p in linked_payments:
            if p.method == "COD":
                p.refund_status = "Not_Required"
    else:
        # Unpaid Pending/Failed online checkout — mark payment Failed, no refund required
        order.payment_status = "Failed"
        order.refund_status = "Not_Required"
        for p in linked_payments:
            if p.status == "Created":
                p.status = "Failed"
                p.refund_status = "Not_Required"

    if reason and not order.delivery_status:
        order.delivery_status = reason

    return restored_now
