"""
Canonical Order Creation & Global Idempotency Reservation Service.
Ensures:
1. One global uniqueness scope `(user_id, idempotency_key)` across ALL order creation routes.
2. Safe reservation state machine (`in_progress` -> `completed` | `failed` | `needs_reconciliation`)
   so concurrent retries never create duplicate internal orders or duplicate Razorpay orders.
3. Strict rejection of `payment_method="ONLINE"` on direct/legacy order routes.
"""
import hashlib
import json
import re
import time
from typing import Iterable, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import utcnow_naive
from .models import Order, OrderIdempotency, Payment, ProductionItem, Product, User
from .order_utils import (
    ALLOWED_INITIAL_OWNER_ORDER_STATUSES,
    atomic_reserve_stock,
    generate_unique_order_number,
    validate_payment_method,
    validate_product_size,
)


def _norm_text(val: Optional[str]) -> str:
    return re.sub(r"\s+", " ", str(val or "").strip()).lower()


def _norm_phone(val: Optional[str]) -> str:
    return re.sub(r"\D", "", str(val or ""))


def compute_order_fingerprint(
    *,
    payment_method: str,
    items: Iterable[dict],
    delivery_address: str,
    customer_phone: str = "",
    customer_note: str = "",
    customer_name: str = "",
    pincode: str = "",
) -> str:
    """
    Build a canonical SHA-256 fingerprint over all order-defining request fields.
    Ensures reusing the same Idempotency-Key with a modified payload returns HTTP 409.
    """
    norm_items = sorted(
        (
            {
                "product_id": int(it["product_id"]) if it.get("product_id") else None,
                "product_name": _norm_text(it.get("product_name")),
                "size": str(it.get("size") or "").strip(),
                "quantity": int(it.get("quantity") or 0),
            }
            for it in items
        ),
        key=lambda x: (x["product_id"] or 0, x["product_name"], x["size"], x["quantity"]),
    )
    canonical = {
        "payment_method": str(payment_method or "COD").strip().upper(),
        "items": norm_items,
        "delivery_address": _norm_text(delivery_address),
        "pincode": str(pincode or "").strip(),
        "customer_phone": _norm_phone(customer_phone),
        "customer_note": _norm_text(customer_note),
        "customer_name": _norm_text(customer_name),
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _assert_fingerprint_match(slot: OrderIdempotency, request_fingerprint: Optional[str]) -> None:
    if slot.request_fingerprint and request_fingerprint and slot.request_fingerprint != request_fingerprint:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key has already been used with a different request payload.",
        )


def parse_payment_order_ids(payment: Payment) -> list:
    try:
        raw = json.loads(payment.order_ids or "[]")
        return [int(x) for x in raw]
    except (ValueError, TypeError):
        return []


