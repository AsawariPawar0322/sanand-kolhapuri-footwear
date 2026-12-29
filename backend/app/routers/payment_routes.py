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


def _restore_order_stock(db: Session, order: Order) -> None:
    if order.product_id:
        prod = db.query(Product).filter(Product.id == order.product_id).first()
        if prod:
            prod.stock += order.quantity


def _parse_order_ids(payment: Payment) -> List[int]:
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
    order_ids = _parse_order_ids(payment)
    orders = db.query(Order).filter(Order.id.in_(order_ids)).all() if order_ids else []

    if payment.status == "Paid":
        return orders

    payment.status = "Paid"
    payment.provider_payment_id = payment_id or payment.provider_payment_id
    payment.provider_signature = signature or payment.provider_signature
    payment.verified_via = via
    payment.paid_at = utcnow_naive()

    for order in orders:
        if order.payment_status != "Paid":
            order.payment_status = "Paid"
        if order.status == "Pending":
            order.delivery_status = "Awaiting Artisan Confirmation"
        order.updated_at = utcnow_naive()

    customer = db.query(User).filter(User.id == payment.customer_id).first()
    if customer and customer.profile:
        customer.profile.total_orders = (customer.profile.total_orders or 0) + len(orders)

    return orders


def _mark_payment_failed(db: Session, payment: Payment, reason: str) -> List[Order]:
    order_ids = _parse_order_ids(payment)
    orders = db.query(Order).filter(Order.id.in_(order_ids)).all() if order_ids else []

    if payment.status in ("Paid", "Failed"):
        return orders

    payment.status = "Failed"
    for order in orders:
        if order.status == "Pending" and order.payment_status == "Pending":
            order.status = "Cancelled"
            order.delivery_status = reason or "Payment cancelled / failed"
            order.updated_at = utcnow_naive()
            restore_stock_and_update_refund(db, order, reason=reason or "Payment cancelled / failed")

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


@router.post("/verify")
def verify_payment(
    payload: PaymentVerifyRequest,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db),
):
    payment = db.query(Payment).filter(Payment.checkout_ref == payload.checkout_ref).first()
    if not payment:
        raise HTTPException(status_code=404, detail="Payment record not found.")

    if payment.customer_id != current_user.id:
        raise HTTPException(status_code=403, detail="Access forbidden: Not your payment record.")

    if payment.status == "Paid":
        orders = db.query(Order).filter(Order.id.in_(_parse_order_ids(payment))).all()
        return {"verified": True, "payment": _serialize_payment(payment), "orders": _serialize_orders(orders)}

    if payment.status != "Created":
        raise HTTPException(status_code=400, detail=f"Payment cannot be verified from status '{payment.status}'.")

    if payment.provider == "razorpay":
        if not payload.razorpay_payment_id:
            raise HTTPException(status_code=400, detail="Missing Razorpay payment ID.")
        if payload.razorpay_order_id != payment.provider_order_id:
            raise HTTPException(status_code=400, detail="Order ID mismatch during payment verification.")
        if not _verify_razorpay_signature(
            payload.razorpay_order_id,
            payload.razorpay_payment_id,
            payload.razorpay_signature,
        ):
            raise HTTPException(status_code=400, detail="Invalid Razorpay payment signature.")
        # Server-side verification of amount, currency, order link, and capture status via Razorpay API
        rzp_pay = _fetch_razorpay_payment(payload.razorpay_payment_id)
        if rzp_pay.get("order_id") != payment.provider_order_id:
            raise HTTPException(status_code=400, detail="Gateway payment does not belong to this order.")
        if (rzp_pay.get("currency") or "").upper() != "INR" or int(rzp_pay.get("amount") or -1) != int(payment.amount_paise):
            raise HTTPException(status_code=400, detail="Gateway payment amount or currency mismatch.")
        if rzp_pay.get("status") not in ("authorized", "captured"):
            raise HTTPException(status_code=400, detail=f"Payment is not completed on Razorpay (status: {rzp_pay.get('status')}).")
        orders = _mark_payment_paid(
            db,
            payment,
            payment_id=payload.razorpay_payment_id,
            signature=payload.razorpay_signature,
            via="signature+api",
        )
    elif payment.provider == "razorpay_sandbox":
        if not settings.is_local_dev or not settings.DEMO_MODE:
            raise HTTPException(status_code=403, detail="Sandbox payment verification is disabled outside local development.")
        sandbox_pay_id = payload.razorpay_payment_id or f"pay_sandbox_{secrets.token_hex(6)}"
        orders = _mark_payment_paid(db, payment, payment_id=sandbox_pay_id, signature="sandbox", via="sandbox")
    else:
        raise HTTPException(status_code=400, detail="Unsupported payment provider for verification.")

    db.commit()
    db.refresh(payment)
    return {"verified": True, "payment": _serialize_payment(payment), "orders": _serialize_orders(orders)}


@router.post("/cancel")
def cancel_payment(
    payload: PaymentCancelRequest,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db),
):
    payment = db.query(Payment).filter(Payment.checkout_ref == payload.checkout_ref).first()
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

    payment = None
    if rzp_order_id:
        payment = db.query(Payment).filter(Payment.provider_order_id == rzp_order_id).first()
    elif rzp_payment_id:
        payment = db.query(Payment).filter(Payment.provider_payment_id == rzp_payment_id).first()

    if not payment:
        return {"status": "not_found"}

    if event_type == "payment.captured":
        if payment.status == "Failed":
            return {"status": "ignored_cancelled"}
        captured_amount = pay_entity.get("amount")
        captured_currency = (pay_entity.get("currency") or "INR").upper()
        if captured_currency != "INR" or (captured_amount is not None and int(captured_amount) != int(payment.amount_paise)):
            raise HTTPException(status_code=400, detail="Captured payment amount or currency mismatch.")
        _mark_payment_paid(db, payment, payment_id=rzp_payment_id, signature=received_sig, via="webhook")
    elif event_type == "payment.failed":
        _mark_payment_failed(db, payment, reason="Online payment failed")
    elif event_type == "refund.processed":
        # Only mark Refunded after verified provider webhook confirmation
        payment.refund_status = "Refunded"
        order_ids = _parse_order_ids(payment)
        for o in (db.query(Order).filter(Order.id.in_(order_ids)).all() if order_ids else []):
            o.refund_status = "Refunded"

    db.add(PaymentWebhookEvent(event_id=event_id, event_type=event_type))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"status": "duplicate_ignored"}

    return {"status": "ok"}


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
