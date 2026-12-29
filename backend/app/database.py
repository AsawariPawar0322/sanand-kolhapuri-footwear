import datetime
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from .config import settings


def utcnow_naive() -> datetime.datetime:
    """Return timezone-naive UTC datetime compatible with existing SQLite/Postgres DateTime columns."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


# Normalize legacy postgres:// URL scheme for SQLAlchemy 2.0 compatibility
_db_url = (settings.DATABASE_URL or "").strip()
if (settings.is_production or settings.is_staging) and not _db_url.startswith(("postgresql://", "postgres://")):
    raise RuntimeError(
        f"Refusing to start in ENVIRONMENT={settings.ENVIRONMENT} without a PostgreSQL DATABASE_URL."
    )
if _db_url.startswith("postgres://"):
    _db_url = "postgresql+psycopg2://" + _db_url[len("postgres://"):]
elif _db_url.startswith("postgresql://"):
    _db_url = "postgresql+psycopg2://" + _db_url[len("postgresql://"):]

_is_sqlite = _db_url.startswith("sqlite")
connect_args = {"check_same_thread": False, "timeout": 15} if _is_sqlite else {}
engine_kwargs = {"connect_args": connect_args, "echo": False}
if not _is_sqlite:
    engine_kwargs["pool_pre_ping"] = True

engine = create_engine(_db_url, **engine_kwargs)

if _is_sqlite:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn, _connection_record):
        cur = dbapi_conn.cursor()
        try:
            cur.execute("PRAGMA busy_timeout=15000")
            cur.execute("PRAGMA foreign_keys=ON")
        finally:
            cur.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass

def ensure_sqlite_schema():
    """Add missing columns on legacy SQLite databases without losing existing rows."""
    if not settings.DATABASE_URL.startswith("sqlite"):
        return

    expected_columns = {
        "deliveries": {
            "accepted_at": "DATETIME",
            "picked_up_at": "DATETIME",
            "rejection_reason": "TEXT",
        },
        "products": {
            "mrp": "FLOAT",
        },
        "orders": {
            "customer_note": "TEXT",
            "refund_status": "VARCHAR(30) DEFAULT 'None'",
            "stock_restored": "BOOLEAN DEFAULT 0 NOT NULL",
        },
        "customer_profiles": {
            "state": "VARCHAR(100) DEFAULT 'Maharashtra'",
        },
        "payments": {
            "shipping_amount": "FLOAT DEFAULT 0.0",
            "idempotency_key": "VARCHAR(80)",
            "refund_status": "VARCHAR(30) DEFAULT 'None'",
        },
        "order_idempotency_keys": {
            "request_fingerprint": "VARCHAR(64)",
        },
    }

    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table_name, cols in expected_columns.items():
            if table_name not in table_names:
                continue
            existing_cols = {col["name"] for col in inspector.get_columns(table_name)}
            for col_name, col_type in cols.items():
                if col_name not in existing_cols:
                    conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}"))
        if "payments" in table_names:
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_payments_customer_idem "
                "ON payments (customer_id, idempotency_key) "
                "WHERE idempotency_key IS NOT NULL"
            ))
        # Recreate order_idempotency_keys if an older Phase 3.5 table lacks global uniqueness or reservation cols
        if "order_idempotency_keys" in table_names:
            idem_cols = {col["name"] for col in inspector.get_columns("order_idempotency_keys")}
            if "status" not in idem_cols or "payment_id" not in idem_cols or "checkout_ref" not in idem_cols:
                conn.execute(text(
                    "CREATE TABLE IF NOT EXISTS order_idempotency_keys_new ("
                    "id INTEGER PRIMARY KEY, "
                    "user_id INTEGER NOT NULL REFERENCES users(id), "
                    "idempotency_key VARCHAR(80) NOT NULL, "
                    "route VARCHAR(64) NOT NULL, "
                    "status VARCHAR(32) NOT NULL DEFAULT 'completed', "
                    "checkout_ref VARCHAR(64), "
                    "provider_order_id VARCHAR(100), "
                    "order_id INTEGER REFERENCES orders(id), "
                    "payment_id INTEGER REFERENCES payments(id), "
                    "created_at DATETIME, "
                    "updated_at DATETIME, "
                    "CONSTRAINT uq_order_idem_user_key UNIQUE (user_id, idempotency_key))"
                ))
                conn.execute(text(
                    "INSERT OR IGNORE INTO order_idempotency_keys_new "
                    "(id, user_id, idempotency_key, route, status, order_id, created_at, updated_at) "
                    "SELECT id, user_id, idempotency_key, route, 'completed', order_id, created_at, created_at "
                    "FROM order_idempotency_keys"
                ))
                conn.execute(text("DROP TABLE order_idempotency_keys"))
                conn.execute(text("ALTER TABLE order_idempotency_keys_new RENAME TO order_idempotency_keys"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_order_idempotency_keys_user_id ON order_idempotency_keys (user_id)"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_order_idempotency_keys_idempotency_key ON order_idempotency_keys (idempotency_key)"))

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