def reserve_idempotency_slot(
    db: Session,
    user_id: int,
    idem_key: Optional[str],
    route: str,
    checkout_ref: Optional[str] = None,
    request_fingerprint: Optional[str] = None,
    poll_seconds: float = 4.0,
) -> Tuple[str, Optional[int], Optional[OrderIdempotency]]:
    """
    Atomically acquire a global `(user_id, idempotency_key)` slot before mutating stock
    or calling external payment gateways (Razorpay).

    Returns `(outcome, slot_id, slot_row)` where `outcome` is:
      - "none": no idempotency key provided
      - "acquired": caller exclusively owns the in-progress lock
      - "reconcile": caller exclusively reclaimed a `needs_reconciliation` slot (reuse checkout_ref/provider_order_id!)
      - "replay": slot is already `completed`; caller must return the existing order/payment result
    """
    if not idem_key:
        return ("none", None, None)

    now = utcnow_naive()
    slot = OrderIdempotency(
        user_id=user_id,
        idempotency_key=idem_key,
        route=route,
        status="in_progress",
        request_fingerprint=request_fingerprint,
        checkout_ref=checkout_ref,
        created_at=now,
        updated_at=now,
    )
    db.add(slot)
    try:
        db.commit()
        db.refresh(slot)
        return ("acquired", slot.id, slot)
    except IntegrityError:
        db.rollback()

    deadline = time.monotonic() + poll_seconds
    while True:
        db.expire_all()
        existing = (
            db.query(OrderIdempotency)
            .filter(
                OrderIdempotency.user_id == user_id,
                OrderIdempotency.idempotency_key == idem_key,
            )
            .first()
        )
        if not existing:
            # Slot was deleted by a validation failure — try acquiring again once.
            retry_slot = OrderIdempotency(
                user_id=user_id,
                idempotency_key=idem_key,
                route=route,
                status="in_progress",
                request_fingerprint=request_fingerprint,
                checkout_ref=checkout_ref,
                created_at=utcnow_naive(),
                updated_at=utcnow_naive(),
            )
            db.add(retry_slot)
            try:
                db.commit()
                db.refresh(retry_slot)
                return ("acquired", retry_slot.id, retry_slot)
            except IntegrityError:
                db.rollback()
                continue

        _assert_fingerprint_match(existing, request_fingerprint)

        if existing.status == "completed":
            return ("replay", existing.id, existing)

        if existing.status == "needs_reconciliation":
            claimed = (
                db.query(OrderIdempotency)
                .filter(
                    OrderIdempotency.id == existing.id,
                    OrderIdempotency.status == "needs_reconciliation",
                )
                .update(
                    {
                        OrderIdempotency.status: "in_progress",
                        OrderIdempotency.updated_at: utcnow_naive(),
                    },
                    synchronize_session=False,
                )
            )
            db.commit()
            if claimed == 1:
                db.refresh(existing)
                return ("reconcile", existing.id, existing)

        elif existing.status == "failed":
            claimed = (
                db.query(OrderIdempotency)
                .filter(
                    OrderIdempotency.id == existing.id,
                    OrderIdempotency.status == "failed",
                )
                .update(
                    {
                        OrderIdempotency.status: "in_progress",
                        OrderIdempotency.checkout_ref: checkout_ref,
                        OrderIdempotency.provider_order_id: None,
                        OrderIdempotency.request_fingerprint: request_fingerprint,
                        OrderIdempotency.updated_at: utcnow_naive(),
                    },
                    synchronize_session=False,
                )
            )
            db.commit()
            if claimed == 1:
                db.refresh(existing)
                return ("acquired", existing.id, existing)

        if time.monotonic() >= deadline:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An order request with this Idempotency-Key is already in progress. Please retry shortly.",
            )
        time.sleep(0.08)


def release_idempotency_slot(db: Session, slot_id: Optional[int]) -> None:
    """Remove an uncommitted slot after pure validation failure so the user can fix input and retry."""
    if not slot_id:
        return
    try:
        db.rollback()
        db.query(OrderIdempotency).filter(
            OrderIdempotency.id == slot_id,
            OrderIdempotency.status == "in_progress",
        ).delete(synchronize_session=False)
        db.commit()
    except Exception:
        db.rollback()


def update_idempotency_slot(
    db: Session,
    slot_id: Optional[int],
    *,
    status_value: str,
    checkout_ref: Optional[str] = None,
    provider_order_id: Optional[str] = None,
    order_id: Optional[int] = None,
    payment_id: Optional[int] = None,
) -> None:
    if not slot_id:
        return
    updates = {
        OrderIdempotency.status: status_value,
        OrderIdempotency.updated_at: utcnow_naive(),
    }
    if checkout_ref is not None:
        updates[OrderIdempotency.checkout_ref] = checkout_ref
    if provider_order_id is not None:
        updates[OrderIdempotency.provider_order_id] = provider_order_id
    if order_id is not None:
        updates[OrderIdempotency.order_id] = order_id
    if payment_id is not None:
        updates[OrderIdempotency.payment_id] = payment_id
    db.query(OrderIdempotency).filter(OrderIdempotency.id == slot_id).update(
        updates, synchronize_session=False
    )
    db.commit()


def resolve_replayed_order(db: Session, slot: OrderIdempotency) -> Optional[Order]:
    """Return the original Order row for a completed global idempotency slot."""
    if slot.order_id:
        ord_row = db.query(Order).filter(Order.id == slot.order_id).first()
        if ord_row:
            return ord_row
    if slot.payment_id:
        pay_row = db.query(Payment).filter(Payment.id == slot.payment_id).first()
        if pay_row:
            ids = parse_payment_order_ids(pay_row)
            if ids:
                return db.query(Order).filter(Order.id == ids[0]).first()
    return None


