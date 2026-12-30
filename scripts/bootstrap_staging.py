"""
Sanand Kolhapuri Footwear (ArtisanOS) — Safe One-Time Staging Bootstrap CLI.

Populates a migrated PostgreSQL staging database with:
  - The 6 authentic Kolhapuri product definitions (insert-if-missing by name)
  - 1 real OWNER account (from BOOTSTRAP_OWNER_EMAIL / BOOTSTRAP_OWNER_PASSWORD)
  - Optional 7 raw-material inventory records (--with-inventory, insert-if-missing)

Never calls Base.metadata.create_all().
Never resets, drops, truncates, deletes, or overwrites existing records.
Never creates fake customers, fake delivery partners, fake orders, or fake payments.
Never prints credentials, password hashes, tokens, raw tracebacks, or database URLs.
No production override exists in this script.
"""
import argparse
import os
import re
import sys
import threading
from contextlib import contextmanager
from typing import Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

MIN_OWNER_PASSWORD_LEN = 12
FORBIDDEN_DB_TOKENS = ("prod", "production", "live", "primary")
_SAFE_DB_TOKEN_RE = re.compile(r"(?:^|[^a-z0-9])(staging|test|sandbox|ci)(?:$|[^a-z0-9])")
_FORBIDDEN_HOST_TOKEN_RE = re.compile(r"(?:^|[^a-z0-9])(prod|production|live|primary)(?:$|[^a-z0-9])")
_SAFE_DB_NAME_RE = re.compile(r"^[a-z0-9_-]+$")
# Deterministic 64-bit signed PostgreSQL advisory lock key for ArtisanOS staging bootstrap
BOOTSTRAP_ADVISORY_LOCK_KEY = 7319426518203419
_LOCAL_LOCK = threading.Lock()

AUTHENTIC_PRODUCTS: List[Dict[str, object]] = [
    {
        "name": "Classic Kolhapuri Chappal",
        "design": "Traditional Bota Puneri",
        "category": "Men Traditional",
        "material": "Vegetable Tanned Buff Leather",
        "available_sizes": "6,7,8,9,10,11",
        "price": 1299.0,
        "stock": 15,
        "image_url": "assets/classic-kolhapuri.jpg",
        "description": "Original Kolhapuri leather chappal handcrafted using century-old vegetable tanning techniques. Distinctive yellow braided thread border.",
    },
    {
        "name": "Traditional Leather Bota",
        "design": "Deep Tan Bota",
        "category": "Men Heritage",
        "material": "Natural Buffalo Hide",
        "available_sizes": "7,8,9,10,11",
        "price": 1499.0,
        "stock": 10,
        "image_url": "assets/traditional-bota.jpg",
        "description": "Heavy-duty traditional Kolhapuri bota with thick hand-stitched sole and classic embossed floral motifs.",
    },
    {
        "name": "Royal Shahu Kolhapuri",
        "design": "Shahu Maharaj Memorial Royal Cut",
        "category": "Premium Luxury",
        "material": "Full Grain Tan Leather",
        "available_sizes": "7,8,9,10",
        "price": 1899.0,
        "stock": 8,
        "image_url": "assets/royal-shahu.jpg",
        "description": "Regal Kolhapuri footwear inspired by the historic royal courts of Chhatrapati Shahu Maharaj. Finished with natural beeswax polish.",
    },
    {
        "name": "Mojari Style Handcrafted",
        "design": "Pointed Toe Mojari",
        "category": "Festive / Wedding",
        "material": "Supple Tan Leather",
        "available_sizes": "6,7,8,9,10",
        "price": 1699.0,
        "stock": 12,
        "image_url": "assets/mojari-handcrafted.jpg",
        "description": "Festive mojari style Kolhapuri with braided cord detailing, padded insole, and curved arch support.",
    },
    {
        "name": "Kapashi Antique Design",
        "design": "Kapashi Fine Threading",
        "category": "Men Classic",
        "material": "Hard Buff Leather",
        "available_sizes": "8,9,10",
        "price": 1399.0,
        "stock": 6,
        "image_url": "assets/kapashi-antique.jpg",
        "description": "Celebrated Kapashi pattern recognized for micro-braided leather stitching and high durability.",
    },
    {
        "name": "Kolhapuri Open Toe Elegance",
        "design": "Open Toe Strap",
        "category": "Unisex Casual",
        "material": "Soft Tanned Calfskin",
        "available_sizes": "5,6,7,8,9",
        "price": 1199.0,
        "stock": 14,
        "image_url": "assets/open-toe-elegance.jpg",
        "description": "Lightweight contemporary open-toe chappal ideal for warm climates and casual everyday comfort.",
    },
]

