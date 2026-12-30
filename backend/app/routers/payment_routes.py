import base64
import datetime
import hashlib
import hmac
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import require_roles
from ..config import settings
from ..database import get_db, utcnow_naive
from ..models import Order, OrderIdempotency, Payment, PaymentWebhookEvent, Product, User
from ..order_service import (
    compute_order_fingerprint,
    release_idempotency_slot,
    reserve_idempotency_slot,
    resolve_replayed_order,
    update_idempotency_slot,
)
from ..order_utils import (
    atomic_reserve_stock,
    calculate_shipping_fee,
    generate_unique_order_number,
    lock_query,
    parse_strict_order_ids_or_400,
    restore_stock_and_update_refund,
    validate_indian_pincode,
    validate_payment_method,
    validate_product_size,
)
from ..schemas import PaymentCancelRequest, PaymentCreateRequest, PaymentVerifyRequest

router = APIRouter(prefix="/payments", tags=["Payments & Checkout"])


def _create_razorpay_order(amount_paise: int, receipt: str, notes: dict) -> dict:
    """Create a real Razorpay order using Razorpay REST API (no extra SDK required)."""
    url = "https://api.razorpay.com/v1/orders"
    creds = f"{settings.RAZORPAY_KEY_ID}:{settings.RAZORPAY_KEY_SECRET}".encode("utf-8")
    auth_header = base64.b64encode(creds).decode("ascii")
    payload = json.dumps({
        "amount": amount_paise,
        "currency": "INR",
        "receipt": receipt[:40],
        "notes": notes,
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Basic {auth_header}",
            "Content-Type": "application/json",
            "User-Agent": "ArtisanOS/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Payment gateway rejected order creation ({exc.code}): {body[:200]}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not reach payment gateway: {exc}",
        )


def _fetch_razorpay_payment(payment_id: str) -> dict:
    """Fetch authoritative payment status/amount/order from Razorpay REST API."""
    url = f"https://api.razorpay.com/v1/payments/{payment_id}"
    creds = f"{settings.RAZORPAY_KEY_ID}:{settings.RAZORPAY_KEY_SECRET}".encode("utf-8")
    auth_header = base64.b64encode(creds).decode("ascii")
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Basic {auth_header}", "User-Agent": "ArtisanOS/1.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not verify payment status with Razorpay ({exc.code}): {body[:160]}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not reach payment gateway for verification: {exc}",
        )


def _find_razorpay_order_by_receipt(
    receipt: str,
    expected_amount_paise: int,
    expected_currency: str = "INR",
    expected_order_id: Optional[str] = None,
) -> tuple:
    """
    Reconcile an ambiguous gateway timeout via official Razorpay Fetch All Orders API:
    GET https://api.razorpay.com/v1/orders?receipt=<receipt>&count=10

    Returns tri/quad-state tuple:
      - ("found", order_dict)      only when HTTP 200 and a unique item matches receipt, id, amount & currency
      - ("not_found", None)        only when HTTP 200 and zero items match receipt
      - ("mismatch", reason_str)   when matching receipt fails id, amount, currency, or uniqueness checks
      - ("error", reason_str)      on any network timeout, HTTP error, or malformed JSON (never treat as not_found!)
    """
    expected_receipt = receipt[:40]
    qs = urllib.parse.urlencode({"receipt": expected_receipt, "count": 10})
    url = f"https://api.razorpay.com/v1/orders?{qs}"
    creds = f"{settings.RAZORPAY_KEY_ID}:{settings.RAZORPAY_KEY_SECRET}".encode("utf-8")
    auth_header = base64.b64encode(creds).decode("ascii")
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Basic {auth_header}", "User-Agent": "ArtisanOS/1.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if getattr(resp, "status", 200) != 200:
                return ("error", f"Razorpay lookup returned HTTP {resp.status}.")
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return ("error", f"Razorpay reconciliation lookup failed: {exc}")

    items = data.get("items")
    if not isinstance(items, list):
        return ("error", "Razorpay reconciliation returned malformed response (missing items list).")

    matches = [it for it in items if isinstance(it, dict) and str(it.get("receipt") or "") == expected_receipt]
    if not matches:
        return ("not_found", None)
    if len(matches) > 1:
        return ("mismatch", f"Multiple Razorpay orders ({len(matches)}) matched receipt '{expected_receipt}'.")

    found = matches[0]
    oid = str(found.get("id") or "")
    if not oid.startswith("order_"):
        return ("mismatch", f"Razorpay order ID '{oid}' is invalid.")
    if expected_order_id and oid != expected_order_id:
        return ("mismatch", f"Razorpay order ID mismatch: expected '{expected_order_id}', got '{oid}'.")
    found_currency = str(found.get("currency") or "").upper()
    if found_currency != expected_currency.upper():
        return ("mismatch", f"Razorpay currency mismatch: expected '{expected_currency.upper()}', got '{found_currency}'.")
    try:
        found_amount = int(found.get("amount"))
    except (TypeError, ValueError):
        return ("mismatch", "Razorpay order returned invalid amount.")
    if found_amount != int(expected_amount_paise):
        return ("mismatch", f"Razorpay amount mismatch: expected {expected_amount_paise} paise, got {found_amount} paise.")

    return ("found", found)


