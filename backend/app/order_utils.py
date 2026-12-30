import json
import re
from typing import List, Optional, Tuple
from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from .models import Order, Payment, Product, ProductionItem
from .config import settings


SUPPORTED_PAYMENT_METHODS = ("ONLINE", "COD")
ALLOWED_INITIAL_OWNER_ORDER_STATUSES = ("Pending", "Confirmed", "In Production")


# ==============================================================================
# Canonical PostgreSQL Row-Locking Helpers
# ------------------------------------------------------------------------------
# Global lock acquisition order (strictly enforced to prevent AB-BA deadlocks):
#   1. Payment rows        (ordered by Payment.id ASC)
#   2. Order rows          (ordered by Order.id ASC)
#   3. ProductionItem / DeliveryItem rows (after parent Order)
#   4. Product rows        (via conditional SQL UPDATE inside locked Order tx)
# ==============================================================================

def lock_query(query, db: Session):
    """
    Apply `SELECT ... FOR UPDATE` on dialects that support row-level locking (e.g. PostgreSQL),
    combined with `populate_existing()` so ORM objects refresh from freshly locked DB rows.
    """
    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    q = query.populate_existing()
    if dialect_name == "sqlite":
        return q
    return q.with_for_update()


def lock_order_with_payments(
    db: Session,
    order_id: Optional[int] = None,
    *,
    order_number: Optional[str] = None,
    lock_sibling_orders: bool = False,
) -> Tuple[Order, List[Payment]]:
    """
    Acquire row locks in canonical order: Payment (id ASC) -> Order (id ASC).
    Raises HTTP 404 if the order does not exist, or HTTP 400 on malformed Payment.order_ids.
    """
    if order_id is not None:
        meta = db.query(Order.id, Order.customer_id).filter(Order.id == order_id).first()
    elif order_number is not None:
        meta = db.query(Order.id, Order.customer_id).filter(Order.order_number == order_number).first()
    else:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    if not meta:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    target_oid, customer_id = int(meta[0]), int(meta[1])

    # Step 1: Lock customer's Payment rows in ascending ID order
    locked_payments = (
        lock_query(
            db.query(Payment)
            .filter(Payment.customer_id == customer_id)
            .order_by(Payment.id.asc()),
            db,
        ).all()
    )

    # Identify all orders sharing any payment with target_oid when requested (e.g. multi-item COD)
    target_ids = {target_oid}
    if lock_sibling_orders:
        for p in locked_payments:
            ids = parse_strict_order_ids_or_400(p.order_ids, p.checkout_ref)
            if target_oid in ids:
                target_ids.update(ids)

    # Step 2: Lock Order row(s) in ascending ID order
    locked_orders = (
        lock_query(
            db.query(Order)
            .filter(Order.id.in_(sorted(target_ids)))
            .order_by(Order.id.asc()),
            db,
        ).all()
    )
    target_order = next((o for o in locked_orders if o.id == target_oid), None)
    if not target_order:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return target_order, locked_payments

# Explicit order lifecycle state machine (reusing existing model statuses only)
ORDER_TRANSITIONS = {
    "Pending": {"Confirmed", "In Production", "Ready for Dispatch", "Cancelled"},
    "Confirmed": {"In Production", "Ready for Dispatch", "Cancelled"},
    "In Production": {"Ready for Dispatch", "Cancelled"},
    "Ready for Dispatch": {"Assigned to Delivery", "Out for Delivery", "Cancelled"},
    "Assigned to Delivery": {"Ready for Dispatch", "Out for Delivery", "Cancelled"},
    "Out for Delivery": {"Delivered", "Ready for Dispatch", "Cancelled"},
    "Delivered": set(),   # Terminal — cannot be reopened or cancelled via ordinary status updates
    "Cancelled": set(),   # Terminal — cannot return to production or reopen
}

# Explicit delivery lifecycle state machine (reusing existing model statuses only)
DELIVERY_TRANSITIONS = {
    "Assigned": {"Accepted", "Picked Up"},
    "Accepted": {"Picked Up"},
    "Picked Up": {"Out for Delivery"},
    "Out for Delivery": {"Delivered"},
    "Delivered": set(),   # Terminal — prevents duplicate completion or reopening
    "Rejected": set(),    # Terminal — reassignment must go through Owner assignment service
}


def validate_order_transition(current_status: str, new_status: str) -> None:
    """Validate an order status change against ORDER_TRANSITIONS. Raises HTTP 400 on invalid transitions."""
    cur = (current_status or "").strip()
    nxt = (new_status or "").strip()
    if nxt not in ORDER_TRANSITIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown order status '{nxt}'. Allowed statuses: {', '.join(ORDER_TRANSITIONS.keys())}.",
        )
    if nxt == cur:
        return  # Idempotent no-op
    allowed = ORDER_TRANSITIONS.get(cur, set())
    if nxt not in allowed:
        if cur in ("Delivered", "Cancelled"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Order is in terminal status '{cur}' and cannot transition to '{nxt}'.",
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid order status transition from '{cur}' to '{nxt}'.",
        )


