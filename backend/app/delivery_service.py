import datetime
from typing import List, Optional, Dict, Any
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from fastapi import HTTPException, status

from .database import utcnow_naive
from .models import User, Order, DeliveryItem, DeliveryPartnerProfile
from .order_utils import lock_order_with_payments, lock_query
from .schemas import DeliveryPartnerOut, AvailablePartnersResponse

# Common Kolhapuri & regional service area tokens
COMMON_SERVICE_AREAS = [
    "Kolhapur", "Rajwada", "Shahupuri", "Tarabai Park", "Shivaji Park", 
    "Gandhinagar", "Uchgaon", "Shiroli", "Ichalkaranji", "Hatkanangale", "Pune"
]

def ensure_partner_profile(db: Session, user: User) -> DeliveryPartnerProfile:
    """
    Ensure a DeliveryPartnerProfile exists for a DELIVERY_MAN user without owning the transaction.
    Uses flush() only so callers retain row locks and control commit/rollback atomically.
    """
    profile = db.query(DeliveryPartnerProfile).filter(DeliveryPartnerProfile.user_id == user.id).first()
    if not profile:
        profile = DeliveryPartnerProfile(
            user_id=user.id,
            is_active=True,
            availability_status="Available",
            service_areas="Kolhapur, Rajwada, Shahupuri, Tarabai Park, Shivaji Park",
            max_active_deliveries=5,
            vehicle_type="Motorcycle",
            current_location="Kolhapur Central Workshop",
            last_active_at=utcnow_naive()
        )
        db.add(profile)
        db.flush()
    return profile

def get_initials(name: str) -> str:
    """Generate 2-letter uppercase initials from name."""
    parts = [p.strip() for p in name.strip().split() if p.strip()]
    if len(parts) >= 2:
        return (parts[0][0] + parts[-1][0]).upper()
    elif len(parts) == 1 and len(parts[0]) >= 2:
        return parts[0][:2].upper()
    elif len(parts) == 1:
        return parts[0][0].upper()
    return "DP"

def check_service_area_match(service_areas: str, target_text: str) -> bool:
    """
    Checks if any zone defined in service_areas matches the target address/area.
    Uses case-insensitive whole-zone matching (prevents e.g. 'Shivaji Park' matching 'Shivaji Nagar').
    """
    if not target_text or not target_text.strip():
        return True

    import re
    target_clean = re.sub(r"\s+", " ", target_text.lower()).strip()
    zones = [z.strip().lower() for z in (service_areas or "").split(",") if z.strip()]

    for zone in zones:
        pattern = r"(?<![a-z0-9])" + re.escape(zone) + r"(?![a-z0-9])"
        if re.search(pattern, target_clean):
            return True
    return False

def calculate_partner_availability(
    db: Session, 
    partner: User, 
    target_order: Optional[Order] = None, 
    target_area: Optional[str] = None
) -> Dict[str, Any]:
    """
    Calculates dynamic availability, actual workload, remaining capacity,
    and service area suitability for a delivery partner.
    """
    profile = ensure_partner_profile(db, partner)

    # 1. Count actual active assignments from database
    active_deliveries_count = db.query(DeliveryItem).filter(
        DeliveryItem.delivery_man_id == partner.id,
        DeliveryItem.status.in_(["Assigned", "Accepted", "Picked Up", "Out for Delivery"])
    ).count()

    max_capacity = profile.max_active_deliveries or 5
    remaining_capacity = max(0, max_capacity - active_deliveries_count)

    # 2. Derive dynamic availability status
    if not profile.is_active:
        derived_status = "Inactive"
    elif profile.availability_status == "Offline":
        derived_status = "Offline"
    elif remaining_capacity <= 0 or profile.availability_status == "Busy":
        derived_status = "Busy"
    else:
        derived_status = "Available"

    # 3. Check service area coverage against order address or target area
    search_area = target_area or (target_order.delivery_address if target_order else "")
    area_match = check_service_area_match(profile.service_areas, search_area)

    # 4. Eligibility check
    is_eligible = True
    ineligibility_reason = None

    if not profile.is_active:
        is_eligible = False
        ineligibility_reason = "Account is inactive"
    elif derived_status == "Offline":
        is_eligible = False
        ineligibility_reason = "Partner is currently Offline"
    elif remaining_capacity <= 0:
        is_eligible = False
        ineligibility_reason = f"Capacity full ({active_deliveries_count}/{max_capacity} active deliveries)"
    elif not area_match:
        is_eligible = False
        ineligibility_reason = f"Outside service area (Partner covers: {profile.service_areas})"

    # Calculate human-readable last active
    last_active_str = "Recently active"
    if profile.last_active_at:
        diff = utcnow_naive() - profile.last_active_at
        if diff.total_seconds() < 300:
            last_active_str = "Active now"
        elif diff.total_seconds() < 3600:
            last_active_str = f"{int(diff.total_seconds() // 60)}m ago"
        else:
            last_active_str = profile.last_active_at.strftime("%d %b, %I:%M %p")

    return {
        "id": partner.id,
        "user_id": partner.id,
        "name": partner.name,
        "initials": get_initials(partner.name),
        "phone": partner.phone or "",
        "email": partner.email,
        "service_areas": profile.service_areas,
        "service_area_match": area_match,
        "active_deliveries": active_deliveries_count,
        "max_capacity": max_capacity,
        "remaining_capacity": remaining_capacity,
        "availability_status": derived_status,
        "is_eligible": is_eligible,
        "ineligibility_reason": ineligibility_reason,
        "vehicle_type": profile.vehicle_type or "Motorcycle",
        "current_location": profile.current_location or "Kolhapur Central Workshop",
        "last_active": last_active_str
    }