def _verify_razorpay_signature(order_id: str, payment_id: str, signature: str) -> bool:
    if not (order_id and payment_id and signature and settings.RAZORPAY_KEY_SECRET):
        return False
    message = f"{order_id}|{payment_id}".encode("utf-8")
    expected = hmac.new(
        settings.RAZORPAY_KEY_SECRET.encode("utf-8"),
        message,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def _parse_order_ids(payment: Payment, *, strict: bool = False) -> List[int]:
    if strict:
        return parse_strict_order_ids_or_400(payment.order_ids, payment.checkout_ref)
    try:
        raw = json.loads(payment.order_ids or "[]")
        return [int(x) for x in raw]
    except (ValueError, TypeError):
        return []


def _serialize_orders(orders: List[Order]) -> List[dict]:
    return [
        {
            "id": o.id,
            "order_number": o.order_number,
            "product_name": o.product_name,
            "size": o.size,
            "quantity": o.quantity,
            "unit_price": o.unit_price,
            "total_amount": o.total_amount,
            "delivery_address": o.delivery_address or "",
            "customer_phone": o.customer_phone or "",
            "created_at": o.created_at.strftime("%d %b %Y, %I:%M %p") if o.created_at else "",
            "status": o.status,
            "payment_status": o.payment_status,
            "refund_status": getattr(o, "refund_status", "None") or "None",
            "stock_restored": bool(getattr(o, "stock_restored", False)),
            "delivery_status": o.delivery_status,
            "customer_note": o.customer_note or "",
        }
        for o in orders
    ]


def _serialize_payment(p: Payment) -> dict:
    return {
        "id": p.id,
        "checkout_ref": p.checkout_ref,
        "customer_id": p.customer_id,
        "provider": p.provider,
        "method": p.method,
        "provider_order_id": p.provider_order_id,
        "provider_payment_id": p.provider_payment_id,
        "amount": p.amount,
        "shipping_amount": getattr(p, "shipping_amount", 0.0) or 0.0,
        "subtotal": round(float(p.amount or 0.0) - float(getattr(p, "shipping_amount", 0.0) or 0.0), 2),
        "amount_paise": p.amount_paise,
        "currency": p.currency,
        "status": p.status,
        "refund_status": getattr(p, "refund_status", "None") or "None",
        "verified_via": p.verified_via,
        "idempotency_key": getattr(p, "idempotency_key", None),
        "order_ids": _parse_order_ids(p),
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "paid_at": p.paid_at.isoformat() if p.paid_at else None,
    }


def _mark_payment_paid(db: Session, payment: Payment, payment_id: str, signature: str, via: str) -> List[Order]:
    """Caller must hold row lock on `payment` before calling; locks linked Order rows in ascending ID order."""
    order_ids = sorted(_parse_order_ids(payment, strict=True))
    orders = (
        lock_query(db.query(Order).filter(Order.id.in_(order_ids)).order_by(Order.id.asc()), db).all()
        if order_ids
        else []
    )

    if payment.status == "Paid":
        return orders

    now = utcnow_naive()
    payment.status = "Paid"
    payment.provider_payment_id = payment_id or payment.provider_payment_id
    payment.provider_signature = signature or payment.provider_signature
    payment.verified_via = via
    payment.paid_at = now

    active_paid_count = 0
    for order in orders:
        if order.status == "Cancelled":
            # Never resurrect or mark a cancelled order Paid; flag reconciliation/refund required
            order.refund_status = "Refund_Pending"
            if payment.refund_status != "Refunded":
                payment.refund_status = "Refund_Pending"
        else:
            if order.payment_status != "Paid":
                order.payment_status = "Paid"
            active_paid_count += 1
            if order.status == "Pending":
                order.delivery_status = "Awaiting Artisan Confirmation"
        order.updated_at = now

    if active_paid_count > 0:
        customer = db.query(User).filter(User.id == payment.customer_id).first()
        if customer and customer.profile:
            customer.profile.total_orders = (customer.profile.total_orders or 0) + active_paid_count

    return orders


def _mark_payment_failed(db: Session, payment: Payment, reason: str) -> List[Order]:
    """Caller must hold row lock on `payment` before calling; locks linked Order rows in ascending ID order."""
    order_ids = sorted(_parse_order_ids(payment, strict=True))
    orders = (
        lock_query(db.query(Order).filter(Order.id.in_(order_ids)).order_by(Order.id.asc()), db).all()
        if order_ids
        else []
    )

    if payment.status in ("Paid", "Failed"):
        return orders

    payment.status = "Failed"
    for order in orders:
        if order.status == "Pending" and order.payment_status == "Pending":
            order.status = "Cancelled"
            order.delivery_status = reason or "Payment cancelled / failed"
            order.updated_at = utcnow_naive()
            restore_stock_and_update_refund(
                db, order, reason=reason or "Payment cancelled / failed", locked_payments=[payment]
            )

    return orders


@router.post("/create-order")
def create_checkout_order(
    payload: PaymentCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db),
):
    method = validate_payment_method(payload.payment_method)

    if method == "ONLINE" and settings.is_staging and settings.razorpay_is_live_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Live Razorpay keys (rzp_live_*) are blocked in staging. Configure Razorpay Test Mode keys (rzp_test_*) or use Cash on Delivery.",
        )

    if method == "ONLINE" and settings.payment_mode == "disabled":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Online payment gateway is not configured on this server. Set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET or choose Cash on Delivery.",
        )

    street = payload.delivery_address.strip()
    landmark = (payload.landmark or "").strip()
    area = (payload.area or "").strip()
    city = (payload.city or "").strip()
    state = (payload.state or "").strip()
    pincode = (payload.pincode or "").strip()
    if not pincode:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid 6-digit Indian PIN code.",
        )
    pincode = validate_indian_pincode(pincode)

    address_parts = [street]
    if landmark and landmark.lower() not in street.lower():
        address_parts.append(f"Near {landmark}" if not landmark.lower().startswith("near ") else landmark)
    if area and area.lower() not in street.lower():
        address_parts.append(area)
    if city and city.lower() not in street.lower():
        address_parts.append(city)
    if state and state.lower() not in street.lower():
        address_parts.append(state)
    address = ", ".join(p for p in address_parts if p)
    if pincode not in address:
        address = f"{address} - {pincode}"

    phone = (payload.customer_phone or current_user.phone or "").strip()
    if phone and len("".join(ch for ch in phone if ch.isdigit())) < 10:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please enter a valid 10-digit mobile number.",
        )
    customer_note = (payload.customer_note or "").strip()
    idem_key = (request.headers.get("Idempotency-Key") or payload.idempotency_key or "").strip()[:80] or None

    def _replay_existing(existing_pay: Payment) -> dict:
        existing_orders = db.query(Order).filter(Order.id.in_(_parse_order_ids(existing_pay))).all()
        return {
            "checkout_mode": "cod" if existing_pay.method == "COD" else ("razorpay" if existing_pay.provider == "razorpay" else "sandbox"),
            "key_id": settings.RAZORPAY_KEY_ID if existing_pay.provider == "razorpay" else "",
            "razorpay_order_id": existing_pay.provider_order_id or "",
            "amount_paise": existing_pay.amount_paise,
            "currency": existing_pay.currency,
            "customer": {"name": current_user.name, "email": current_user.email, "contact": phone},
            "payment": _serialize_payment(existing_pay),
            "orders": _serialize_orders(existing_orders),
            "idempotent_replay": True,
        }

    checkout_ref = f"CHK-{secrets.token_hex(6).upper()}"
    request_fingerprint = compute_order_fingerprint(
        payment_method=method,
        items=[
            {
                "product_id": it.product_id,
                "product_name": it.product_name if not it.product_id else "",
                "size": it.size,
                "quantity": it.quantity,
            }
            for it in payload.items
        ],
        delivery_address=address,
        pincode=pincode,
        customer_phone=phone,
        customer_note=customer_note,
        customer_name=current_user.name,
    )
    outcome, slot_id, slot = reserve_idempotency_slot(
        db,
        current_user.id,
        idem_key,
        "payments_create_order",
        checkout_ref=checkout_ref,
        request_fingerprint=request_fingerprint,
    )
    if outcome == "replay" and slot:
        if slot.payment_id:
            existing_pay = db.query(Payment).filter(Payment.id == slot.payment_id).first()
            if existing_pay:
                return _replay_existing(existing_pay)
        existing_ord = resolve_replayed_order(db, slot)
        if existing_ord:
            return {
                "checkout_mode": "existing_order",
                "payment": None,
                "orders": _serialize_orders([existing_ord]),
                "idempotent_replay": True,
            }
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This Idempotency-Key was already consumed, but the original record could not be loaded.",
        )

    is_reconcile = (outcome == "reconcile" and slot is not None)
    if is_reconcile and slot.checkout_ref:
        checkout_ref = slot.checkout_ref

    # Defense-in-depth fallback against older migrated Payment rows
    if idem_key and not is_reconcile:
        existing_pay = (
            db.query(Payment)
            .filter(Payment.customer_id == current_user.id, Payment.idempotency_key == idem_key)
            .first()
        )
        if existing_pay:
            update_idempotency_slot(
                db, slot_id, status_value="completed", payment_id=existing_pay.id
            )
            return _replay_existing(existing_pay)

    # Validate stock, size & resolve authoritative product prices from database
    resolved_items = []
    stock_requested = {}
    try:
        for item in payload.items:
            prod = None
            if item.product_id:
                prod = db.query(Product).filter(Product.id == item.product_id, Product.is_active == True).first()
            elif item.product_name:
                prod = db.query(Product).filter(Product.name.ilike(item.product_name.strip()), Product.is_active == True).first()

            if not prod:
                raise HTTPException(status_code=404, detail=f"Product '{item.product_name or item.product_id}' not found or unavailable.")

            validated_size = validate_product_size(prod, item.size)
            stock_requested[prod.id] = stock_requested.get(prod.id, 0) + item.quantity
            if prod.stock < stock_requested[prod.id]:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Only {prod.stock} pairs available in stock for '{prod.name}'.",
                )
            resolved_items.append((prod, validated_size, item.quantity))

        subtotal = round(sum(prod.price * qty for prod, _, qty in resolved_items), 2)
        shipping_amount = calculate_shipping_fee(subtotal)
        grand_total = round(subtotal + shipping_amount, 2)
        amount_paise = int(round(grand_total * 100))
        if amount_paise <= 0:
            raise HTTPException(status_code=400, detail="Order total must be greater than zero.")
    except HTTPException:
        if is_reconcile:
            update_idempotency_slot(db, slot_id, status_value="needs_reconciliation", checkout_ref=checkout_ref)
        else:
            release_idempotency_slot(db, slot_id)
        raise

    # Create Order rows & atomically reserve stock in SQL inside the transaction
    created_orders: List[Order] = []
    try:
        for prod, size, qty in resolved_items:
            atomic_reserve_stock(db, prod, qty)
            order_number = generate_unique_order_number(db)
            order = Order(
                order_number=order_number,
                customer_id=current_user.id,
                customer_name=current_user.name,
                customer_phone=phone,
                delivery_address=address,
                product_id=prod.id,
                product_name=prod.name,
                size=size,
                quantity=qty,
                unit_price=prod.price,
                total_amount=round(prod.price * qty, 2),
                status="Pending",
                payment_status="COD" if method == "COD" else "Pending",
                refund_status="None",
                stock_restored=False,
                delivery_status="Awaiting Artisan Confirmation" if method == "COD" else "Awaiting Payment",
                customer_note=customer_note,
            )
            db.add(order)
            db.flush()
            created_orders.append(order)
    except HTTPException:
        if is_reconcile:
            db.rollback()
            update_idempotency_slot(db, slot_id, status_value="needs_reconciliation", checkout_ref=checkout_ref)
        else:
            release_idempotency_slot(db, slot_id)
        raise

    order_ids_json = json.dumps([o.id for o in created_orders])

    if method == "COD":
        payment = Payment(
            checkout_ref=checkout_ref,
            customer_id=current_user.id,
            provider="cod",
            method="COD",
            amount=grand_total,
            shipping_amount=shipping_amount,
            amount_paise=amount_paise,
            currency="INR",
            status="COD_Pending",
            refund_status="None",
            verified_via="cod",
            idempotency_key=idem_key,
            order_ids=order_ids_json,
        )
        db.add(payment)
        db.flush()
        if slot_id:
            db.query(OrderIdempotency).filter(OrderIdempotency.id == slot_id).update(
                {
                    OrderIdempotency.status: "completed",
                    OrderIdempotency.payment_id: payment.id,
                    OrderIdempotency.order_id: created_orders[0].id,
                    OrderIdempotency.updated_at: utcnow_naive(),
                },
                synchronize_session=False,
            )
        if current_user.profile:
            current_user.profile.total_orders = (current_user.profile.total_orders or 0) + len(created_orders)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if idem_key:
                winner = db.query(Payment).filter(Payment.customer_id == current_user.id, Payment.idempotency_key == idem_key).first()
                if winner:
                    return _replay_existing(winner)
            raise
        except Exception:
            db.rollback()
            update_idempotency_slot(db, slot_id, status_value="failed")
            raise
        db.refresh(payment)
        return {
            "checkout_mode": "cod",
            "payment": _serialize_payment(payment),
            "orders": _serialize_orders(created_orders),
        }

    # ONLINE payment path — single reservation lock ensures at most ONE external Razorpay order
    provider_order_id = slot.provider_order_id if (is_reconcile and slot and slot.provider_order_id) else None
    if settings.payment_mode == "razorpay":
        if is_reconcile:
            # ALWAYS verify receipt/id/amount/currency against Razorpay before trusting or retrying create!
            lookup_status, lookup_payload = _find_razorpay_order_by_receipt(
                checkout_ref,
                expected_amount_paise=amount_paise,
                expected_currency="INR",
                expected_order_id=provider_order_id,
            )
            if lookup_status == "found":
                provider_order_id = lookup_payload["id"]
            elif lookup_status == "mismatch":
                db.rollback()
                update_idempotency_slot(
                    db, slot_id,
                    status_value="needs_reconciliation",
                    checkout_ref=checkout_ref,
                    provider_order_id=provider_order_id,
                )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Razorpay reconciliation mismatch: {lookup_payload}",
                )
            elif lookup_status == "error":
                db.rollback()
                update_idempotency_slot(
                    db, slot_id,
                    status_value="needs_reconciliation",
                    checkout_ref=checkout_ref,
                    provider_order_id=provider_order_id,
                )
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Could not safely verify existing Razorpay checkout ({lookup_payload}). Refusing to create a duplicate payment order.",
                )
            # Only lookup_status == "not_found" falls through to create a new Razorpay order
        if not provider_order_id:
            try:
                rzp_order = _create_razorpay_order(
                    amount_paise=amount_paise,
                    receipt=checkout_ref,
                    notes={
                        "checkout_ref": checkout_ref,
                        "customer_email": current_user.email,
                        "orders": ",".join(o.order_number for o in created_orders),
                    },
                )
                provider_order_id = rzp_order["id"]
            except HTTPException as exc:
                db.rollback()
                # 502 from network timeout/5xx is ambiguous — mark needs_reconciliation so retries look up receipt first
                ambiguous = (
                    "Could not reach payment gateway" in str(exc.detail)
                    or "(5" in str(exc.detail)
                )
                update_idempotency_slot(
                    db, slot_id,
                    status_value="needs_reconciliation" if ambiguous else "failed",
                    checkout_ref=checkout_ref,
                )
                raise
            except Exception:
                db.rollback()
                update_idempotency_slot(
                    db, slot_id, status_value="needs_reconciliation", checkout_ref=checkout_ref
                )
                raise
        # Persist provider_order_id immediately BEFORE committing final orders
        if slot_id:
            db.query(OrderIdempotency).filter(OrderIdempotency.id == slot_id).update(
                {
                    OrderIdempotency.provider_order_id: provider_order_id,
                    OrderIdempotency.checkout_ref: checkout_ref,
                    OrderIdempotency.updated_at: utcnow_naive(),
                },
                synchronize_session=False,
            )
        provider = "razorpay"
        checkout_mode = "razorpay"
        key_id = settings.RAZORPAY_KEY_ID
    else:
        provider = "razorpay_sandbox"
        provider_order_id = provider_order_id or f"order_sandbox_{secrets.token_hex(6)}"
        checkout_mode = "sandbox"
        key_id = ""

    payment = Payment(
        checkout_ref=checkout_ref,
        customer_id=current_user.id,
        provider=provider,
        method="ONLINE",
        provider_order_id=provider_order_id,
        amount=grand_total,
        shipping_amount=shipping_amount,
        amount_paise=amount_paise,
        currency="INR",
        status="Created",
        refund_status="None",
        idempotency_key=idem_key,
        order_ids=order_ids_json,
    )
    db.add(payment)
    db.flush()
    if slot_id:
        db.query(OrderIdempotency).filter(OrderIdempotency.id == slot_id).update(
            {
                OrderIdempotency.status: "completed",
                OrderIdempotency.payment_id: payment.id,
                OrderIdempotency.order_id: created_orders[0].id,
                OrderIdempotency.provider_order_id: provider_order_id,
                OrderIdempotency.updated_at: utcnow_naive(),
            },
            synchronize_session=False,
        )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idem_key:
            winner = db.query(Payment).filter(Payment.customer_id == current_user.id, Payment.idempotency_key == idem_key).first()
            if winner:
                return _replay_existing(winner)
        raise
    except Exception:
        db.rollback()
        update_idempotency_slot(
            db, slot_id,
            status_value="needs_reconciliation" if provider == "razorpay" else "failed",
            checkout_ref=checkout_ref,
            provider_order_id=provider_order_id if provider == "razorpay" else None,
        )
        raise
    db.refresh(payment)

    return {
        "checkout_mode": checkout_mode,
        "key_id": key_id,
        "razorpay_order_id": provider_order_id,
        "amount_paise": amount_paise,
        "currency": "INR",
        "customer": {
            "name": current_user.name,
            "email": current_user.email,
            "contact": phone,
        },
        "payment": _serialize_payment(payment),
        "orders": _serialize_orders(created_orders),
    }