def validate_delivery_transition(current_status: str, new_status: str) -> None:
    """Validate a delivery status change against DELIVERY_TRANSITIONS. Raises HTTP 400 on invalid jumps."""
    cur = (current_status or "").strip()
    nxt = (new_status or "").strip()
    if nxt == "Rejected":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Use the dedicated /reject endpoint to decline a delivery assignment.",
        )
    if nxt not in ("Assigned", "Accepted", "Picked Up", "Out for Delivery", "Delivered"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid delivery status. Must be one of: Assigned, Accepted, Picked Up, Out for Delivery, Delivered.",
        )
    if cur == "Delivered":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Delivery is already marked 'Delivered' and cannot be updated or completed again.",
        )
    if cur == "Rejected":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Delivery was rejected and cannot be updated. Reassign via the workshop portal.",
        )
    if nxt == cur:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Delivery is already in status '{cur}'.",
        )
    allowed = DELIVERY_TRANSITIONS.get(cur, set())
    if nxt not in allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid delivery status transition from '{cur}' to '{nxt}'.",
        )


def validate_order_status_guards(order: Order, new_status: str) -> None:
    """
    Shared guard for Owner & Central order status PATCH endpoints:
    1. Enforce ORDER_TRANSITIONS (terminal Delivered/Cancelled cannot reopen).
    2. Prevent unpaid online orders (Pending/Failed) from advancing into fulfillment/Delivered.
       Legitimate COD orders (payment_status == 'COD') are unaffected.
    3. When marking Delivered, validate linked DeliveryItem lifecycle so Assigned/Rejected
       deliveries cannot jump straight to Delivered through an order status shortcut.
    """
    nxt = (new_status or "").strip()
    validate_order_transition(order.status, nxt)
    if nxt == order.status:
        return  # Idempotent no-op

    if (
        nxt in ("Confirmed", "In Production", "Ready for Dispatch", "Assigned to Delivery", "Out for Delivery", "Delivered")
        and order.payment_status in ("Pending", "Failed")
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Order #{order.order_number} cannot move to '{nxt}' while payment status is '{order.payment_status}'.",
        )

    if nxt == "Delivered" and order.delivery_item and order.delivery_item.status != "Delivered":
        validate_delivery_transition(order.delivery_item.status, "Delivered")


def parse_strict_order_ids(raw_order_ids: str) -> List[int]:
    """Parse Payment.order_ids strictly; raises ValueError on malformed/non-positive entries."""
    parsed = json.loads(raw_order_ids or "[]")
    if not isinstance(parsed, list):
        raise ValueError("order_ids must be a JSON list")
    result: List[int] = []
    for item in parsed:
        if isinstance(item, bool):
            raise ValueError("boolean is not a valid order ID")
        oid = int(item)
        if oid <= 0:
            raise ValueError("order ID must be positive")
        if oid not in result:
            result.append(oid)
    return result


_parse_strict_order_ids = parse_strict_order_ids


def parse_strict_order_ids_or_400(raw_order_ids: str, checkout_ref: str = "") -> List[int]:
    try:
        return parse_strict_order_ids(raw_order_ids)
    except (ValueError, TypeError):
        ref_label = f" '{checkout_ref}'" if checkout_ref else ""
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Payment record{ref_label} contains malformed order references.",
        )