def get_available_partners_service(
    db: Session,
    order_id: Optional[int] = None,
    area: Optional[str] = None
) -> Dict[str, Any]:
    """
    Retrieves all delivery partners with calculated availability, capacity,
    and area matching for Bhanudas's delivery assignment interface.
    """
    order = None
    order_summary = None

    if order_id is not None:
        order = db.query(Order).filter(Order.id == order_id).first()
        if not order:
            raise HTTPException(status_code=404, detail=f"Order #{order_id} not found")
        order_summary = {
            "id": order.id,
            "order_number": order.order_number,
            "customer_name": order.customer_name,
            "customer_phone": order.customer_phone,
            "delivery_address": order.delivery_address,
            "product_name": order.product_name,
            "quantity": order.quantity,
            "size": order.size,
            "total_amount": order.total_amount,
            "status": order.status,
            "delivery_status": order.delivery_status
        }
        if not area:
            area = order.delivery_address

    partners = db.query(User).filter(User.role == "DELIVERY_MAN").all()
    results = [calculate_partner_availability(db, p, target_order=order, target_area=area) for p in partners]

    # Prioritization: Eligible partners first (sorted by remaining capacity desc), then ineligible
    results.sort(key=lambda x: (1 if x["is_eligible"] else 0, x["remaining_capacity"]), reverse=True)

    eligible_count = sum(1 for p in results if p["is_eligible"])

    return {
        "order": order_summary,
        "partners": results,
        "total_eligible": eligible_count,
        "service_area_queried": area or "All Areas"
    }

def assign_order_delivery_service(
    db: Session,
    order_id: int,
    partner_id: int,
    notes: Optional[str] = "",
    current_user: Optional[User] = None
) -> Dict[str, Any]:
    """
    Assigns an existing customer order to a verified delivery partner.
    Enforces that:
    1. The order exists and is in 'Ready for Dispatch' (or reassignment from 'Assigned to Delivery').
    2. The partner exists, is active, not offline, not over capacity, and covers the service area.
    3. The exact same order is preserved (never creates a duplicate order).
    4. Executes cleanly in a database transaction.
    """
    # Canonical lock order: Payment -> Order -> DeliveryItem (single atomic transaction)
    try:
        order, _ = lock_order_with_payments(db, order_id)

        # Workflow validation: Order must be ready for dispatch or in reassignment state
        allowed_statuses = ["Ready for Dispatch", "Assigned to Delivery"]
        if order.status not in allowed_statuses:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Order #{order.order_number} cannot be dispatched. Status must be 'Ready for Dispatch' (Current status: '{order.status}')."
            )
        if order.payment_status in ("Pending", "Failed"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Order #{order.order_number} cannot be assigned while payment status is '{order.payment_status}'."
            )

        partner = db.query(User).filter(User.id == partner_id, User.role == "DELIVERY_MAN").first()
        if not partner:
            raise HTTPException(status_code=404, detail=f"Delivery partner #{partner_id} not found")

        # Backend availability & capacity validation (helper uses flush() only; locks remain held)
        availability = calculate_partner_availability(db, partner, target_order=order)
        if not availability["is_eligible"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Partner '{partner.name}' is ineligible: {availability['ineligibility_reason']}"
            )

        # Find or initialize the single linked DeliveryItem for this exact order
        existing_deliv = lock_query(
            db.query(DeliveryItem).filter(DeliveryItem.order_id == order.id), db
        ).first()
        if existing_deliv:
            if existing_deliv.status == "Delivered":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot reassign an order whose delivery is already completed."
                )
            existing_deliv.delivery_man_id = partner.id
            existing_deliv.status = "Assigned"
            existing_deliv.assigned_at = utcnow_naive()
            existing_deliv.accepted_at = None
            existing_deliv.picked_up_at = None
            existing_deliv.delivered_at = None
            existing_deliv.notes = notes or existing_deliv.notes or "Handcrafted Kolhapuri Packaging"
            existing_deliv.rejection_reason = None
            d_code = existing_deliv.delivery_code
        else:
            # Generate next delivery code #DEL-xxx
            all_delivs = db.query(DeliveryItem).all()
            max_num = 200
            for d in all_delivs:
                if d.delivery_code and d.delivery_code.startswith("DEL-"):
                    try:
                        num = int(d.delivery_code.replace("DEL-", ""))
                        if num > max_num:
                            max_num = num
                    except ValueError:
                        pass
            d_code = f"DEL-{max_num + 1}"
            new_deliv = DeliveryItem(
                delivery_code=d_code,
                order_id=order.id,
                delivery_man_id=partner.id,
                customer_name=order.customer_name,
                customer_phone=order.customer_phone,
                delivery_address=order.delivery_address,
                status="Assigned",
                notes=notes or "Standard Handcrafted Packaging",
                assigned_at=utcnow_naive()
            )
            db.add(new_deliv)

        # Synchronize order statuses
        order.status = "Assigned to Delivery"
        order.delivery_status = f"Assigned to {partner.name}"
        order.updated_at = utcnow_naive()

        # Update partner profile timestamp
        if partner.delivery_profile:
            partner.delivery_profile.last_active_at = utcnow_naive()

        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Delivery assignment conflicted with another concurrent request. Please retry."
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    db.refresh(order)

    return {
        "success": True,
        "message": f"Order #{order.order_number} successfully assigned to {partner.name} (Delivery #{d_code})",
        "order_id": order.id,
        "order_number": order.order_number,
        "delivery_code": d_code,
        "assigned_partner": {
            "id": partner.id,
            "name": partner.name,
            "phone": partner.phone,
            "service_areas": partner.delivery_profile.service_areas if partner.delivery_profile else ""
        },
        "order_status": order.status,
        "delivery_status": order.delivery_status
    }