def _record_capture_conflict(
    db: Session,
    payment: Payment,
    rzp_payment_id: str,
    *,
    event_type: str = "payment.late_capture_conflict",
) -> bool:
    """
    Durably record a distinct conflicting capture ID in PaymentWebhookEvent without
    overwriting provider_payment_id. Uses a nested savepoint so concurrent duplicate
    inserts roll back only the savepoint and leave the outer transaction valid.
    """
    conflict_key = f"late_cap:{payment.id}:{rzp_payment_id}"[:120]
    if db.query(PaymentWebhookEvent).filter(PaymentWebhookEvent.event_id == conflict_key).first():
        return False
    try:
        with db.begin_nested():
            db.add(PaymentWebhookEvent(event_id=conflict_key, event_type=event_type))
            db.flush()
        return True
    except IntegrityError:
        return False


def _record_late_capture(
    db: Session,
    payment: Payment,
    *,
    rzp_payment_id: str,
    signature: str,
    via: str,
) -> List[Order]:
    """
    Record a verified late payment capture after local cancellation/failure without
    resurrecting cancelled orders, marking them Paid, or initiating automatic refunds.
    Caller must hold row lock on `payment`.
    """
    order_ids = sorted(_parse_order_ids(payment, strict=True))
    locked_orders = (
        lock_query(db.query(Order).filter(Order.id.in_(order_ids)).order_by(Order.id.asc()), db).all()
        if order_ids
        else []
    )
    now = utcnow_naive()
    if not payment.provider_payment_id:
        payment.provider_payment_id = rzp_payment_id
    elif payment.provider_payment_id != rzp_payment_id:
        _record_capture_conflict(
            db, payment, rzp_payment_id, event_type="payment.late_capture_conflict"
        )
    if not payment.provider_signature:
        payment.provider_signature = signature
    if payment.verified_via not in ("webhook_late_capture", "verify_late_capture"):
        payment.verified_via = via
    if payment.paid_at is None:
        payment.paid_at = now
    if payment.refund_status != "Refunded":
        payment.refund_status = "Refund_Pending"
    for o in locked_orders:
        if o.status == "Cancelled" and o.refund_status != "Refunded":
            o.refund_status = "Refund_Pending"
    return locked_orders


