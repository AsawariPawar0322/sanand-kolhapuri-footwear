import base64
import datetime
import hashlib
import hmac
import json
import secrets
import urllib.error
import urllib.request
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from ..auth import require_roles
from ..config import settings
from ..database import get_db
from ..models import Order, Payment, Product, User
from ..order_utils import generate_unique_order_number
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
            "status": o.status,
            "payment_status": o.payment_status,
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
        "amount_paise": p.amount_paise,
        "currency": p.currency,
        "status": p.status,
        "verified_via": p.verified_via,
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
    payment.paid_at = datetime.datetime.utcnow()

    for order in orders:
        if order.payment_status != "Paid":
            order.payment_status = "Paid"
        if order.status == "Pending":
            order.delivery_status = "Awaiting Artisan Confirmation"
        order.updated_at = datetime.datetime.utcnow()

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
            order.payment_status = "Failed"
            order.delivery_status = reason or "Payment cancelled / failed"
            order.updated_at = datetime.datetime.utcnow()
            _restore_order_stock(db, order)

    return orders


@router.post("/create-order")
def create_checkout_order(
    payload: PaymentCreateRequest,
    current_user: User = Depends(require_roles("CUSTOMER")),
    db: Session = Depends(get_db),
):
    method = payload.payment_method.upper().strip()
    if method not in ("ONLINE", "COD"):
        raise HTTPException(status_code=400, detail="Invalid payment_method. Use 'ONLINE' or 'COD'.")

    if method == "COD" and not settings.COD_ENABLED:
        raise HTTPException(status_code=400, detail="Cash on Delivery is currently disabled.")

    if method == "ONLINE" and settings.payment_mode == "disabled":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Online payment gateway is not configured on this server. Set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET or choose Cash on Delivery.",
        )

    address = payload.delivery_address.strip()
    phone = (payload.customer_phone or current_user.phone or "").strip()
    customer_note = (payload.customer_note or "").strip()

    # Validate stock & resolve authoritative product prices from database
    resolved_items = []
    stock_requested = {}
    for item in payload.items:
        prod = None
        if item.product_id:
            prod = db.query(Product).filter(Product.id == item.product_id, Product.is_active == True).first()
        elif item.product_name:
            prod = db.query(Product).filter(Product.name.ilike(item.product_name.strip()), Product.is_active == True).first()

        if not prod:
            raise HTTPException(status_code=404, detail=f"Product '{item.product_name or item.product_id}' not found or unavailable.")

        stock_requested[prod.id] = stock_requested.get(prod.id, 0) + item.quantity
        if prod.stock < stock_requested[prod.id]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only {prod.stock} pairs available in stock for '{prod.name}'.",
            )
        resolved_items.append((prod, str(item.size or "8").strip(), item.quantity))

    grand_total = round(sum(prod.price * qty for prod, _, qty in resolved_items), 2)
    amount_paise = int(round(grand_total * 100))
    if amount_paise <= 0:
        raise HTTPException(status_code=400, detail="Order total must be greater than zero.")

    checkout_ref = f"CHK-{secrets.token_hex(6).upper()}"

    # Create Order rows & reserve stock atomically
    created_orders: List[Order] = []
    for prod, size, qty in resolved_items:
        prod.stock -= qty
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
            delivery_status="Awaiting Artisan Confirmation" if method == "COD" else "Awaiting Payment",
            customer_note=customer_note,
        )
        db.add(order)
        db.flush()
        created_orders.append(order)

    order_ids_json = json.dumps([o.id for o in created_orders])

    if method == "COD":
        payment = Payment(
            checkout_ref=checkout_ref,
            customer_id=current_user.id,
            provider="cod",
            method="COD",
            amount=grand_total,
            amount_paise=amount_paise,
            currency="INR",
            status="COD_Pending",
            verified_via="cod",
            order_ids=order_ids_json,
        )
        db.add(payment)
        if current_user.profile:
            current_user.profile.total_orders = (current_user.profile.total_orders or 0) + len(created_orders)
        db.commit()
        db.refresh(payment)
        return {
            "checkout_mode": "cod",
            "payment": _serialize_payment(payment),
            "orders": _serialize_orders(created_orders),
        }

    # ONLINE payment path
    if settings.payment_mode == "razorpay":
        rzp_order = _create_razorpay_order(
            amount_paise=amount_paise,
            receipt=checkout_ref,
            notes={
                "checkout_ref": checkout_ref,
                "customer_email": current_user.email,
                "orders": ",".join(o.order_number for o in created_orders),
            },
        )
        provider = "razorpay"
        provider_order_id = rzp_order["id"]
        checkout_mode = "razorpay"
        key_id = settings.RAZORPAY_KEY_ID
    else:
        # Clearly marked sandbox/test mode (only allowed when DEMO_MODE=true)
        provider = "razorpay_sandbox"
        provider_order_id = f"order_sandbox_{secrets.token_hex(6)}"
        checkout_mode = "sandbox"
        key_id = ""

    payment = Payment(
        checkout_ref=checkout_ref,
        customer_id=current_user.id,
        provider=provider,
        method="ONLINE",
        provider_order_id=provider_order_id,
        amount=grand_total,
        amount_paise=amount_paise,
        currency="INR",
        status="Created",
        order_ids=order_ids_json,
    )
    db.add(payment)
    db.commit()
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
        if payload.razorpay_order_id != payment.provider_order_id:
            raise HTTPException(status_code=400, detail="Order ID mismatch during payment verification.")
        if not _verify_razorpay_signature(
            payload.razorpay_order_id,
            payload.razorpay_payment_id,
            payload.razorpay_signature,
        ):
            raise HTTPException(status_code=400, detail="Invalid Razorpay payment signature.")
        orders = _mark_payment_paid(
            db,
            payment,
            payment_id=payload.razorpay_payment_id,
            signature=payload.razorpay_signature,
            via="signature",
        )
    elif payment.provider == "razorpay_sandbox":
        if not settings.DEMO_MODE:
            raise HTTPException(status_code=403, detail="Sandbox payment verification is disabled in production.")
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
    pay_entity = event.get("payload", {}).get("payment", {}).get("entity", {})
    rzp_order_id = pay_entity.get("order_id", "")
    rzp_payment_id = pay_entity.get("id", "")

    if not rzp_order_id:
        return {"status": "ignored"}

    payment = db.query(Payment).filter(Payment.provider_order_id == rzp_order_id).first()
    if not payment:
        return {"status": "not_found"}

    if event_type == "payment.captured":
        _mark_payment_paid(db, payment, payment_id=rzp_payment_id, signature=received_sig, via="webhook")
        db.commit()
    elif event_type == "payment.failed":
        _mark_payment_failed(db, payment, reason="Online payment failed")
        db.commit()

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