def sync_order_status_change(
    db: Session,
    order: Order,
    new_status: str,
    *,
    cancel_reason: str = "Cancelled by Workshop",
    production_note: str = "Initiated from Order management",
    locked_payments: Optional[List[Payment]] = None,
) -> Order:
    """
    Shared validated order-status transition & synchronization helper.
    Caller must hold canonical locks (`lock_order_with_payments`) before calling.
    """
    from .database import utcnow_naive

    nxt = (new_status or "").strip()
    validate_order_status_guards(order, nxt)

    # True idempotent no-op: never overwrite delivered_at, updated_at, or delivery_status
    if nxt == order.status:
        return order

    # Prevent stale/inconsistent DeliveryItem states on manual status updates
    if nxt == "Out for Delivery" and order.delivery_item:
        if order.delivery_item.status in ("Assigned", "Accepted", "Rejected"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Order #{order.order_number} cannot move to 'Out for Delivery' while delivery "
                    f"status is '{order.delivery_item.status}'. Update delivery status via the delivery portal or reassign first."
                ),
            )

    was_cancelled = (order.status == "Cancelled")
    order.status = nxt
    order.updated_at = utcnow_naive()

    status_desc = {
        "Pending": "Awaiting Artisan Confirmation",
        "Confirmed": "Confirmed by Artisan",
        "In Production": "In Handcrafted Production",
        "Ready for Dispatch": "Ready for Dispatch / Pickup",
        "Assigned to Delivery": "Assigned to Delivery Fleet",
        "Out for Delivery": "Out for Delivery",
        "Delivered": "Delivered to Customer",
        "Cancelled": cancel_reason,
    }
    if nxt in status_desc:
        order.delivery_status = status_desc[nxt]

    if nxt == "In Production":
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
                        notes=production_note,
                    ))
                    db.flush()
            except IntegrityError:
                pass  # Concurrent request already inserted the unique ProductionItem row

    if nxt == "Ready for Dispatch" and order.delivery_item:
        if order.delivery_item.status not in ("Delivered", "Rejected"):
            order.delivery_item.status = "Rejected"
            order.delivery_item.rejection_reason = "Returned to dispatch queue by workshop"

    if nxt == "Delivered" and order.delivery_item:
        if order.delivery_item.status != "Delivered":
            order.delivery_item.status = "Delivered"
            order.delivery_item.delivered_at = utcnow_naive()

    if nxt == "Cancelled" and not was_cancelled:
        restore_stock_and_update_refund(
            db, order, reason=cancel_reason, locked_payments=locked_payments
        )
        if order.production_item and order.production_item.status != "Completed":
            order.production_item.status = "Cancelled"
        if order.delivery_item and order.delivery_item.status not in ("Delivered", "Rejected"):
            order.delivery_item.status = "Rejected"
            order.delivery_item.rejection_reason = cancel_reason

    return order


def reconcile_cod_payment_if_settled(
    payment: Payment,
    associated_orders: List[Order],
    now,
) -> bool:
    """
    Re-evaluate a shared COD_Pending Payment against its locked sibling orders.
    - Excludes legitimately Cancelled orders from outstanding COD obligations.
    - Marks Payment Paid and sets paid_at strictly once when all non-cancelled siblings are Paid.
    - Marks Payment Failed (Not_Required) when every associated order is Cancelled (zero cash owed).
    - Never marks Cancelled orders as Paid or overwrites an existing paid_at timestamp.
    """
    if payment.method != "COD" or payment.status != "COD_Pending":
        return False
    active_uncollected = [
        r for r in associated_orders
        if r.status != "Cancelled" and r.payment_status in ("COD", "Pending")
    ]
    has_paid = any(
        r.status != "Cancelled" and r.payment_status == "Paid"
        for r in associated_orders
    )
    if not active_uncollected and has_paid:
        payment.status = "Paid"
        payment.verified_via = "cod_collected"
        if payment.paid_at is None:
            payment.paid_at = now
        return True
    if associated_orders and not active_uncollected and not has_paid:
        payment.status = "Failed"
        payment.refund_status = "Not_Required"
        return True
    return False


