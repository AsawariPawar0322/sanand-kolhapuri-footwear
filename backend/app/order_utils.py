from sqlalchemy.orm import Session
from sqlalchemy import func
from .models import Order

def generate_unique_order_number(db: Session) -> str:
    """
    Generate a strictly unique, sequential order number (e.g. ORD-105, ORD-106, ...).
    Scans existing order numbers to determine the highest existing sequence number,
    and validates uniqueness against the database to guarantee no duplicate IDs.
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
    # Guard against gaps or concurrent existing records
    while db.query(Order).filter(Order.order_number == f"ORD-{next_num}").first():
        next_num += 1

    return f"ORD-{next_num}"
