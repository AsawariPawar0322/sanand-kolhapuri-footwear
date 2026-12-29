"""Phase 1–3.6 hardening: refunds, shipping, webhook dedup, wishlist, reviews, global idempotency

Revision ID: 0002_phase1_to_36_hardening
Revises: 0001_initial_schema
Create Date: 2026-12-29
"""
from typing import Sequence, Union
from alembic import context, op
import sqlalchemy as sa
from sqlalchemy import inspect

revision: str = "0002_phase1_to_36_hardening"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _existing_info():
    if context.is_offline_mode():
        return None, None
    bind = op.get_bind()
    insp = inspect(bind)
    tables = set(insp.get_table_names())
    return insp, tables


def _has_col(insp, table: str, col: str) -> bool:
    if insp is None:
        return False
    return col in {c["name"] for c in insp.get_columns(table)}


def _add_columns_safe(insp, tables, table: str, columns: list) -> None:
    if tables is not None and table not in tables:
        return
    missing = [c for c in columns if not _has_col(insp, table, c.name)]
    if not missing:
        return
    if context.is_offline_mode():
        for col in missing:
            op.add_column(table, col)
    else:
        with op.batch_alter_table(table) as batch_op:
            for col in missing:
                batch_op.add_column(col)


def upgrade() -> None:
    insp, tables = _existing_info()
    dialect = op.get_bind().dialect.name if not context.is_offline_mode() else context.get_context().dialect.name

    _add_columns_safe(insp, tables, "customer_profiles", [
        sa.Column("state", sa.String(length=100), nullable=True, server_default="Maharashtra"),
    ])
    _add_columns_safe(insp, tables, "products", [
        sa.Column("mrp", sa.Float(), nullable=True),
    ])
    _add_columns_safe(insp, tables, "orders", [
        sa.Column("customer_note", sa.Text(), nullable=True, server_default=""),
        sa.Column("refund_status", sa.String(length=30), nullable=True, server_default="None"),
        sa.Column("stock_restored", sa.Boolean(), nullable=False, server_default=sa.false()),
    ])
    _add_columns_safe(insp, tables, "deliveries", [
        sa.Column("accepted_at", sa.DateTime(), nullable=True),
        sa.Column("picked_up_at", sa.DateTime(), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
    ])
    _add_columns_safe(insp, tables, "payments", [
        sa.Column("shipping_amount", sa.Float(), nullable=False, server_default="0"),
        sa.Column("idempotency_key", sa.String(length=80), nullable=True),
        sa.Column("refund_status", sa.String(length=30), nullable=False, server_default="None"),
    ])

    if tables is None or "payments" in tables:
        existing_idx = {i["name"] for i in insp.get_indexes("payments")} if insp else set()
        if "ix_payments_idempotency_key" not in existing_idx:
            op.create_index("ix_payments_idempotency_key", "payments", ["idempotency_key"])
        existing_uc = {u["name"] for u in insp.get_unique_constraints("payments")} if (insp and dialect != "sqlite") else set()
        if dialect == "sqlite":
            if "uq_payments_customer_idem" not in existing_idx:
                op.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_payments_customer_idem "
                    "ON payments (customer_id, idempotency_key) WHERE idempotency_key IS NOT NULL"
                )
        else:
            if "uq_payment_customer_idem" not in existing_uc:
                op.create_unique_constraint("uq_payment_customer_idem", "payments", ["customer_id", "idempotency_key"])

    if tables is None or "payment_webhook_events" not in tables:
        op.create_table(
            "payment_webhook_events",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("event_id", sa.String(length=120), nullable=False),
            sa.Column("event_type", sa.String(length=80), nullable=False, server_default=""),
            sa.Column("processed_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_payment_webhook_events_id", "payment_webhook_events", ["id"])
        op.create_index("ix_payment_webhook_events_event_id", "payment_webhook_events", ["event_id"], unique=True)

    if tables is None or "wishlist_items" not in tables:
        op.create_table(
            "wishlist_items",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("user_id", "product_id", name="uq_wishlist_user_product"),
        )
        op.create_index("ix_wishlist_items_id", "wishlist_items", ["id"])
        op.create_index("ix_wishlist_items_user_id", "wishlist_items", ["user_id"])
        op.create_index("ix_wishlist_items_product_id", "wishlist_items", ["product_id"])

    if tables is None or "product_reviews" not in tables:
        op.create_table(
            "product_reviews",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=True),
            sa.Column("rating", sa.Integer(), nullable=False),
            sa.Column("comment", sa.Text(), nullable=True, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("user_id", "product_id", name="uq_review_user_product"),
        )
        op.create_index("ix_product_reviews_id", "product_reviews", ["id"])
        op.create_index("ix_product_reviews_product_id", "product_reviews", ["product_id"])
        op.create_index("ix_product_reviews_user_id", "product_reviews", ["user_id"])

    # Recreate/create global order_idempotency_keys with UNIQUE(user_id, idempotency_key)
    if tables is not None and "order_idempotency_keys" in tables:
        if not _has_col(insp, "order_idempotency_keys", "status"):
            op.create_table(
                "order_idempotency_keys_v2",
                sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
                sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
                sa.Column("idempotency_key", sa.String(length=80), nullable=False),
                sa.Column("route", sa.String(length=64), nullable=False),
                sa.Column("status", sa.String(length=32), nullable=False, server_default="completed"),
                sa.Column("checkout_ref", sa.String(length=64), nullable=True),
                sa.Column("provider_order_id", sa.String(length=100), nullable=True),
                sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=True),
                sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id"), nullable=True),
                sa.Column("created_at", sa.DateTime(), nullable=True),
                sa.Column("updated_at", sa.DateTime(), nullable=True),
                sa.UniqueConstraint("user_id", "idempotency_key", name="uq_order_idem_user_key"),
            )
            op.execute(
                "INSERT INTO order_idempotency_keys_v2 "
                "(id, user_id, idempotency_key, route, status, order_id, created_at, updated_at) "
                "SELECT id, user_id, idempotency_key, route, 'completed', order_id, created_at, created_at "
                "FROM order_idempotency_keys"
            )
            op.drop_table("order_idempotency_keys")
            op.rename_table("order_idempotency_keys_v2", "order_idempotency_keys")
            op.create_index("ix_order_idempotency_keys_id", "order_idempotency_keys", ["id"])
            op.create_index("ix_order_idempotency_keys_user_id", "order_idempotency_keys", ["user_id"])
            op.create_index("ix_order_idempotency_keys_idempotency_key", "order_idempotency_keys", ["idempotency_key"])
    else:
        op.create_table(
            "order_idempotency_keys",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("idempotency_key", sa.String(length=80), nullable=False),
            sa.Column("route", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="in_progress"),
            sa.Column("checkout_ref", sa.String(length=64), nullable=True),
            sa.Column("provider_order_id", sa.String(length=100), nullable=True),
            sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=True),
            sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("user_id", "idempotency_key", name="uq_order_idem_user_key"),
        )
        op.create_index("ix_order_idempotency_keys_id", "order_idempotency_keys", ["id"])
        op.create_index("ix_order_idempotency_keys_user_id", "order_idempotency_keys", ["user_id"])
        op.create_index("ix_order_idempotency_keys_idempotency_key", "order_idempotency_keys", ["idempotency_key"])


def downgrade() -> None:
    for tbl in ("order_idempotency_keys", "product_reviews", "wishlist_items", "payment_webhook_events"):
        op.drop_table(tbl)
    dialect = op.get_bind().dialect.name if not context.is_offline_mode() else context.get_context().dialect.name
    if dialect == "sqlite":
        op.execute("DROP INDEX IF EXISTS uq_payments_customer_idem")
        op.execute("DROP INDEX IF EXISTS ix_payments_idempotency_key")
    else:
        op.drop_constraint("uq_payment_customer_idem", "payments", type_="unique")
        op.drop_index("ix_payments_idempotency_key", table_name="payments")

    for tbl, cols in (
        ("payments", ["refund_status", "idempotency_key", "shipping_amount"]),
        ("deliveries", ["rejection_reason", "picked_up_at", "accepted_at"]),
        ("orders", ["stock_restored", "refund_status", "customer_note"]),
        ("products", ["mrp"]),
        ("customer_profiles", ["state"]),
    ):
        if context.is_offline_mode():
            for c in cols:
                op.drop_column(tbl, c)
        else:
            with op.batch_alter_table(tbl) as batch_op:
                for c in cols:
                    batch_op.drop_column(c)
