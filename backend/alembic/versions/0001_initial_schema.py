"""Initial ArtisanOS schema (pre-Phase 1–3.6 baseline)

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-29
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("email", sa.String(length=100), nullable=False),
        sa.Column("phone", sa.String(length=20), nullable=True),
        sa.Column("hashed_password", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False, server_default="CUSTOMER"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_users_id", "users", ["id"])
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "customer_profiles",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False, unique=True),
        sa.Column("address", sa.String(length=255), nullable=True, server_default=""),
        sa.Column("city", sa.String(length=100), nullable=True, server_default="Kolhapur"),
        sa.Column("pincode", sa.String(length=20), nullable=True, server_default=""),
        sa.Column("total_orders", sa.Integer(), nullable=True, server_default="0"),
    )
    op.create_index("ix_customer_profiles_id", "customer_profiles", ["id"])

    op.create_table(
        "delivery_partner_profiles",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean(), nullable=True, server_default=sa.true()),
        sa.Column("availability_status", sa.String(length=50), nullable=True, server_default="Available"),
        sa.Column("service_areas", sa.String(length=255), nullable=True),
        sa.Column("max_active_deliveries", sa.Integer(), nullable=True, server_default="5"),
        sa.Column("vehicle_type", sa.String(length=50), nullable=True, server_default="Motorcycle"),
        sa.Column("current_location", sa.String(length=100), nullable=True),
        sa.Column("last_active_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_delivery_partner_profiles_id", "delivery_partner_profiles", ["id"])

    op.create_table(
        "products",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("design", sa.String(length=100), nullable=True),
        sa.Column("category", sa.String(length=100), nullable=True),
        sa.Column("material", sa.String(length=100), nullable=True),
        sa.Column("available_sizes", sa.String(length=100), nullable=True),
        sa.Column("price", sa.Float(), nullable=False, server_default="1299"),
        sa.Column("stock", sa.Integer(), nullable=True, server_default="10"),
        sa.Column("image_url", sa.String(length=255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=True, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_products_id", "products", ["id"])
    op.create_index("ix_products_name", "products", ["name"])

    op.create_table(
        "inventory",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False, unique=True),
        sa.Column("category", sa.String(length=100), nullable=True),
        sa.Column("quantity", sa.Float(), nullable=True, server_default="0"),
        sa.Column("unit", sa.String(length=20), nullable=True),
        sa.Column("min_stock", sa.Float(), nullable=True, server_default="10"),
        sa.Column("supplier", sa.String(length=150), nullable=True),
        sa.Column("last_updated", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_inventory_id", "inventory", ["id"])

    op.create_table(
        "orders",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("order_number", sa.String(length=50), nullable=False),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("customer_name", sa.String(length=100), nullable=False),
        sa.Column("customer_phone", sa.String(length=20), nullable=True),
        sa.Column("delivery_address", sa.String(length=255), nullable=True),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id"), nullable=True),
        sa.Column("product_name", sa.String(length=150), nullable=False),
        sa.Column("size", sa.String(length=10), nullable=False, server_default="8"),
        sa.Column("quantity", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("unit_price", sa.Float(), nullable=True, server_default="0"),
        sa.Column("total_amount", sa.Float(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=50), nullable=True, server_default="Pending"),
        sa.Column("payment_status", sa.String(length=20), nullable=True, server_default="Pending"),
        sa.Column("delivery_status", sa.String(length=50), nullable=True, server_default="Not Dispatched"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_orders_id", "orders", ["id"])
    op.create_index("ix_orders_order_number", "orders", ["order_number"], unique=True)

    op.create_table(
        "production",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=False, unique=True),
        sa.Column("product_name", sa.String(length=150), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("completed_quantity", sa.Integer(), nullable=True, server_default="0"),
        sa.Column("leather_required", sa.Float(), nullable=True, server_default="2.5"),
        sa.Column("sole_required", sa.Integer(), nullable=True, server_default="1"),
        sa.Column("thread_required", sa.Float(), nullable=True, server_default="0.2"),
        sa.Column("status", sa.String(length=50), nullable=True, server_default="In Progress"),
        sa.Column("start_date", sa.DateTime(), nullable=True),
        sa.Column("expected_completion", sa.DateTime(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_index("ix_production_id", "production", ["id"])

    op.create_table(
        "deliveries",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("delivery_code", sa.String(length=50), nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=False, unique=True),
        sa.Column("delivery_man_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("customer_name", sa.String(length=100), nullable=False),
        sa.Column("customer_phone", sa.String(length=20), nullable=True),
        sa.Column("delivery_address", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=50), nullable=True, server_default="Assigned"),
        sa.Column("assigned_at", sa.DateTime(), nullable=True),
        sa.Column("delivered_at", sa.DateTime(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_index("ix_deliveries_id", "deliveries", ["id"])
    op.create_index("ix_deliveries_delivery_code", "deliveries", ["delivery_code"], unique=True)

    op.create_table(
        "payments",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("checkout_ref", sa.String(length=64), nullable=False),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("provider", sa.String(length=30), nullable=False, server_default="razorpay"),
        sa.Column("method", sa.String(length=20), nullable=False, server_default="ONLINE"),
        sa.Column("provider_order_id", sa.String(length=100), nullable=True),
        sa.Column("provider_payment_id", sa.String(length=100), nullable=True),
        sa.Column("provider_signature", sa.String(length=255), nullable=True),
        sa.Column("amount", sa.Float(), nullable=False, server_default="0"),
        sa.Column("amount_paise", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(length=10), nullable=False, server_default="INR"),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="Created"),
        sa.Column("verified_via", sa.String(length=30), nullable=True),
        sa.Column("order_ids", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("paid_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_payments_id", "payments", ["id"])
    op.create_index("ix_payments_checkout_ref", "payments", ["checkout_ref"], unique=True)
    op.create_index("ix_payments_customer_id", "payments", ["customer_id"])
    op.create_index("ix_payments_provider_order_id", "payments", ["provider_order_id"])
    op.create_index("ix_payments_provider_payment_id", "payments", ["provider_payment_id"])


def downgrade() -> None:
    for tbl in (
        "payments", "deliveries", "production", "orders",
        "inventory", "products", "delivery_partner_profiles",
        "customer_profiles", "users",
    ):
        op.drop_table(tbl)