AUTHENTIC_INVENTORY: List[Dict[str, object]] = [
    {"name": "Buff Leather Hide", "category": "Raw Material", "quantity": 45.0, "unit": "sq. ft", "min_stock": 20.0, "supplier": "Kolhapur Leather Market"},
    {"name": "Vegetable Tanned Hides", "category": "Raw Material", "quantity": 22.0, "unit": "sq. ft", "min_stock": 15.0, "supplier": "Rukadi Tanners"},
    {"name": "Hand-cut Leather Soles", "category": "Component", "quantity": 28.0, "unit": "pairs", "min_stock": 25.0, "supplier": "Bhanudas Workshop Store"},
    {"name": "Waxed Cotton Thread", "category": "Stitching Material", "quantity": 6.0, "unit": "rolls", "min_stock": 12.0, "supplier": "Mahalaxmi Threads"},
    {"name": "Traditional Leather Polish", "category": "Finishing Material", "quantity": 3.0, "unit": "tins", "min_stock": 8.0, "supplier": "Shahupuri Chemical Traders"},
    {"name": "Decorative Brass Buckles", "category": "Accessory", "quantity": 0.0, "unit": "pcs", "min_stock": 20.0, "supplier": "Udyam Nagar Brass Works"},
    {"name": "Adhesive & Rubber Cement", "category": "Chemical / Binding", "quantity": 2.5, "unit": "litres", "min_stock": 6.0, "supplier": "Kagal Industrial Supply"},
]


class BootstrapError(RuntimeError):
    """Raised when staging bootstrap pre-flight checks or inputs fail."""


def redact_db_url(raw_url: str) -> str:
    """Return a log-safe URL with username, password, and query parameters removed."""
    try:
        parts = urlsplit((raw_url or "").strip())
        host = parts.hostname or "unknown-host"
        port = f":{parts.port}" if parts.port else ""
        return urlunsplit((parts.scheme, f"***@{host}{port}", parts.path, "", ""))
    except Exception:
        return "<redacted-db-url>"


def normalize_postgres_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg2://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url


def _safe_db_label(db_name: str) -> str:
    return db_name if _SAFE_DB_NAME_RE.fullmatch(db_name) else "<redacted-db-name>"


def validate_staging_pg_url(raw_url: str) -> str:
    """
    Validate and normalize a PostgreSQL staging database URL.
    Adapted from backend/tests/conftest.py / scripts/verify_postgres_staging.py,
    with NO production override allowed.
    """
    db_clean = (raw_url or "").strip()
    if not db_clean.startswith(("postgresql://", "postgres://", "postgresql+psycopg2://")):
        raise BootstrapError(
            "Refusing to run without a PostgreSQL DATABASE_URL (sqlite and other schemes are disallowed)."
        )

    try:
        parsed = urlsplit(db_clean)
    except Exception:
        raise BootstrapError("Invalid DATABASE_URL format.") from None

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise BootstrapError("DATABASE_URL must include an explicit database hostname.")

    db_name = (parsed.path or "").lstrip("/").strip().lower()
    if not db_name:
        raise BootstrapError("DATABASE_URL must include an explicit database name.")

    if "/" in db_name:
        raise BootstrapError("DATABASE_URL contains an ambiguous database path.")

    safe_label = _safe_db_label(db_name)
    if any(tok in db_name for tok in FORBIDDEN_DB_TOKENS):
        raise BootstrapError(
            f"Refusing to bootstrap database '{safe_label}' (contains production/live/primary indicator)."
        )
    if _FORBIDDEN_HOST_TOKEN_RE.search(host):
        raise BootstrapError(
            "Refusing to bootstrap database host containing a production/live/primary indicator."
        )

    if not _SAFE_DB_TOKEN_RE.search(db_name):
        raise BootstrapError(
            f"Refusing to bootstrap unrecognized database '{safe_label}'. "
            "Database name must explicitly include one of: staging, test, sandbox, ci."
        )

    return normalize_postgres_url(db_clean)


