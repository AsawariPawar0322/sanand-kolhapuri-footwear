from sqlalchemy import create_engine, inspect, text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from .config import settings

# Handle SQLite connect_args
connect_args = {"check_same_thread": False} if settings.DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(
    settings.DATABASE_URL,
    connect_args=connect_args,
    echo=False
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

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

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