def reject_delivery_service(
    db: Session,
    order_id_or_deliv_id: int,
    partner_user: User,
    reason: str = "Partner unable to accept",
    by_order_id: bool = False,
) -> Dict[str, Any]:
    """
    Handles delivery partner rejection with clean reassignment workflow.
    Reverts order to 'Ready for Dispatch' without modifying or duplicating the customer order.
    """
    if by_order_id:
        meta = db.query(DeliveryItem.id, DeliveryItem.order_id).filter(DeliveryItem.order_id == order_id_or_deliv_id).first()
    else:
        meta = db.query(DeliveryItem.id, DeliveryItem.order_id).filter(DeliveryItem.id == order_id_or_deliv_id).first()

    if not meta:
        raise HTTPException(status_code=404, detail="Delivery record not found")

    deliv_id, linked_order_id = int(meta[0]), int(meta[1])
    # Canonical lock order: Payment -> Order -> DeliveryItem
    order, _ = lock_order_with_payments(db, linked_order_id)
    delivery = lock_query(db.query(DeliveryItem).filter(DeliveryItem.id == deliv_id), db).first()
    if not delivery:
        raise HTTPException(status_code=404, detail="Delivery record not found")

    if delivery.delivery_man_id != partner_user.id:
        raise HTTPException(status_code=403, detail="Access forbidden: This delivery is not assigned to you")

    if order.status in ("Cancelled", "Delivered"):
        raise HTTPException(
            status_code=400,
            detail=f"Delivery cannot be rejected because order is in terminal status '{order.status}'.",
        )
    if delivery.status == "Delivered":
        raise HTTPException(status_code=400, detail="Delivered assignment cannot be rejected.")
    if delivery.status == "Rejected":
        raise HTTPException(status_code=400, detail="Delivery assignment has already been rejected.")
    if delivery.status in ("Picked Up", "Out for Delivery"):
        raise HTTPException(
            status_code=400,
            detail=f"Delivery cannot be rejected after status '{delivery.status}'. Contact the workshop.",
        )

    delivery.status = "Rejected"
    delivery.rejection_reason = reason or "Partner unable to fulfill at this time"

    # Preserve customer order intact and revert to Ready for Dispatch
    order.status = "Ready for Dispatch"
    order.delivery_status = f"Reassignment Needed (Declined by {partner_user.name})"
    order.updated_at = utcnow_naive()

    db.commit()

    return {
        "success": True,
        "message": f"Delivery #{delivery.delivery_code} declined. Order #{order.order_number} returned to dispatch queue for reassignment.",
        "order_number": order.order_number,
        "delivery_status": delivery.status,
        "rejection_reason": delivery.rejection_reason
    }
