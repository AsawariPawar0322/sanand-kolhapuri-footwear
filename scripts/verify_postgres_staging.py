"""
Dedicated PostgreSQL Staging Migration & Concurrency Verification Script.

Usage (NEVER pass a production database URL):
  export STAGING_TEST_DATABASE_URL="postgresql://user:pass@staging-host:5432/sanand_staging"
  python scripts/verify_postgres_staging.py
"""
import os
import secrets
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.tests.conftest import redact_db_url, validate_staging_pg_url  # noqa: E402


EXPECTED_TABLES = {
    "users",
    "customer_profiles",
    "delivery_partner_profiles",
    "products",
    "inventory",
    "orders",
    "production",
    "deliveries",
    "payments",
    "payment_webhook_events",
    "wishlist_items",
    "product_reviews",
    "order_idempotency_keys",
}


def main() -> int:
    raw_url = os.getenv("STAGING_TEST_DATABASE_URL", "").strip()
    if not raw_url:
        print("ERROR: STAGING_TEST_DATABASE_URL is not set. Aborting safely.")
        return 2

    allow_override = os.getenv("ALLOW_STAGING_TEST_DB", "false").lower() in ("1", "true", "yes")
    pg_url = validate_staging_pg_url(raw_url, allow_override=allow_override)
    os.environ["DATABASE_URL"] = pg_url
    print(f"[staging-verify] Target database: {redact_db_url(pg_url)}")

    # 1. Execute Alembic migrations against real PostgreSQL
    up = subprocess.run(
        [sys.executable, "-m", "alembic", "-x", f"url={pg_url}", "upgrade", "head"],
        cwd=_ROOT, capture_output=True, text=True, check=False,
    )
    if up.returncode != 0:
        print("ERROR: alembic upgrade head failed:\n", up.stderr)
        return 1

    cur = subprocess.run(
        [sys.executable, "-m", "alembic", "-x", f"url={pg_url}", "current"],
        cwd=_ROOT, capture_output=True, text=True, check=False,
    )
    print(f"[staging-verify] alembic current: {cur.stdout.strip()}")
    if "0003_idempotency_fingerprint" not in cur.stdout:
        print("ERROR: Expected head revision 0003_idempotency_fingerprint.")
        return 1

    # 2. Verify tables, columns, indexes, and unique constraints
    from sqlalchemy import inspect
    from backend.app.database import SessionLocal, engine
    from backend.app.models import Order, OrderIdempotency, Product, User
    from backend.app.order_service import create_direct_cod_order

    insp = inspect(engine)
    tables = set(insp.get_table_names())
    missing_tables = EXPECTED_TABLES - tables
    if missing_tables:
        print(f"ERROR: Missing tables: {sorted(missing_tables)}")
        return 1

    idem_cols = {c["name"] for c in insp.get_columns("order_idempotency_keys")}
    required_idem_cols = {"status", "checkout_ref", "provider_order_id", "request_fingerprint", "order_id", "payment_id"}
    if not required_idem_cols <= idem_cols:
        print(f"ERROR: Missing order_idempotency_keys columns: {sorted(required_idem_cols - idem_cols)}")
        return 1

    idem_ucs = {u["name"] for u in insp.get_unique_constraints("order_idempotency_keys")}
    pay_ucs = {u["name"] for u in insp.get_unique_constraints("payments")}
    pay_idxs = {i["name"] for i in insp.get_indexes("payments")}
    if "uq_order_idem_user_key" not in idem_ucs:
        print(f"ERROR: Missing uq_order_idem_user_key constraint (found {idem_ucs})")
        return 1
    if "uq_payment_customer_idem" not in pay_ucs:
        print(f"ERROR: Missing uq_payment_customer_idem constraint (found {pay_ucs})")
        return 1
    if "ix_payments_idempotency_key" not in pay_idxs:
        print(f"ERROR: Missing ix_payments_idempotency_key index (found {pay_idxs})")
        return 1

    # 3. Smoke-test order creation, stock deduction, rollback, and concurrent same-key requests
    tag = secrets.token_hex(4)
    created_user_id = None
    created_prod_id = None
    created_order_ids = []
    idem_keys = [f"pg_same_{tag}", f"pg_race_a_{tag}", f"pg_race_b_{tag}", f"pg_race_c_{tag}"]

    db = SessionLocal()
    try:
        user = User(
            name=f"Staging Smoke {tag}",
            email=f"staging.smoke.{tag}@example.com",
            hashed_password="non-login-smoke-hash",
            role="CUSTOMER",
        )
        prod = Product(
            name=f"Staging Smoke Chappal {tag}",
            design="Smoke",
            category="Men Classic",
            material="Leather",
            available_sizes="8,9",
            price=1299.0,
            stock=2,
            is_active=True,
        )
        db.add_all([user, prod])
        db.commit()
        db.refresh(user)
        db.refresh(prod)
        created_user_id = user.id
        created_prod_id = prod.id
    finally:
        db.close()

    try:
        def _same_key(_):
            s = SessionLocal()
            try:
                actor = s.query(User).filter(User.id == created_user_id).first()
                o = create_direct_cod_order(
                    s,
                    actor=actor,
                    route="staging_verify",
                    idem_key=f"pg_same_{tag}",
                    product_id=created_prod_id,
                    product_name=None,
                    size="8",
                    quantity=1,
                    payment_method="COD",
                    customer_id=created_user_id,
                    customer_name=actor.name,
                    customer_phone="9822012345",
                    delivery_address="Staging Verify Address, Kolhapur",
                )
                return o.id, o.order_number
            finally:
                s.close()

        with ThreadPoolExecutor(max_workers=4) as ex:
            same_results = list(ex.map(_same_key, range(4)))
        assert len({r[1] for r in same_results}) == 1, f"Duplicate orders on Postgres same-key race: {same_results}"
        created_order_ids.append(same_results[0][0])

        # Verify stock deducted exactly once (2 -> 1), then race 3 distinct keys for last 1 pair
        s_chk = SessionLocal()
        try:
            assert s_chk.query(Product).filter(Product.id == created_prod_id).first().stock == 1
        finally:
            s_chk.close()

        def _diff_key(idx):
            s = SessionLocal()
            try:
                actor = s.query(User).filter(User.id == created_user_id).first()
                o = create_direct_cod_order(
                    s,
                    actor=actor,
                    route="staging_verify",
                    idem_key=idem_keys[idx + 1],
                    product_id=created_prod_id,
                    product_name=None,
                    size="8",
                    quantity=1,
                    payment_method="COD",
                    customer_id=created_user_id,
                    customer_name=actor.name,
                    customer_phone="9822012345",
                    delivery_address="Staging Verify Address, Kolhapur",
                )
                return ("ok", o.id)
            except Exception:
                return ("oos", None)
            finally:
                s.close()

        with ThreadPoolExecutor(max_workers=3) as ex:
            race_results = list(ex.map(_diff_key, range(3)))
        winners = [oid for st, oid in race_results if st == "ok"]
        assert len(winners) == 1, f"Oversell or deadlock on Postgres distinct-key race: {race_results}"
        created_order_ids.extend(winners)

        print("[staging-verify] PASSED: schema, constraints, idempotency, stock deduction & concurrency verified on PostgreSQL.")
        return 0
    finally:
        # Clean up ONLY this script's uniquely tagged smoke records
        cleanup = SessionLocal()
        try:
            cleanup.query(OrderIdempotency).filter(OrderIdempotency.user_id == created_user_id).delete(synchronize_session=False)
            if created_order_ids:
                cleanup.query(Order).filter(Order.id.in_(created_order_ids)).delete(synchronize_session=False)
            if created_prod_id:
                cleanup.query(Product).filter(Product.id == created_prod_id).delete(synchronize_session=False)
            if created_user_id:
                cleanup.query(User).filter(User.id == created_user_id).delete(synchronize_session=False)
            cleanup.commit()
        finally:
            cleanup.close()


if __name__ == "__main__":
    raise SystemExit(main())