def validate_staging_environment(
    *,
    environment: str,
    confirm_staging: bool,
    database_url: str,
) -> str:
    if not confirm_staging:
        raise BootstrapError("Refusing to run without explicit --confirm-staging flag.")

    env_clean = (environment or "").strip().lower()
    if env_clean != "staging":
        raise BootstrapError(
            f"Refusing to run when ENVIRONMENT='{environment or '<unset>'}'. Required: ENVIRONMENT=staging."
        )

    return validate_staging_pg_url(database_url)


def validate_owner_credentials(email: str, password: str) -> Tuple[str, str]:
    from email_validator import EmailNotValidError, validate_email

    raw_email = (email or "").strip()
    if not raw_email:
        raise BootstrapError("BOOTSTRAP_OWNER_EMAIL is required.")
    try:
        info = validate_email(raw_email, check_deliverability=False)
        clean_email = info.normalized.lower()
    except EmailNotValidError:
        raise BootstrapError("Invalid BOOTSTRAP_OWNER_EMAIL format.") from None

    raw_password = password or ""
    if len(raw_password) < MIN_OWNER_PASSWORD_LEN:
        raise BootstrapError(
            f"BOOTSTRAP_OWNER_PASSWORD must be at least {MIN_OWNER_PASSWORD_LEN} characters long."
        )
    if not raw_password.strip():
        raise BootstrapError("BOOTSTRAP_OWNER_PASSWORD cannot be whitespace only.")
    return clean_email, raw_password


def verify_alembic_at_head(engine, alembic_ini_path: Optional[str] = None) -> Tuple[str, ...]:
    from alembic.config import Config
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory
    from sqlalchemy import inspect

    ini_path = alembic_ini_path or os.path.join(_ROOT, "alembic.ini")
    if not os.path.exists(ini_path):
        raise BootstrapError("alembic.ini not found; cannot verify migration state.")

    cfg = Config(ini_path)
    script = ScriptDirectory.from_config(cfg)
    expected_heads = tuple(sorted(script.get_heads()))
    if not expected_heads:
        raise BootstrapError("No Alembic head revisions found in repository.")

    insp = inspect(engine)
    if "alembic_version" not in insp.get_table_names():
        raise BootstrapError("Database migrations are missing (alembic_version table not found). Run `alembic upgrade head` first.")

    with engine.connect() as conn:
        current_heads = tuple(sorted(MigrationContext.configure(conn).get_current_heads()))

    if not current_heads:
        raise BootstrapError("Database has no applied Alembic revision. Run `alembic upgrade head` first.")
    if current_heads != expected_heads:
        raise BootstrapError(
            f"Database migrations are outdated/mismatched: current={list(current_heads)}, expected={list(expected_heads)}."
        )
    return current_heads


@contextmanager
def acquire_bootstrap_lock(engine, lock_key: int = BOOTSTRAP_ADVISORY_LOCK_KEY) -> Iterator[None]:
    """
    Serialize concurrent bootstrap executions.
    Uses a session-level PostgreSQL advisory lock on PostgreSQL engines;
    uses an in-process mutex on non-PostgreSQL engines (for isolated unit tests only).
    Always releases the lock on success and failure.
    """
    from sqlalchemy import text

    if engine.dialect.name == "postgresql":
        lock_conn = engine.connect()
        acquired = False
        try:
            lock_conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": lock_key})
            lock_conn.commit()
            acquired = True
            yield
        finally:
            try:
                if acquired:
                    lock_conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key})
                    lock_conn.commit()
            finally:
                lock_conn.close()
    else:
        with _LOCAL_LOCK:
            yield


