from sqlalchemy import Column, Integer, String, Float, Boolean, DateTime, ForeignKey, Text, UniqueConstraint
from sqlalchemy.orm import relationship
from .database import Base, utcnow_naive

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    email = Column(String(100), unique=True, index=True, nullable=False)
    phone = Column(String(20), nullable=True)
    hashed_password = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False, default="CUSTOMER")  # OWNER, CUSTOMER, DELIVERY_MAN
    created_at = Column(DateTime, default=utcnow_naive)

    # Relationships
    orders = relationship("Order", back_populates="customer_user", foreign_keys="Order.customer_id")
    deliveries = relationship("DeliveryItem", back_populates="delivery_man", foreign_keys="DeliveryItem.delivery_man_id")
    profile = relationship("CustomerProfile", back_populates="user", uselist=False)
    delivery_profile = relationship("DeliveryPartnerProfile", back_populates="user", uselist=False)

class CustomerProfile(Base):
    __tablename__ = "customer_profiles"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False)
    address = Column(String(255), default="")
    city = Column(String(100), default="Kolhapur")
    state = Column(String(100), default="Maharashtra")
    pincode = Column(String(20), default="")
    total_orders = Column(Integer, default=0)

    user = relationship("User", back_populates="profile")

class DeliveryPartnerProfile(Base):
    __tablename__ = "delivery_partner_profiles"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False)
    is_active = Column(Boolean, default=True)
    availability_status = Column(String(50), default="Available") # Available, Busy, Offline, Inactive
    service_areas = Column(String(255), default="Kolhapur, Rajwada, Shahupuri, Tarabai Park, Shivaji Park")
    max_active_deliveries = Column(Integer, default=5)
    vehicle_type = Column(String(50), default="Motorcycle")
    current_location = Column(String(100), default="Kolhapur Central Workshop")
    last_active_at = Column(DateTime, default=utcnow_naive)

    user = relationship("User", back_populates="delivery_profile")

class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(150), nullable=False, index=True)
    design = Column(String(100), default="Classic")
    category = Column(String(100), default="Men Traditional")
    material = Column(String(100), default="Buff Leather")
    available_sizes = Column(String(100), default="6,7,8,9,10,11")
    price = Column(Float, nullable=False, default=1299.0)
    mrp = Column(Float, nullable=True)  # Optional original MRP to show authentic discount
    stock = Column(Integer, default=10)
    image_url = Column(String(255), default="")
    description = Column(Text, default="")
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utcnow_naive)

class InventoryItem(Base):
    __tablename__ = "inventory"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False, unique=True)
    category = Column(String(100), default="Raw Material")
    quantity = Column(Float, default=0.0)
    unit = Column(String(20), default="sq. ft")
    min_stock = Column(Float, default=10.0)
    supplier = Column(String(150), default="Kolhapur Leather Market")
    last_updated = Column(DateTime, default=utcnow_naive, onupdate=utcnow_naive)

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    order_number = Column(String(50), unique=True, index=True, nullable=False)
    customer_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    customer_name = Column(String(100), nullable=False)
    customer_phone = Column(String(20), default="")
    delivery_address = Column(String(255), default="")
    product_id = Column(Integer, ForeignKey("products.id"), nullable=True)
    product_name = Column(String(150), nullable=False)
    size = Column(String(10), nullable=False, default="8")
    quantity = Column(Integer, nullable=False, default=1)
    unit_price = Column(Float, default=0.0)
    total_amount = Column(Float, nullable=False, default=0.0)
    status = Column(String(50), default="Pending") 
    # Statuses: Pending, Confirmed, In Production, Ready for Dispatch, Assigned to Delivery, Out for Delivery, Delivered, Cancelled
    payment_status = Column(String(20), default="Pending")  # Paid, COD, Pending, Failed
    refund_status = Column(String(30), default="None")  # None, Refund_Pending, Refunded, Not_Required
    stock_restored = Column(Boolean, default=False, nullable=False)
    delivery_status = Column(String(50), default="Not Dispatched")
    customer_note = Column(Text, default="")
    created_at = Column(DateTime, default=utcnow_naive)
    updated_at = Column(DateTime, default=utcnow_naive, onupdate=utcnow_naive)

    customer_user = relationship("User", back_populates="orders", foreign_keys=[customer_id])
    production_item = relationship("ProductionItem", back_populates="order", uselist=False, cascade="all, delete-orphan")
    delivery_item = relationship("DeliveryItem", back_populates="order", uselist=False, cascade="all, delete-orphan")

    @property
    def order_id(self) -> str:
        return self.order_number

    @property
    def order_status(self) -> str:
        return self.status

    @property
    def items(self) -> list:
        return [{
            "product_id": self.product_id,
            "product_name": self.product_name,
            "size": self.size,
            "quantity": self.quantity,
            "unit_price": self.unit_price,
            "subtotal": round(self.unit_price * self.quantity, 2)
        }]