def _parse_positive_paise_or_400(raw_val, label: str, max_paise: int) -> Optional[int]:
    if raw_val is None:
        return None
    if isinstance(raw_val, bool):
        raise HTTPException(status_code=400, detail=f"Invalid {label}.")
    try:
        val = int(raw_val)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"Invalid {label}.")
    if val <= 0 or val > int(max_paise):
        raise HTTPException(status_code=400, detail=f"{label.capitalize()} is invalid or exceeds captured amount.")
    return val


@router.post("/verify")
def verify_payment(
    payload: PaymentVerifyRequest,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db),
):
    # Pre-check unlocked so outbound Razorpay HTTPS verification never holds a FOR UPDATE lock
    pre_pay = db.query(Payment).filter(Payment.checkout_ref == payload.checkout_ref).first()
    if not pre_pay:
        raise HTTPException(status_code=404, detail="Payment record not found.")
    if pre_pay.customer_id != current_user.id:
        raise HTTPException(status_code=403, detail="Access forbidden: Not your payment record.")
    if pre_pay.status == "Paid":
        orders = db.query(Order).filter(Order.id.in_(_parse_order_ids(pre_pay, strict=True))).all()
        return {"verified": True, "payment": _serialize_payment(pre_pay), "orders": _serialize_orders(orders)}
    if pre_pay.status != "Created":
        raise HTTPException(status_code=400, detail=f"Payment cannot be verified from status '{pre_pay.status}'.")

    rzp_pay = None
    if pre_pay.provider == "razorpay":
        if not payload.razorpay_payment_id:
            raise HTTPException(status_code=400, detail="Missing Razorpay payment ID.")
        if payload.razorpay_order_id != pre_pay.provider_order_id:
            raise HTTPException(status_code=400, detail="Order ID mismatch during payment verification.")
        if not _verify_razorpay_signature(
            payload.razorpay_order_id,
            payload.razorpay_payment_id,
            payload.razorpay_signature,
        ):
            raise HTTPException(status_code=400, detail="Invalid Razorpay payment signature.")
        # Server-side verification via Razorpay API OUTSIDE row locks (up to 15s timeout)
        rzp_pay = _fetch_razorpay_payment(payload.razorpay_payment_id)
    elif pre_pay.provider == "razorpay_sandbox":
        if not settings.is_local_dev or not settings.DEMO_MODE:
            raise HTTPException(status_code=403, detail="Sandbox payment verification is disabled outside local development.")
    else:
        raise HTTPException(status_code=400, detail="Unsupported payment provider for verification.")

    # Acquire canonical row locks ONLY for the fast DB mutation phase: Payment -> Order (id ASC)
    payment = lock_query(
        db.query(Payment).filter(Payment.checkout_ref == payload.checkout_ref), db
    ).first()
    if not payment:
        raise HTTPException(status_code=404, detail="Payment record not found.")
    if payment.customer_id != current_user.id:
        raise HTTPException(status_code=403, detail="Access forbidden: Not your payment record.")
    if payment.status == "Paid":
        orders = db.query(Order).filter(Order.id.in_(_parse_order_ids(payment, strict=True))).all()
        return {"verified": True, "payment": _serialize_payment(payment), "orders": _serialize_orders(orders)}

    if payment.provider == "razorpay":
        if rzp_pay is None or rzp_pay.get("order_id") != payment.provider_order_id:
            raise HTTPException(status_code=400, detail="Gateway payment does not belong to this order.")
        if (rzp_pay.get("currency") or "").upper() != "INR" or rzp_pay.get("amount") is None or int(rzp_pay.get("amount")) != int(payment.amount_paise):
            raise HTTPException(status_code=400, detail="Gateway payment amount or currency mismatch.")
        if rzp_pay.get("status") not in ("authorized", "captured"):
            raise HTTPException(status_code=400, detail=f"Payment is not completed on Razorpay (status: {rzp_pay.get('status')}).")
        if payment.status == "Failed":
            # Order was cancelled concurrently while fetching Razorpay status — preserve verified capture evidence!
            orders = _record_late_capture(
                db,
                payment,
                rzp_payment_id=payload.razorpay_payment_id,
                signature=payload.razorpay_signature,
                via="verify_late_capture",
            )
            db.commit()
            db.refresh(payment)
            return {
                "verified": False,
                "reconciliation_required": True,
                "refund_status": payment.refund_status,
                "payment": _serialize_payment(payment),
                "orders": _serialize_orders(orders),
            }
        if payment.status != "Created":
            raise HTTPException(status_code=400, detail=f"Payment cannot be verified from status '{payment.status}'.")
        orders = _mark_payment_paid(
            db,
            payment,
            payment_id=payload.razorpay_payment_id,
            signature=payload.razorpay_signature,
            via="signature+api",
        )
    else:
        if payment.status != "Created":
            raise HTTPException(status_code=400, detail=f"Payment cannot be verified from status '{payment.status}'.")
        sandbox_pay_id = payload.razorpay_payment_id or f"pay_sandbox_{secrets.token_hex(6)}"
        orders = _mark_payment_paid(db, payment, payment_id=sandbox_pay_id, signature="sandbox", via="sandbox")

    db.commit()
    db.refresh(payment)
    return {"verified": True, "payment": _serialize_payment(payment), "orders": _serialize_orders(orders)}