def apply_bootstrap_records(
    db,
    *,
    owner_email: str,
    owner_password: str,
    owner_name: str = "Bhanudas",
    owner_phone: Optional[str] = None,
    with_inventory: bool = False,
) -> Dict[str, int]:
    """Insert missing products, 1 OWNER account, and optional inventory. Never overwrites or deletes."""
    from backend.app.auth import get_password_hash
    from backend.app.models import InventoryItem, Product, User

    clean_email, clean_password = validate_owner_credentials(owner_email, owner_password)
    clean_name = (owner_name or "Bhanudas").strip() or "Bhanudas"
    clean_phone = (owner_phone or "").strip() or None

    summary = {
        "products_created": 0,
        "products_skipped": 0,
        "owner_created": 0,
        "owner_skipped": 0,
        "inventory_created": 0,
        "inventory_skipped": 0,
    }

    try:
        # 1. Six authentic Kolhapuri products (deduped individually by name)
        for item in AUTHENTIC_PRODUCTS:
            existing_product = db.query(Product).filter(Product.name == item["name"]).first()
            if existing_product:
                summary["products_skipped"] += 1
                continue
            db.add(Product(**item, is_active=True))
            summary["products_created"] += 1

        # 2. Single OWNER account (never reset existing password or role)
        existing_owner = db.query(User).filter(User.email == clean_email).first()
        if existing_owner:
            summary["owner_skipped"] += 1
        else:
            db.add(User(
                name=clean_name,
                email=clean_email,
                phone=clean_phone,
                hashed_password=get_password_hash(clean_password),
                role="OWNER",
            ))
            summary["owner_created"] += 1

        # 3. Optional raw-material inventory (insert-if-missing, never overwrite quantities)
        if with_inventory:
            for mat in AUTHENTIC_INVENTORY:
                existing_mat = db.query(InventoryItem).filter(InventoryItem.name == mat["name"]).first()
                if existing_mat:
                    summary["inventory_skipped"] += 1
                    continue
                db.add(InventoryItem(**mat))
                summary["inventory_created"] += 1

        db.commit()
        return summary
    except Exception:
        db.rollback()
        raise


def run_bootstrap(
    *,
    environment: str,
    confirm_staging: bool,
    database_url: str,
    owner_email: str,
    owner_password: str,
    owner_name: str = "Bhanudas",
    owner_phone: Optional[str] = None,
    with_inventory: bool = False,
) -> Dict[str, int]:
    """Full fail-fast staging bootstrap flow using an isolated SQLAlchemy engine and advisory lock."""
    pg_url = validate_staging_environment(
        environment=environment,
        confirm_staging=confirm_staging,
        database_url=database_url,
    )
    validate_owner_credentials(owner_email, owner_password)

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    # Ensure backend.app imports see the validated staging URL & never fall back to SQLite
    os.environ["ENVIRONMENT"] = "staging"
    os.environ["DATABASE_URL"] = pg_url

    engine = create_engine(pg_url, pool_pre_ping=True, echo=False)
    try:
        heads = verify_alembic_at_head(engine)
        print(f"[bootstrap-staging] Target database: {redact_db_url(pg_url)}")
        print(f"[bootstrap-staging] Alembic head verified: {list(heads)}")

        Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        with acquire_bootstrap_lock(engine):
            db = Session()
            try:
                summary = apply_bootstrap_records(
                    db,
                    owner_email=owner_email,
                    owner_password=owner_password,
                    owner_name=owner_name,
                    owner_phone=owner_phone,
                    with_inventory=with_inventory,
                )
            finally:
                db.close()

        print(
            "[bootstrap-staging] Completed: "
            f"products(created={summary['products_created']}, skipped={summary['products_skipped']}), "
            f"owner(created={summary['owner_created']}, skipped={summary['owner_skipped']}), "
            f"inventory(created={summary['inventory_created']}, skipped={summary['inventory_skipped']})"
        )
        return summary
    finally:
        engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Safely bootstrap Sanand Kolhapuri Footwear staging PostgreSQL database (idempotent, no fake orders)."
    )
    parser.add_argument(
        "--confirm-staging",
        action="store_true",
        help="Required explicit confirmation to write initial bootstrap rows to staging.",
    )
    parser.add_argument(
        "--with-inventory",
        action="store_true",
        help="Also insert missing workshop raw-material inventory items (never overwrites quantities).",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        run_bootstrap(
            environment=os.getenv("ENVIRONMENT", ""),
            confirm_staging=args.confirm_staging,
            database_url=os.getenv("DATABASE_URL", ""),
            owner_email=os.getenv("BOOTSTRAP_OWNER_EMAIL", ""),
            owner_password=os.getenv("BOOTSTRAP_OWNER_PASSWORD", ""),
            owner_name=os.getenv("BOOTSTRAP_OWNER_NAME", "Bhanudas"),
            owner_phone=os.getenv("BOOTSTRAP_OWNER_PHONE", ""),
            with_inventory=args.with_inventory,
        )
        return 0
    except BootstrapError as exc:
        print(f"[bootstrap-staging] ABORTED: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(
            f"[bootstrap-staging] ABORTED: Unexpected {type(exc).__name__} during staging bootstrap. "
            "Verify database connectivity, credentials, and migration state (details suppressed).",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