def create_direct_cod_order(
    db: Session,
    *,
    actor: User,
    route: str,
    idem_key: Optional[str],
    product_id: Optional[int],
    product_name: Optional[str],
    size: str,
    quantity: int,
    payment_method: Optional[str],
    customer_id: int,
    customer_name: str,
    customer_phone: str,
    delivery_address: str,
    customer_note: str = "",
    status_val: str = "Pending",
    increment_profile_orders: bool = False,
    create_production_if_started: bool = False,
) -> Order:
    """
    Canonical order-creation workflow for all non-gateway (direct/legacy) routes:
    `/api/customer/orders`, `/api/orders`, and `/api/owner/orders`.
    Strictly blocks `payment_method="ONLINE"` so online orders always go through
    `POST /api/payments/create-order` with verified payment tracking.
    """
    method_norm = str(payment_method or "COD").strip().upper()
    fingerprint = compute_order_fingerprint(
        payment_method=method_norm,
        items=[{
            "product_id": product_id,
            "product_name": product_name if not product_id else "",
            "size": size,
            "quantity": quantity,
        }],
        delivery_address=delivery_address,
        customer_phone=customer_phone,
        customer_note=customer_note,
        customer_name=customer_name,
    )
    outcome, slot_id, slot = reserve_idempotency_slot(
        db, actor.id, idem_key, route, request_fingerprint=fingerprint
    )
    if outcome == "replay" and slot:
        existing = resolve_replayed_order(db, slot)
        if existing:
            return existing
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This Idempotency-Key was already used for a checkout whose order could not be loaded.",
        )
    if outcome == "reconcile" and slot:
        # Never create a duplicate direct order on top of an unresolved online Razorpay attempt.
        update_idempotency_slot(db, slot_id, status_value="needs_reconciliation")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This Idempotency-Key has an unresolved online payment checkout pending reconciliation. Retry POST /api/payments/create-order.",
        )

    try:
        method = validate_payment_method(payment_method or "COD")
        if method == "ONLINE":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Online payments must be initiated through POST /api/payments/create-order so payment verification is attached.",
            )
        if route == "owner_orders" and status_val not in ALLOWED_INITIAL_OWNER_ORDER_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid initial order status '{status_val}'. Allowed: {', '.join(ALLOWED_INITIAL_OWNER_ORDER_STATUSES)}.",
            )

        prod = None
        if product_id:
            prod = db.query(Product).filter(Product.id == product_id, Product.is_active == True).first()
        elif product_name:
            prod = db.query(Product).filter(Product.name.ilike(product_name.strip()), Product.is_active == True).first()

        if not prod:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product '{product_name or product_id}' not found or currently unavailable.",
            )

        validated_size = validate_product_size(prod, size)
        atomic_reserve_stock(db, prod, quantity)

        status_desc = {
            "Pending": "Awaiting Artisan Confirmation",
            "Confirmed": "Confirmed by Artisan",
            "In Production": "In Handcrafted Production",
            "Ready for Dispatch": "Ready for Dispatch / Pickup",
            "Assigned to Delivery": "Assigned to Delivery Fleet",
            "Out for Delivery": "Out for Delivery",
            "Delivered": "Delivered to Customer",
            "Cancelled": "Cancelled by Workshop",
        }

        new_order = Order(
            order_number=generate_unique_order_number(db),
            customer_id=customer_id,
            customer_name=customer_name,
            customer_phone=customer_phone,
            delivery_address=delivery_address,
            product_id=prod.id,
            product_name=prod.name,
            size=validated_size,
            quantity=quantity,
            unit_price=prod.price,
            total_amount=round(prod.price * quantity, 2),
            status=status_val,
            payment_status="COD",
            refund_status="None",
            stock_restored=False,
            delivery_status=status_desc.get(status_val, "Awaiting Artisan Confirmation"),
            customer_note=customer_note,
        )
        db.add(new_order)
        db.flush()

        if create_production_if_started and status_val == "In Production":
            db.add(ProductionItem(
                order_id=new_order.id,
                product_name=new_order.product_name,
                quantity=new_order.quantity,
                completed_quantity=0,
                leather_required=round(2.5 * new_order.quantity, 1),
                sole_required=new_order.quantity,
                thread_required=round(0.2 * new_order.quantity, 1),
                status="In Progress",
                notes="Initiated from walk-in workshop order",
            ))

        if increment_profile_orders and actor.profile:
            actor.profile.total_orders = (actor.profile.total_orders or 0) + 1

        if slot_id:
            db.query(OrderIdempotency).filter(OrderIdempotency.id == slot_id).update(
                {
                    OrderIdempotency.status: "completed",
                    OrderIdempotency.order_id: new_order.id,
                    OrderIdempotency.updated_at: utcnow_naive(),
                },
                synchronize_session=False,
            )

        db.commit()
        db.refresh(new_order)
        return new_order
    except HTTPException:
        release_idempotency_slot(db, slot_id)
        raise
    except Exception:
        db.rollback()
        update_idempotency_slot(db, slot_id, status_value="failed")
        raise