class ProductionItem(Base):
    __tablename__ = "production"

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False, unique=True)
    product_name = Column(String(150), nullable=False)
    quantity = Column(Integer, nullable=False, default=1)
    completed_quantity = Column(Integer, default=0)
    leather_required = Column(Float, default=2.5) # sq ft
    sole_required = Column(Integer, default=1)     # pairs
    thread_required = Column(Float, default=0.2)  # rolls
    status = Column(String(50), default="In Progress") # Not Started, In Progress, Completed, Delayed
    start_date = Column(DateTime, default=utcnow_naive)
    expected_completion = Column(DateTime, nullable=True)
    notes = Column(Text, default="")

    order = relationship("Order", back_populates="production_item")

    @property
    def order_number(self) -> str:
        return self.order.order_number if self.order else f"ORD-{self.order_id}"

    @property
    def customer_name(self) -> str:
        return self.order.customer_name if self.order else ""

    @property
    def size(self) -> str:
        return self.order.size if self.order else ""

class DeliveryItem(Base):
    __tablename__ = "deliveries"

    id = Column(Integer, primary_key=True, index=True)
    delivery_code = Column(String(50), unique=True, index=True, nullable=False)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False, unique=True)
    delivery_man_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    customer_name = Column(String(100), nullable=False)
    customer_phone = Column(String(20), default="")
    delivery_address = Column(String(255), default="")
    status = Column(String(50), default="Assigned") # Assigned, Accepted, Picked Up, Out for Delivery, Delivered, Rejected
    assigned_at = Column(DateTime, default=utcnow_naive)
    accepted_at = Column(DateTime, nullable=True)
    picked_up_at = Column(DateTime, nullable=True)
    delivered_at = Column(DateTime, nullable=True)
    notes = Column(Text, default="")
    rejection_reason = Column(Text, nullable=True)

    order = relationship("Order", back_populates="delivery_item")
    delivery_man = relationship("User", back_populates="deliveries", foreign_keys=[delivery_man_id])

class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (UniqueConstraint("customer_id", "idempotency_key", name="uq_payment_customer_idem"),)

    id = Column(Integer, primary_key=True, index=True)
    checkout_ref = Column(String(64), unique=True, index=True, nullable=False)
    customer_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    provider = Column(String(30), nullable=False, default="razorpay")  # razorpay, razorpay_sandbox, cod
    method = Column(String(20), nullable=False, default="ONLINE")  # ONLINE, COD
    provider_order_id = Column(String(100), index=True, nullable=True)
    provider_payment_id = Column(String(100), index=True, nullable=True)
    provider_signature = Column(String(255), nullable=True)
    amount = Column(Float, nullable=False, default=0.0)
    shipping_amount = Column(Float, nullable=False, default=0.0)
    amount_paise = Column(Integer, nullable=False, default=0)
    currency = Column(String(10), nullable=False, default="INR")
    status = Column(String(30), nullable=False, default="Created")  # Created, Paid, Failed, COD_Pending
    refund_status = Column(String(30), nullable=False, default="None")  # None, Refund_Pending, Refunded, Not_Required
    verified_via = Column(String(30), nullable=True)  # signature, webhook, sandbox, cod
    idempotency_key = Column(String(80), index=True, nullable=True)
    order_ids = Column(Text, nullable=False, default="[]")  # JSON array of linked Order.id values
    created_at = Column(DateTime, default=utcnow_naive)
    paid_at = Column(DateTime, nullable=True)

    customer = relationship("User", foreign_keys=[customer_id])

class PaymentWebhookEvent(Base):
    __tablename__ = "payment_webhook_events"

    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(String(120), unique=True, index=True, nullable=False)
    event_type = Column(String(80), nullable=False, default="")
    processed_at = Column(DateTime, default=utcnow_naive)

class OrderIdempotency(Base):
    __tablename__ = "order_idempotency_keys"
    __table_args__ = (UniqueConstraint("user_id", "idempotency_key", name="uq_order_idem_user_key"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    idempotency_key = Column(String(80), nullable=False, index=True)
    route = Column(String(64), nullable=False)
    status = Column(String(32), nullable=False, default="in_progress")  # in_progress, completed, failed, needs_reconciliation
    request_fingerprint = Column(String(64), nullable=True)
    checkout_ref = Column(String(64), nullable=True)
    provider_order_id = Column(String(100), nullable=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=True)
    payment_id = Column(Integer, ForeignKey("payments.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow_naive)
    updated_at = Column(DateTime, default=utcnow_naive, onupdate=utcnow_naive)

class WishlistItem(Base):
    __tablename__ = "wishlist_items"
    __table_args__ = (UniqueConstraint("user_id", "product_id", name="uq_wishlist_user_product"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow_naive)

    user = relationship("User", foreign_keys=[user_id])
    product = relationship("Product", foreign_keys=[product_id])

class ProductReview(Base):
    __tablename__ = "product_reviews"
    __table_args__ = (UniqueConstraint("user_id", "product_id", name="uq_review_user_product"),)

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=True)
    rating = Column(Integer, nullable=False)
    comment = Column(Text, default="")
    created_at = Column(DateTime, default=utcnow_naive)

    user = relationship("User", foreign_keys=[user_id])
    product = relationship("Product", foreign_keys=[product_id])