def confirm_cod_payment_collected(
    db: Session,
    order: Order,
    *,
    locks_held: bool = False,
) -> dict:
    """
    Explicitly record Cash on Delivery collection on an order and evaluate any linked
    shared COD Payment row atomically under canonical row locks (`Payment` -> `Order`).
    - Never marks a shared Payment 'Paid' while any associated non-cancelled order stays 'COD'.
    - Fails closed (HTTP 400) if payment.order_ids contains invalid, missing, or cross-customer IDs.
    - Never downgrades an already Paid payment or creates duplicate Payment records.
    - Preserves original paid_at & verified_via on idempotent repeat calls.
    """
    from .database import utcnow_naive

    if not locks_held:
        # Step 1: Lock customer's Payment rows (id ASC), then all linked sibling Order rows (id ASC)
        order, all_customer_payments = lock_order_with_payments(
            db, order.id, lock_sibling_orders=True
        )
        customer_cod_payments = [p for p in all_customer_payments if p.method == "COD"]
    else:
        # Caller holds canonical Payment -> Order (+ siblings) locks; refresh state without adding new locks
        customer_cod_payments = (
            db.query(Payment)
            .filter(Payment.customer_id == order.customer_id, Payment.method == "COD")
            .order_by(Payment.id.asc())
            .populate_existing()
            .all()
        )
        target_refreshed = (
            db.query(Order).filter(Order.id == order.id).populate_existing().first()
        )
        if target_refreshed:
            order = target_refreshed

    if order.status == "Cancelled":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot record COD collection on a cancelled order.",
        )

    linked_cod_payments: List[Payment] = []
    for p in customer_cod_payments:
        ids = parse_strict_order_ids_or_400(p.order_ids, p.checkout_ref)
        if order.id in ids:
            linked_cod_payments.append(p)

    # Collect & lock all referenced Order IDs across linked COD payments before mutating anything
    all_ref_ids = {order.id}
    payment_id_lists = {}
    for p in linked_cod_payments:
        ids = parse_strict_order_ids_or_400(p.order_ids, p.checkout_ref)
        payment_id_lists[p.id] = ids
        all_ref_ids.update(ids)

    # Refresh already-locked sibling Order rows without issuing new FOR UPDATE when locks_held=True
    def _load_orders(ids_list: List[int]) -> List[Order]:
        q = db.query(Order).filter(Order.id.in_(sorted(ids_list))).order_by(Order.id.asc())
        return q.populate_existing().all() if locks_held else lock_query(q, db).all()

    locked_orders_by_id = {row.id: row for row in _load_orders(list(all_ref_ids))}
    if order.id in locked_orders_by_id:
        order = locked_orders_by_id[order.id]

    payment_orders_map = {}
    for p in linked_cod_payments:
        ids = payment_id_lists[p.id]
        rows = [locked_orders_by_id[i] for i in ids if i in locked_orders_by_id]
        if len(rows) != len(ids):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Payment record '{p.checkout_ref}' references missing order IDs.",
            )
        if any(r.customer_id != p.customer_id for r in rows):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Payment record '{p.checkout_ref}' references an order belonging to a different customer.",
            )
        payment_orders_map[p.id] = rows

    # Reject prepaid / non-COD orders unless already explicitly collected via COD
    if order.payment_status == "Paid":
        already_via_cod = any(
            p.verified_via == "cod_collected"
            or (p.status == "COD_Pending" and len(payment_orders_map[p.id]) > 1)
            for p in linked_cod_payments
        )
        if linked_cod_payments and already_via_cod:
            return {
                "cod_collected": True,
                "already_collected": True,
                "payment_status": "Paid",
                "shared_payment_status": linked_cod_payments[0].status,
            }
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This order is already paid and is not awaiting COD collection.",
        )

    if order.payment_status != "COD":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"COD collection cannot be confirmed for payment status '{order.payment_status}'.",
        )

    now = utcnow_naive()
    order.payment_status = "Paid"
    order.updated_at = now
    db.flush()

    # Re-read associated Order rows fresh after flush before deciding shared Payment status
    shared_status = None
    for p in linked_cod_payments:
        if p.status == "Paid":
            shared_status = "Paid"
            continue
        if p.status == "COD_Pending":
            associated = _load_orders(payment_id_lists[p.id])
            reconcile_cod_payment_if_settled(p, associated, now)
            shared_status = p.status

    return {
        "cod_collected": True,
        "already_collected": False,
        "payment_status": "Paid",
        "shared_payment_status": shared_status,
    }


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


def restore_stock_and_update_refund(
    db: Session,
    order: Order,
    reason: str = "",
    *,
    locked_payments: Optional[List[Payment]] = None,
) -> bool:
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
            # Expire any already-loaded Product instance in this Session to prevent stale .stock reads
            for obj in list(db.identity_map.values()):
                if isinstance(obj, Product) and obj.id == order.product_id:
                    db.expire(obj, ["stock"])
            order.stock_restored = True
            restored_now = True

    # Find linked payment records strictly (fail closed on malformed order_ids)
    payments = (
        locked_payments
        if locked_payments is not None
        else db.query(Payment)
        .filter(Payment.customer_id == order.customer_id)
        .order_by(Payment.id.asc())
        .all()
    )
    linked_payments: List[Payment] = []
    for p in payments:
        ids = parse_strict_order_ids_or_400(p.order_ids, p.checkout_ref)
        if order.id in ids:
            linked_payments.append(p)

    # Track refund_status strictly SEPARATELY from payment_status
    from .database import utcnow_naive

    if order.payment_status == "Paid":
        order.refund_status = "Refund_Pending"
        for p in linked_payments:
            if p.status == "Paid" and getattr(p, "refund_status", "None") != "Refunded":
                p.refund_status = "Refund_Pending"
    elif order.payment_status == "COD":
        # COD cancellations never generate fake refunds; re-evaluate shared COD payment
        # in case all remaining non-cancelled sibling orders are already collected.
        order.refund_status = "Not_Required"
        db.flush()
        now = utcnow_naive()
        for p in linked_payments:
            if p.method == "COD":
                p.refund_status = "Not_Required"
                if p.status == "COD_Pending":
                    ids = parse_strict_order_ids_or_400(p.order_ids, p.checkout_ref)
                    associated = (
                        lock_query(
                            db.query(Order)
                            .filter(Order.id.in_(sorted(ids)))
                            .order_by(Order.id.asc()),
                            db,
                        ).all()
                        if ids
                        else []
                    )
                    reconcile_cod_payment_if_settled(p, associated, now)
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
