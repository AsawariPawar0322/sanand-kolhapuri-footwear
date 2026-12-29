"""Add request_fingerprint column to order_idempotency_keys for payload binding

Revision ID: 0003_idempotency_fingerprint
Revises: 0002_phase1_to_36_hardening
Create Date: 2026-12-29
"""
from typing import Sequence, Union
from alembic import context, op
import sqlalchemy as sa
from sqlalchemy import inspect

revision: str = "0003_idempotency_fingerprint"
down_revision: Union[str, None] = "0002_phase1_to_36_hardening"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if context.is_offline_mode():
        op.add_column(
            "order_idempotency_keys",
            sa.Column("request_fingerprint", sa.String(length=64), nullable=True),
        )
        return

    insp = inspect(op.get_bind())
    if "order_idempotency_keys" in insp.get_table_names():
        cols = {c["name"] for c in insp.get_columns("order_idempotency_keys")}
        if "request_fingerprint" not in cols:
            with op.batch_alter_table("order_idempotency_keys") as batch_op:
                batch_op.add_column(sa.Column("request_fingerprint", sa.String(length=64), nullable=True))


def downgrade() -> None:
    if context.is_offline_mode():
        op.drop_column("order_idempotency_keys", "request_fingerprint")
        return

    with op.batch_alter_table("order_idempotency_keys") as batch_op:
        batch_op.drop_column("request_fingerprint")
