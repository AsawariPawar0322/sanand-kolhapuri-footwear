from pydantic import BaseModel, ConfigDict, EmailStr, Field
from typing import Optional, List
from datetime import datetime

# --- Auth & User Schemas ---
class UserLogin(BaseModel):
    email: EmailStr
    password: str

class UserRegister(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    phone: Optional[str] = ""
    role: Optional[str] = "CUSTOMER" # OWNER, CUSTOMER, DELIVERY_MAN

class UserOut(BaseModel):
    id: int
    name: str
    email: EmailStr
    phone: Optional[str] = ""
    role: str
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut

class TokenPayload(BaseModel):
    sub: Optional[str] = None
    role: Optional[str] = None
    exp: Optional[int] = None

class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8, max_length=128)

class CustomerProfileUpdate(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    pincode: Optional[str] = None

# --- Product Schemas ---
class ProductBase(BaseModel):
    name: str
    design: Optional[str] = "Classic Kolhapuri"
    category: Optional[str] = "Men Traditional"
    material: Optional[str] = "Buff Leather"
    available_sizes: Optional[str] = "6,7,8,9,10,11"
    price: float
    mrp: Optional[float] = None
    stock: int
    image_url: Optional[str] = ""
    description: Optional[str] = ""
    is_active: Optional[bool] = True

class ProductCreate(ProductBase):
    pass

class ProductUpdate(BaseModel):
    name: Optional[str] = None
    design: Optional[str] = None
    category: Optional[str] = None
    material: Optional[str] = None
    available_sizes: Optional[str] = None
    price: Optional[float] = None
    mrp: Optional[float] = None
    stock: Optional[int] = None
    image_url: Optional[str] = None
    description: Optional[str] = None
    is_active: Optional[bool] = None

class ProductOut(ProductBase):
    id: int
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

# --- Inventory Schemas ---
class InventoryBase(BaseModel):
    name: str
    category: Optional[str] = "Raw Material"
    quantity: float
    unit: Optional[str] = "sq. ft"
    min_stock: float
    supplier: Optional[str] = "Kolhapur Leather Market"

class InventoryCreate(InventoryBase):
    pass

class InventoryUpdate(BaseModel):
    name: Optional[str] = None
    category: Optional[str] = None
    quantity: Optional[float] = None
    unit: Optional[str] = None
    min_stock: Optional[float] = None
    supplier: Optional[str] = None

class InventoryOut(InventoryBase):
    id: int
    last_updated: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

# --- Order Schemas ---
class SingleOrderItemOut(BaseModel):
    product_id: Optional[int] = None
    product_name: str
    size: str
    quantity: int
    unit_price: float
    subtotal: float

class OrderItemCreate(BaseModel):
    product_id: Optional[int] = None
    product_name: Optional[str] = None
    size: Optional[str] = "8"
    quantity: Optional[int] = Field(1, gt=0)
    unit_price: Optional[float] = 0.0
    delivery_address: str
    customer_phone: Optional[str] = ""
    customer_note: Optional[str] = ""
    payment_method: Optional[str] = "COD"
    items: Optional[List[SingleOrderItemOut]] = None

class OrderCreateByOwner(BaseModel):
    customer_name: str
    customer_phone: Optional[str] = ""
    delivery_address: Optional[str] = ""
    product_id: Optional[int] = None
    product_name: str
    size: str
    quantity: int = Field(..., gt=0)
    unit_price: Optional[float] = 0.0
    status: Optional[str] = "Pending"
    payment_method: Optional[str] = "COD"

class OrderStatusUpdate(BaseModel):
    status: str

class OrderOut(BaseModel):
    id: int
    order_id: Optional[str] = None
    order_number: str
    customer_id: int
    customer_name: str
    customer_phone: Optional[str] = ""
    delivery_address: Optional[str] = ""
    product_id: Optional[int] = None
    product_name: str
    size: str
    quantity: int
    unit_price: float
    total_amount: float
    status: str
    order_status: Optional[str] = None
    payment_status: str
    refund_status: Optional[str] = "None"
    stock_restored: Optional[bool] = False
    delivery_status: str
    customer_note: Optional[str] = ""
    items: Optional[List[SingleOrderItemOut]] = []
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

# --- Production Schemas ---
class ProductionCreate(BaseModel):
    order_id: int
    product_name: str
    quantity: int
    leather_required: Optional[float] = 2.5
    sole_required: Optional[int] = 1
    thread_required: Optional[float] = 0.2
    status: Optional[str] = "In Progress"
    expected_days: Optional[int] = 3
    notes: Optional[str] = ""

class ProductionUpdate(BaseModel):
    completed_quantity: Optional[int] = None
    status: Optional[str] = None # Not Started, In Progress, Completed, Delayed
    notes: Optional[str] = None

class ProductionOut(BaseModel):
    id: int
    order_id: int
    order_number: Optional[str] = None
    customer_name: Optional[str] = ""
    size: Optional[str] = ""
    product_name: str
    quantity: int
    completed_quantity: int
    leather_required: float
    sole_required: int
    thread_required: float
    status: str
    start_date: Optional[datetime] = None
    expected_completion: Optional[datetime] = None
    notes: Optional[str] = ""

    model_config = ConfigDict(from_attributes=True)

# --- Delivery Schemas ---
class DeliveryAssign(BaseModel):
    order_id: int
    delivery_man_id: int
    notes: Optional[str] = ""

class DeliveryAssignRequest(BaseModel):
    partner_id: int
    notes: Optional[str] = ""

class DeliveryRejectRequest(BaseModel):
    reason: Optional[str] = "Partner unable to accept at this time"

class DeliveryPartnerOut(BaseModel):
    id: int
    user_id: int
    name: str
    initials: str
    phone: Optional[str] = ""
    email: str
    service_areas: str
    service_area_match: bool = True
    active_deliveries: int = 0
    max_capacity: int = 5
    remaining_capacity: int = 5
    availability_status: str = "Available" # Available, Busy, Offline, Inactive
    is_eligible: bool = True
    ineligibility_reason: Optional[str] = None
    vehicle_type: str = "Motorcycle"
    current_location: Optional[str] = ""
    last_active: Optional[str] = "Recently active"

class AvailablePartnersResponse(BaseModel):
    order: Optional[dict] = None
    partners: List[DeliveryPartnerOut]
    total_eligible: int
    service_area_queried: Optional[str] = ""

class DeliveryStatusUpdate(BaseModel):
    status: str # Assigned, Accepted, Picked Up, Out for Delivery, Delivered, Rejected
    notes: Optional[str] = ""

class DeliveryOut(BaseModel):
    id: int
    delivery_code: str
    order_id: int
    delivery_man_id: Optional[int] = None
    delivery_man_name: Optional[str] = ""
    customer_name: str
    customer_phone: Optional[str] = ""
    delivery_address: str
    product_name: Optional[str] = ""
    quantity: Optional[int] = 1
    size: Optional[str] = ""
    status: str
    assigned_at: Optional[datetime] = None
    delivered_at: Optional[datetime] = None
    notes: Optional[str] = ""

    model_config = ConfigDict(from_attributes=True)

# --- Payment & Checkout Schemas ---
class CheckoutItem(BaseModel):
    product_id: Optional[int] = None
    product_name: Optional[str] = None
    size: str = "8"
    quantity: int = Field(..., gt=0)

class PaymentCreateRequest(BaseModel):
    items: List[CheckoutItem] = Field(..., min_length=1)
    delivery_address: str = Field(..., min_length=5, max_length=250)
    landmark: Optional[str] = Field("", max_length=120)
    area: Optional[str] = Field("", max_length=120)
    city: Optional[str] = Field("", max_length=100)
    state: Optional[str] = Field("", max_length=100)
    pincode: Optional[str] = Field("", max_length=12)
    customer_phone: Optional[str] = Field("", max_length=24)
    customer_note: Optional[str] = Field("", max_length=500)
    payment_method: str = "ONLINE"  # ONLINE or COD
    idempotency_key: Optional[str] = Field(None, max_length=80)

class ReviewCreate(BaseModel):
    rating: int = Field(..., ge=1, le=5)
    comment: Optional[str] = Field("", max_length=1000)

class PaymentVerifyRequest(BaseModel):
    checkout_ref: str
    razorpay_order_id: Optional[str] = ""
    razorpay_payment_id: Optional[str] = ""
    razorpay_signature: Optional[str] = ""

class PaymentCancelRequest(BaseModel):
    checkout_ref: str
    reason: Optional[str] = "Payment cancelled by customer"

# --- Delivery Partner Management Schemas ---
class DeliveryPartnerCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    phone: Optional[str] = ""
    service_areas: Optional[str] = "Kolhapur, Rajwada, Shahupuri, Tarabai Park, Shivaji Park"
    max_active_deliveries: Optional[int] = Field(5, ge=1, le=50)
    vehicle_type: Optional[str] = "Motorcycle"
    current_location: Optional[str] = "Kolhapur Central Workshop"
    availability_status: Optional[str] = "Available"

class DeliveryPartnerUpdate(BaseModel):
    availability_status: Optional[str] = None  # Available, Busy, Offline
    is_active: Optional[bool] = None
    service_areas: Optional[str] = None
    max_active_deliveries: Optional[int] = Field(None, ge=1, le=50)
    vehicle_type: Optional[str] = None
    current_location: Optional[str] = None
    phone: Optional[str] = None

# --- AI & Analytics Schemas ---
class AIAssistantQuery(BaseModel):
    question: str

class AIAssistantResponse(BaseModel):
    answer: str
    context_data: Optional[dict] = None
