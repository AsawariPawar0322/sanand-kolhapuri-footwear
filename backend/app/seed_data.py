import datetime
import os
from sqlalchemy.orm import Session
from .config import settings
from .database import engine, Base, SessionLocal, utcnow_naive
from .models import User, CustomerProfile, Product, InventoryItem, Order, ProductionItem, DeliveryItem, DeliveryPartnerProfile
from .auth import get_password_hash


def _seed_password(env_name: str, dev_default: str) -> str:
    val = os.getenv(env_name, "").strip()
    if val:
        return val
    if settings.is_production or settings.is_staging:
        raise RuntimeError(f"Refusing to seed default password in {settings.ENVIRONMENT} without {env_name} env var.")
    return dev_default

def ensure_delivery_partners(db: Session):
    """Ensures delivery partners and their availability profiles exist in the database."""
    partners_data = [
        {
            "name": "Ravi Shinde",
            "email": "ravi.delivery@artisanos.com",
            "phone": "+91 98901 23456",
            "service_areas": "Kolhapur, Rajwada, Shahupuri, Tarabai Park, Shivaji Park",
            "max_active_deliveries": 5,
            "availability_status": "Available",
            "vehicle_type": "Motorcycle",
            "current_location": "Kolhapur Central Workshop"
        },
        {
            "name": "Sachin Patil",
            "email": "sachin.delivery@artisanos.com",
            "phone": "+91 98223 45678",
            "service_areas": "Kolhapur, Gandhinagar, Uchgaon, Shiroli, Gokul Shirgaon",
            "max_active_deliveries": 4,
            "availability_status": "Available",
            "vehicle_type": "Electric Scooter",
            "current_location": "Gandhinagar Dispatch Hub"
        },
        {
            "name": "Mahesh Kamble",
            "email": "mahesh.delivery@artisanos.com",
            "phone": "+91 97654 32190",
            "service_areas": "Ichalkaranji, Hatkanangale, Jaisingpur",
            "max_active_deliveries": 3,
            "availability_status": "Available",
            "vehicle_type": "Motorcycle",
            "current_location": "Ichalkaranji Depot"
        },
        {
            "name": "Vikram Mane",
            "email": "vikram.delivery@artisanos.com",
            "phone": "+91 98909 87654",
            "service_areas": "Kolhapur, Rajwada, Mahadwar Road",
            "max_active_deliveries": 2,
            "availability_status": "Busy",
            "vehicle_type": "Bicycle / Van",
            "current_location": "Rajwada Station"
        },
        {
            "name": "Amit Deshmukh",
            "email": "amit.delivery@artisanos.com",
            "phone": "+91 99231 23456",
            "service_areas": "Pune, Kothrud, Shivaji Nagar, Hadapsar",
            "max_active_deliveries": 5,
            "availability_status": "Offline",
            "vehicle_type": "Delivery Van",
            "current_location": "Pune Logistics Hub"
        }
    ]

    for p in partners_data:
        user = db.query(User).filter(User.email == p["email"]).first()
        if not user:
            user = User(
                name=p["name"],
                email=p["email"],
                phone=p["phone"],
                hashed_password=get_password_hash(_seed_password("SEED_DELIVERY_PASSWORD", "delivery123")),
                role="DELIVERY_MAN"
            )
            db.add(user)
            db.commit()
            db.refresh(user)

        profile = db.query(DeliveryPartnerProfile).filter(DeliveryPartnerProfile.user_id == user.id).first()
        if not profile:
            profile = DeliveryPartnerProfile(
                user_id=user.id,
                is_active=True,
                availability_status=p["availability_status"],
                service_areas=p["service_areas"],
                max_active_deliveries=p["max_active_deliveries"],
                vehicle_type=p["vehicle_type"],
                current_location=p["current_location"],
                last_active_at=utcnow_naive()
            )
            db.add(profile)
            db.commit()