@router.post("/cancel")
def cancel_payment(
    payload: PaymentCancelRequest,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db),
):
    # Lock Payment row first (canonical order: Payment -> Order)
    payment = lock_query(
        db.query(Payment).filter(Payment.checkout_ref == payload.checkout_ref), db
    ).first()
    if not payment:
        raise HTTPException(status_code=404, detail="Payment record not found.")

    if payment.customer_id != current_user.id:
        raise HTTPException(status_code=403, detail="Access forbidden: Not your payment record.")

    orders = _mark_payment_failed(db, payment, reason=payload.reason or "Payment cancelled by customer")
    db.commit()
    db.refresh(payment)
    return {"cancelled": True, "payment": _serialize_payment(payment), "orders": _serialize_orders(orders)}


@router.post("/webhook")
async def razorpay_webhook(request: Request, db: Session = Depends(get_db)):
    if not settings.RAZORPAY_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="Webhook secret not configured.")

    raw_body = await request.body()
    received_sig = request.headers.get("X-Razorpay-Signature", "")
    expected_sig = hmac.new(
        settings.RAZORPAY_WEBHOOK_SECRET.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    if not received_sig or not hmac.compare_digest(expected_sig, received_sig):
        raise HTTPException(status_code=400, detail="Invalid webhook signature.")

    event = json.loads(raw_body.decode("utf-8"))
    event_type = event.get("event", "")
    event_id = (request.headers.get("X-Razorpay-Event-Id") or hashlib.sha256(raw_body).hexdigest()).strip()[:120]

    # Idempotent webhook deduplication
    if db.query(PaymentWebhookEvent).filter(PaymentWebhookEvent.event_id == event_id).first():
        return {"status": "duplicate_ignored"}

    pay_entity = event.get("payload", {}).get("payment", {}).get("entity", {})
    refund_entity = event.get("payload", {}).get("refund", {}).get("entity", {})
    rzp_order_id = pay_entity.get("order_id", "")
    rzp_payment_id = pay_entity.get("id", "") or refund_entity.get("payment_id", "")

    # Lock Payment row first (canonical order: Payment -> Order)
    payment = None
    if rzp_order_id:
        payment = lock_query(
            db.query(Payment).filter(Payment.provider_order_id == rzp_order_id), db
        ).first()
    elif rzp_payment_id:
        payment = lock_query(
            db.query(Payment).filter(Payment.provider_payment_id == rzp_payment_id), db
        ).first()

    if not payment:
        return {"status": "not_found"}

    response_status = "ok"
    if event_type == "payment.captured":
        if not rzp_payment_id:
            raise HTTPException(status_code=400, detail="Missing captured payment ID in webhook payload.")
        if rzp_order_id and payment.provider_order_id and rzp_order_id != payment.provider_order_id:
            raise HTTPException(status_code=400, detail="Captured payment order ID mismatch.")
        captured_amount = pay_entity.get("amount")
        captured_currency = (pay_entity.get("currency") or "").upper()
        if captured_currency != "INR" or captured_amount is None or isinstance(captured_amount, bool):
            raise HTTPException(status_code=400, detail="Captured payment amount or currency missing/invalid.")
        try:
            captured_amount_int = int(captured_amount)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Captured payment amount is invalid.")
        if captured_amount_int != int(payment.amount_paise):
            raise HTTPException(status_code=400, detail="Captured payment amount or currency mismatch.")

        if payment.status == "Failed":
            _record_late_capture(
                db,
                payment,
                rzp_payment_id=rzp_payment_id,
                signature=received_sig,
                via="webhook_late_capture",
            )
            response_status = "reconciliation_required"
        elif payment.status == "Paid" and payment.provider_payment_id and payment.provider_payment_id != rzp_payment_id:
            # Distinct second capture arriving on an already-Paid payment: preserve original ID,
            # record durable capture conflict, and flag reconciliation/refund required.
            _record_capture_conflict(
                db, payment, rzp_payment_id, event_type="payment.duplicate_capture_conflict"
            )
            if payment.refund_status != "Refunded":
                payment.refund_status = "Refund_Pending"
            response_status = "reconciliation_required"
        else:
            _mark_payment_paid(db, payment, payment_id=rzp_payment_id, signature=received_sig, via="webhook")
    elif event_type == "payment.failed":
        _mark_payment_failed(db, payment, reason="Online payment failed")
    elif event_type in ("refund.processed", "payment.refunded"):
        # Only process refunds on genuine ONLINE payments that were captured/paid or flagged for late-capture refund
        if payment.method != "ONLINE":
            response_status = "ignored_non_online"
        elif payment.status != "Paid" and payment.refund_status != "Refund_Pending":
            response_status = "ignored_unpaid"
        else:
            # Verify payment identity strictly across refund.entity, payment.entity, and stored Payment row
            pay_ent_id = (pay_entity.get("id") or "").strip()
            rf_ent_pid = (refund_entity.get("payment_id") or "").strip()
            rf_id = (refund_entity.get("id") or "").strip()
            if pay_ent_id and rf_ent_pid and pay_ent_id != rf_ent_pid:
                raise HTTPException(status_code=400, detail="Refund payment_id does not match payment entity id.")
            if rzp_order_id and payment.provider_order_id and rzp_order_id != payment.provider_order_id:
                raise HTTPException(status_code=400, detail="Refund order ID mismatch.")
            effective_pid = pay_ent_id or rf_ent_pid
            if effective_pid and payment.provider_payment_id and effective_pid != payment.provider_payment_id:
                raise HTTPException(status_code=400, detail="Refund payment_id does not match stored payment record.")

            # Validate currency on BOTH refund.entity and payment.entity whenever present
            rf_currency = (refund_entity.get("currency") or "").strip().upper()
            pay_currency = (pay_entity.get("currency") or "").strip().upper()
            if (rf_currency and rf_currency != "INR") or (pay_currency and pay_currency != "INR"):
                raise HTTPException(status_code=400, detail="Refund currency mismatch.")

            # Validate provider status establishes a completed refund
            rf_status = (refund_entity.get("status") or "").strip().lower()
            pay_status = (pay_entity.get("status") or "").strip().lower()
            pay_rf_status = (pay_entity.get("refund_status") or "").strip().lower()
            if event_type == "refund.processed":
                status_ok = (rf_status == "processed")
            else:
                status_ok = (pay_status == "refunded" or pay_rf_status in ("full", "partial") or rf_status == "processed")

            if not status_ok:
                response_status = "ignored_refund_not_processed"
            else:
                # Use event-type-specific dedup keys so refund.processed never suppresses payment.refunded
                if rf_id:
                    rf_dedup_key = f"rfnd:{event_type}:{rf_id}"[:120]
                    if db.query(PaymentWebhookEvent).filter(PaymentWebhookEvent.event_id == rf_dedup_key).first():
                        return {"status": "duplicate_ignored"}
                else:
                    rf_dedup_key = None

                # Distinguish individual refund.entity.amount vs cumulative payment.entity.amount_refunded
                ind_amount_int = _parse_positive_paise_or_400(
                    refund_entity.get("amount"), "refund amount", int(payment.amount_paise)
                )
                cum_amount_int = _parse_positive_paise_or_400(
                    pay_entity.get("amount_refunded"), "cumulative refunded amount", int(payment.amount_paise)
                )

                order_ids = sorted(_parse_order_ids(payment, strict=True))
                locked_orders = (
                    lock_query(db.query(Order).filter(Order.id.in_(order_ids)).order_by(Order.id.asc()), db).all()
                    if order_ids
                    else []
                )

                # NEVER infer a full refund merely because there is 1 order or missing amounts.
                # Prefer cumulative payment.entity.amount_refunded per Razorpay's webhook schema.
                if cum_amount_int is not None:
                    is_full_refund = (cum_amount_int == int(payment.amount_paise) and pay_rf_status != "partial")
                    has_amount_evidence = True
                elif ind_amount_int is not None:
                    is_full_refund = (ind_amount_int == int(payment.amount_paise) and pay_rf_status != "partial")
                    has_amount_evidence = True
                else:
                    is_full_refund = False
                    has_amount_evidence = False

                if is_full_refund:
                    payment.refund_status = "Refunded"
                    for o in locked_orders:
                        o.refund_status = "Refunded"
                else:
                    if payment.refund_status != "Refunded":
                        payment.refund_status = "Refund_Pending"
                    response_status = "partial_refund_pending" if has_amount_evidence else "refund_pending_unverified"

                if rf_dedup_key:
                    db.add(PaymentWebhookEvent(event_id=rf_dedup_key, event_type=f"{event_type}.id"))

    db.add(PaymentWebhookEvent(event_id=event_id, event_type=event_type))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"status": "duplicate_ignored"}

    return {"status": response_status}


@router.get("/my")
def get_my_payments(
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db),
):
    rows = db.query(Payment).filter(Payment.customer_id == current_user.id).order_by(Payment.created_at.desc()).all()
    return [_serialize_payment(p) for p in rows]


@router.get("/all")
def get_all_payments(
    current_user: User = Depends(require_roles("OWNER")),
    db: Session = Depends(get_db),
):
    rows = db.query(Payment).order_by(Payment.created_at.desc()).all()
    return [_serialize_payment(p) for p in rows]