def seed_database():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()

    try:
        # Check if already seeded
        if db.query(User).filter(User.email == "bhanudas@artisanos.com").first():
            print("Database already seeded. Verifying delivery partner profiles...")
            ensure_delivery_partners(db)
            return

        print("Seeding ArtisanOS database...")

        # 1. Create Users
        owner_pwd = _seed_password("SEED_OWNER_PASSWORD", "bhanudas123")
        cust_pwd = _seed_password("SEED_CUSTOMER_PASSWORD", "customer123")
        deliv_pwd = _seed_password("SEED_DELIVERY_PASSWORD", "delivery123")

        bhanudas = User(
            name="Bhanudas",
            email="bhanudas@artisanos.com",
            phone="+91 98220 11223",
            hashed_password=get_password_hash(owner_pwd),
            role="OWNER"
        )
        asawari = User(
            name="Asawari",
            email="asawari@gmail.com",
            phone="+91 98765 43210",
            hashed_password=get_password_hash(cust_pwd),
            role="CUSTOMER"
        )
        arya = User(
            name="Arya",
            email="arya@gmail.com",
            phone="+91 98234 56710",
            hashed_password=get_password_hash(cust_pwd),
            role="CUSTOMER"
        )
        sanand = User(
            name="Sanand",
            email="sanand@gmail.com",
            phone="+91 97654 32108",
            hashed_password=get_password_hash(cust_pwd),
            role="CUSTOMER"
        )
        ravi = User(
            name="Ravi Shinde",
            email="ravi.delivery@artisanos.com",
            phone="+91 98901 23456",
            hashed_password=get_password_hash(deliv_pwd),
            role="DELIVERY_MAN"
        )

        db.add_all([bhanudas, asawari, arya, sanand, ravi])
        db.commit()
        db.refresh(bhanudas)
        db.refresh(asawari)
        db.refresh(arya)
        db.refresh(sanand)
        db.refresh(ravi)

        # 2. Customer Profiles
        p1 = CustomerProfile(user_id=asawari.id, address="Flat 402, Rajwada Residency, Shivaji Park", city="Kolhapur", pincode="416001", total_orders=4)
        p2 = CustomerProfile(user_id=arya.id, address="12/B, Tarabai Park", city="Kolhapur", pincode="416003", total_orders=2)
        p3 = CustomerProfile(user_id=sanand.id, address="Plot 88, Kothrud", city="Pune", pincode="411038", total_orders=5)
        db.add_all([p1, p2, p3])

        # 3. Kolhapuri Chappal Products
        products = [
            Product(
                name="Classic Kolhapuri Chappal",
                design="Traditional Bota Puneri",
                category="Men Traditional",
                material="Vegetable Tanned Buff Leather",
                available_sizes="6,7,8,9,10,11",
                price=1299.0,
                stock=15,
                image_url="assets/classic-kolhapuri.jpg",
                description="Original Kolhapuri leather chappal handcrafted using century-old vegetable tanning techniques. Distinctive yellow braided thread border."
            ),
            Product(
                name="Traditional Leather Bota",
                design="Deep Tan Bota",
                category="Men Heritage",
                material="Natural Buffalo Hide",
                available_sizes="7,8,9,10,11",
                price=1499.0,
                stock=10,
                image_url="assets/traditional-bota.jpg",
                description="Heavy-duty traditional Kolhapuri bota with thick hand-stitched sole and classic embossed floral motifs."
            ),
            Product(
                name="Royal Shahu Kolhapuri",
                design="Shahu Maharaj Memorial Royal Cut",
                category="Premium Luxury",
                material="Full Grain Tan Leather",
                available_sizes="7,8,9,10",
                price=1899.0,
                stock=8,
                image_url="assets/royal-shahu.jpg",
                description="Regal Kolhapuri footwear inspired by the historic royal courts of Chhatrapati Shahu Maharaj. Finished with natural beeswax polish."
            ),
            Product(
                name="Mojari Style Handcrafted",
                design="Pointed Toe Mojari",
                category="Festive / Wedding",
                material="Supple Tan Leather",
                available_sizes="6,7,8,9,10",
                price=1699.0,
                stock=12,
                image_url="assets/mojari-handcrafted.jpg",
                description="Festive mojari style Kolhapuri with braided cord detailing, padded insole, and curved arch support."
            ),
            Product(
                name="Kapashi Antique Design",
                design="Kapashi Fine Threading",
                category="Men Classic",
                material="Hard Buff Leather",
                available_sizes="8,9,10",
                price=1399.0,
                stock=6,
                image_url="assets/kapashi-antique.jpg",
                description="Celebrated Kapashi pattern recognized for micro-braided leather stitching and high durability."
            ),
            Product(
                name="Kolhapuri Open Toe Elegance",
                design="Open Toe Strap",
                category="Unisex Casual",
                material="Soft Tanned Calfskin",
                available_sizes="5,6,7,8,9",
                price=1199.0,
                stock=14,
                image_url="assets/open-toe-elegance.jpg",
                description="Lightweight contemporary open-toe chappal ideal for warm climates and casual everyday comfort."
            )
        ]
        db.add_all(products)
        db.commit()

        # 4. Inventory Raw Materials
        inventory = [
            InventoryItem(name="Buff Leather Hide", category="Raw Material", quantity=45.0, unit="sq. ft", min_stock=20.0, supplier="Kolhapur Leather Market"),
            InventoryItem(name="Vegetable Tanned Hides", category="Raw Material", quantity=22.0, unit="sq. ft", min_stock=15.0, supplier="Rukadi Tanners"),
            InventoryItem(name="Hand-cut Leather Soles", category="Component", quantity=28.0, unit="pairs", min_stock=25.0, supplier="Bhanudas Workshop Store"),
            InventoryItem(name="Waxed Cotton Thread", category="Stitching Material", quantity=6.0, unit="rolls", min_stock=12.0, supplier="Mahalaxmi Threads"),
            InventoryItem(name="Traditional Leather Polish", category="Finishing Material", quantity=3.0, unit="tins", min_stock=8.0, supplier="Shahupuri Chemical Traders"),
            InventoryItem(name="Decorative Brass Buckles", category="Accessory", quantity=0.0, unit="pcs", min_stock=20.0, supplier="Udyam Nagar Brass Works"),
            InventoryItem(name="Adhesive & Rubber Cement", category="Chemical / Binding", quantity=2.5, unit="litres", min_stock=6.0, supplier="Kagal Industrial Supply")
        ]
        db.add_all(inventory)
        db.commit()

        # 5. Orders Flow
        now = utcnow_naive()
        o1 = Order(
            order_number="ORD-101",
            customer_id=asawari.id,
            customer_name="Asawari",
            customer_phone="+91 98765 43210",
            delivery_address="Flat 402, Rajwada Residency, Shivaji Park, Kolhapur",
            product_name="Classic Kolhapuri Chappal",
            size="8",
            quantity=2,
            unit_price=1299.0,
            total_amount=2598.0,
            status="Pending",
            payment_status="Paid",
            delivery_status="Pending Confirmation",
            created_at=now - datetime.timedelta(hours=2)
        )
        o2 = Order(
            order_number="ORD-102",
            customer_id=arya.id,
            customer_name="Arya",
            customer_phone="+91 98234 56710",
            delivery_address="12/B, Tarabai Park, Kolhapur",
            product_name="Traditional Leather Bota",
            size="7",
            quantity=1,
            unit_price=1499.0,
            total_amount=1499.0,
            status="In Production",
            payment_status="Paid",
            delivery_status="In Production",
            created_at=now - datetime.timedelta(days=1)
        )
        o3 = Order(
            order_number="ORD-103",
            customer_id=sanand.id,
            customer_name="Sanand",
            customer_phone="+91 97654 32108",
            delivery_address="Plot 88, Kothrud, Pune",
            product_name="Mojari Style Handcrafted",
            size="9",
            quantity=3,
            unit_price=1699.0,
            total_amount=5097.0,
            status="Ready for Dispatch",
            payment_status="Paid",
            delivery_status="Ready for Pickup",
            created_at=now - datetime.timedelta(days=2)
        )
        o4 = Order(
            order_number="ORD-104",
            customer_id=asawari.id,
            customer_name="Asawari",
            customer_phone="+91 98765 43210",
            delivery_address="Flat 402, Rajwada Residency, Shivaji Park, Kolhapur",
            product_name="Royal Shahu Kolhapuri",
            size="8",
            quantity=1,
            unit_price=1899.0,
            total_amount=1899.0,
            status="Assigned to Delivery",
            payment_status="Paid",
            delivery_status="Assigned to Ravi Shinde",
            created_at=now - datetime.timedelta(days=3)
        )
        o5 = Order(
            order_number="ORD-105",
            customer_id=arya.id,
            customer_name="Arya",
            customer_phone="+91 98234 56710",
            delivery_address="12/B, Tarabai Park, Kolhapur",
            product_name="Kapashi Antique Design",
            size="7",
            quantity=1,
            unit_price=1399.0,
            total_amount=1399.0,
            status="Out for Delivery",
            payment_status="Paid",
            delivery_status="Out for Delivery",
            created_at=now - datetime.timedelta(days=4)
        )
        o6 = Order(
            order_number="ORD-106",
            customer_id=sanand.id,
            customer_name="Sanand",
            customer_phone="+91 97654 32108",
            delivery_address="Plot 88, Kothrud, Pune",
            product_name="Kolhapuri Open Toe Elegance",
            size="9",
            quantity=2,
            unit_price=1199.0,
            total_amount=2398.0,
            status="Delivered",
            payment_status="Paid",
            delivery_status="Delivered",
            created_at=now - datetime.timedelta(days=6)
        )

        db.add_all([o1, o2, o3, o4, o5, o6])
        db.commit()
        db.refresh(o2)
        db.refresh(o3)
        db.refresh(o4)
        db.refresh(o5)
        db.refresh(o6)

        # 6. Production items
        prod1 = ProductionItem(
            order_id=o2.id,
            product_name=o2.product_name,
            quantity=o2.quantity,
            completed_quantity=0,
            leather_required=2.5,
            sole_required=1,
            thread_required=0.2,
            status="In Progress",
            start_date=now - datetime.timedelta(days=1),
            expected_completion=now + datetime.timedelta(days=2),
            notes="Hand-stitching soles with vegetable tan hide."
        )
        prod2 = ProductionItem(
            order_id=o3.id,
            product_name=o3.product_name,
            quantity=o3.quantity,
            completed_quantity=3,
            leather_required=7.5,
            sole_required=3,
            thread_required=0.6,
            status="Completed",
            start_date=now - datetime.timedelta(days=2),
            expected_completion=now - datetime.timedelta(hours=4),
            notes="Polished with yellow border thread done."
        )
        db.add_all([prod1, prod2])

        # 7. Delivery Items assigned to Ravi Shinde
        deliv1 = DeliveryItem(
            delivery_code="DEL-201",
            order_id=o4.id,
            delivery_man_id=ravi.id,
            customer_name=o4.customer_name,
            customer_phone=o4.customer_phone,
            delivery_address=o4.delivery_address,
            status="Assigned",
            assigned_at=now - datetime.timedelta(hours=5),
            notes="Package packed in eco-friendly cotton box."
        )
        deliv2 = DeliveryItem(
            delivery_code="DEL-202",
            order_id=o5.id,
            delivery_man_id=ravi.id,
            customer_name=o5.customer_name,
            customer_phone=o5.customer_phone,
            delivery_address=o5.delivery_address,
            status="Out for Delivery",
            assigned_at=now - datetime.timedelta(hours=8),
            notes="Customer requested evening delivery after 5 PM."
        )
        deliv3 = DeliveryItem(
            delivery_code="DEL-203",
            order_id=o6.id,
            delivery_man_id=ravi.id,
            customer_name=o6.customer_name,
            customer_phone=o6.customer_phone,
            delivery_address=o6.delivery_address,
            status="Delivered",
            assigned_at=now - datetime.timedelta(days=2),
            delivered_at=now - datetime.timedelta(days=1),
            notes="Delivered successfully. Customer signed receipt."
        )
        db.add_all([deliv1, deliv2, deliv3])

        db.commit()
        ensure_delivery_partners(db)
        print("ArtisanOS database initialized with Bhanudas, Customers, Delivery partner and realistic workshop records!")
    except Exception as e:
        db.rollback()
        print(f"Error seeding database: {e}")
        raise e
    finally:
        db.close()

if __name__ == "__main__":
    seed_database()
