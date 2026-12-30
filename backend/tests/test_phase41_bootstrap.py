"""
Phase 4.1 — SITE_URL hardening & safe staging bootstrap verification tests.
Runs strictly against isolated temporary SQLite databases — never touches local artisanos.db or staging PostgreSQL.
"""
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.auth import get_password_hash, verify_password
from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import (
    DeliveryItem,
    InventoryItem,
    Order,
    Payment,
    Product,
    ProductionItem,
    User,
)
import scripts.bootstrap_staging as bootstrap_mod
from scripts.bootstrap_staging import (
    AUTHENTIC_INVENTORY,
    AUTHENTIC_PRODUCTS,
    BOOTSTRAP_ADVISORY_LOCK_KEY,
    BootstrapError,
    acquire_bootstrap_lock,
    apply_bootstrap_records,
    main as bootstrap_main,
    run_bootstrap,
    validate_owner_credentials,
    validate_staging_pg_url,
    verify_alembic_at_head,
)

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
client = TestClient(app)


def _create_isolated_migrated_db(tmp_path, target="head"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "isolated_bootstrap.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    if target is not None:
        env = os.environ.copy()
        env["ENVIRONMENT"] = "test"
        env["DATABASE_URL"] = db_url
        res = subprocess.run(
            [sys.executable, "-m", "alembic", "-x", f"url={db_url}", "upgrade", target],
            cwd=_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"alembic upgrade {target} failed: {res.stderr}"
    eng = create_engine(db_url, connect_args={"check_same_thread": False})
    return eng, sessionmaker(autocommit=False, autoflush=False, bind=eng)


def test_site_url_normalization_and_sitemap_xml(monkeypatch):
    # Trailing slash + surrounding whitespace stripped cleanly for /api/config/public and /sitemap.xml
    monkeypatch.setattr(settings, "SITE_URL", "  https://store.example.test///  ")

    cfg = client.get("/api/config/public")
    assert cfg.status_code == 200
    assert cfg.json()["site_url"] == "https://store.example.test"

    sm = client.get("/sitemap.xml")
    assert sm.status_code == 200
    assert "application/xml" in sm.headers.get("content-type", "")
    root = ET.fromstring(sm.text)
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [el.text for el in root.findall("s:url/s:loc", ns)]
    assert "https://store.example.test/" in locs
    assert "https://store.example.test/policies.html" in locs
    assert all(loc.startswith("https://store.example.test/") for loc in locs)
    assert all("///" not in loc for loc in locs)

    # XML-special characters in SITE_URL are escaped safely so output stays valid XML
    monkeypatch.setattr(settings, "SITE_URL", "https://store.example.test/shop?a=1&b=2/")
    sm_esc = client.get("/sitemap.xml")
    assert sm_esc.status_code == 200
    assert "&amp;" in sm_esc.text
    root_esc = ET.fromstring(sm_esc.text)
    locs_esc = [el.text for el in root_esc.findall("s:url/s:loc", ns)]
    assert "https://store.example.test/shop?a=1&b=2/" in locs_esc

    # Empty SITE_URL falls back cleanly to request base_url
    monkeypatch.setattr(settings, "SITE_URL", "")
    cfg_empty = client.get("/api/config/public")
    assert cfg_empty.json()["site_url"] == ""
    sm_empty = client.get("/sitemap.xml")
    assert sm_empty.status_code == 200
    ET.fromstring(sm_empty.text)


def test_bootstrap_refuses_outside_staging():
    with pytest.raises(BootstrapError, match="ENVIRONMENT"):
        run_bootstrap(
            environment="production",
            confirm_staging=True,
            database_url="postgresql://u:p@staging-host:5432/sanand_staging",
            owner_email="owner@example.com",
            owner_password="VeryStrongPassword123!",
        )

    with pytest.raises(BootstrapError, match="ENVIRONMENT"):
        run_bootstrap(
            environment="development",
            confirm_staging=True,
            database_url="postgresql://u:p@staging-host:5432/sanand_staging",
            owner_email="owner@example.com",
            owner_password="VeryStrongPassword123!",
        )


def test_bootstrap_refuses_without_confirm_flag():
    with pytest.raises(BootstrapError, match="--confirm-staging"):
        run_bootstrap(
            environment="staging",
            confirm_staging=False,
            database_url="postgresql://u:p@staging-host:5432/sanand_staging",
            owner_email="owner@example.com",
            owner_password="VeryStrongPassword123!",
        )

    rc = bootstrap_main([])
    assert rc == 2


def test_bootstrap_refuses_sqlite_database_url():
    with pytest.raises(BootstrapError, match="PostgreSQL"):
        run_bootstrap(
            environment="staging",
            confirm_staging=True,
            database_url="sqlite:///./tmp.db",
            owner_email="owner@example.com",
            owner_password="VeryStrongPassword123!",
        )


def test_bootstrap_refuses_missing_or_outdated_migrations(tmp_path):
    # Missing migrations (empty DB without alembic_version table)
    empty_eng, _ = _create_isolated_migrated_db(tmp_path / "empty", target=None)
    try:
        with pytest.raises(BootstrapError, match="missing"):
            verify_alembic_at_head(empty_eng)
    finally:
        empty_eng.dispose()

    # Outdated migration (at 0001 instead of head 0003)
    old_eng, _ = _create_isolated_migrated_db(tmp_path / "old", target="0001_initial_schema")
    try:
        with pytest.raises(BootstrapError, match="outdated"):
            verify_alembic_at_head(old_eng)
    finally:
        old_eng.dispose()


def test_bootstrap_owner_credential_validation():
    with pytest.raises(BootstrapError, match="12 characters"):
        validate_owner_credentials("owner@example.com", "ShortPwd1!")

    with pytest.raises(BootstrapError, match="Invalid"):
        validate_owner_credentials("not-an-email", "VeryStrongPassword123!")

    with pytest.raises(BootstrapError, match="whitespace"):
        validate_owner_credentials("owner@example.com", " " * 14)

    email, pwd = validate_owner_credentials("Owner@Example.COM", "VeryStrongPassword123!")
    assert email == "owner@example.com"
    assert pwd == "VeryStrongPassword123!"


def test_bootstrap_products_owner_inventory_idempotency_and_no_fake_orders(tmp_path, capsys):
    # Ensure isolated DB directory exists
    db_dir = tmp_path / "head"
    db_dir.mkdir()
    eng, Session = _create_isolated_migrated_db(db_dir, target="head")
    try:
        # Verify Alembic head check passes on fully migrated isolated DB
        heads = verify_alembic_at_head(eng)
        assert heads == ("0003_idempotency_fingerprint",)

        owner_email = "atelier.owner@example.com"
        owner_pwd = "BootstrapStrongPass#2026"
        new_attempt_pwd = "DifferentStrongPass#2027"

        # First run: creates 6 products, 1 OWNER, 0 inventory (flag off), 0 fake orders/payments/customers
        db = Session()
        try:
            s1 = apply_bootstrap_records(
                db,
                owner_email=owner_email,
                owner_password=owner_pwd,
                owner_name="Bhanudas Test",
                with_inventory=False,
            )
            assert s1 == {
                "products_created": 6,
                "products_skipped": 0,
                "owner_created": 1,
                "owner_skipped": 0,
                "inventory_created": 0,
                "inventory_skipped": 0,
            }

            prods = db.query(Product).order_by(Product.id.asc()).all()
            assert len(prods) == 6
            expected_by_name = {p["name"]: p for p in AUTHENTIC_PRODUCTS}
            for p in prods:
                ref = expected_by_name[p.name]
                assert p.description == ref["description"]
                assert p.price == ref["price"]
                assert p.available_sizes == ref["available_sizes"]
                assert p.material == ref["material"]
                assert p.image_url == ref["image_url"]
                assert p.stock == ref["stock"]
                assert p.is_active is True

            owners = db.query(User).all()
            assert len(owners) == 1
            owner = owners[0]
            assert owner.email == owner_email
            assert owner.role == "OWNER"
            assert owner.hashed_password != owner_pwd
            assert verify_password(owner_pwd, owner.hashed_password)

            assert db.query(Order).count() == 0
            assert db.query(Payment).count() == 0
            assert db.query(ProductionItem).count() == 0
            assert db.query(DeliveryItem).count() == 0
            assert db.query(InventoryItem).count() == 0
            assert db.query(User).filter(User.role != "OWNER").count() == 0

            # Second run with different password + --with-inventory:
            # skips existing 6 products and existing owner (does NOT reset password!), adds 7 inventory items
            s2 = apply_bootstrap_records(
                db,
                owner_email=owner_email,
                owner_password=new_attempt_pwd,
                with_inventory=True,
            )
            assert s2 == {
                "products_created": 0,
                "products_skipped": 6,
                "owner_created": 0,
                "owner_skipped": 1,
                "inventory_created": len(AUTHENTIC_INVENTORY),
                "inventory_skipped": 0,
            }

            db.refresh(owner)
            assert verify_password(owner_pwd, owner.hashed_password)
            assert not verify_password(new_attempt_pwd, owner.hashed_password)

            # Mutate one inventory quantity and re-run to confirm quantities are never overwritten
            first_mat = db.query(InventoryItem).filter(InventoryItem.name == "Buff Leather Hide").first()
            first_mat.quantity = 99.5
            db.commit()

            s3 = apply_bootstrap_records(
                db,
                owner_email=owner_email,
                owner_password=new_attempt_pwd,
                with_inventory=True,
            )
            assert s3 == {
                "products_created": 0,
                "products_skipped": 6,
                "owner_created": 0,
                "owner_skipped": 1,
                "inventory_created": 0,
                "inventory_skipped": len(AUTHENTIC_INVENTORY),
            }
            assert db.query(Product).count() == 6
            assert db.query(User).count() == 1
            assert db.query(InventoryItem).count() == len(AUTHENTIC_INVENTORY)
            db.refresh(first_mat)
            assert first_mat.quantity == 99.5
            assert owner_pwd not in capsys.readouterr().out
        finally:
            db.close()
    finally:
        eng.dispose()


def test_bootstrap_existing_owner_and_partial_product_protection(tmp_path):
    db_dir = tmp_path / "partial"
    db_dir.mkdir()
    eng, Session = _create_isolated_migrated_db(db_dir, target="head")
    try:
        db = Session()
        try:
            # Pre-seed an existing owner and one product (modified price) before bootstrap runs
            existing_pwd = "OriginalOwnerPass#999"
            db.add(User(
                name="Existing Owner",
                email="owner.pre@example.com",
                hashed_password=get_password_hash(existing_pwd),
                role="OWNER",
            ))
            db.add(Product(
                name="Classic Kolhapuri Chappal",
                price=1555.0,
                stock=3,
                available_sizes="6,7,8",
                is_active=True,
            ))
            db.commit()

            summary = apply_bootstrap_records(
                db,
                owner_email="owner.pre@example.com",
                owner_password="ReplacementAttempt#888",
            )
            assert summary["products_created"] == 5
            assert summary["products_skipped"] == 1
            assert summary["owner_created"] == 0
            assert summary["owner_skipped"] == 1

            # Existing product & owner password remain completely untouched
            classic = db.query(Product).filter(Product.name == "Classic Kolhapuri Chappal").first()
            assert classic.price == 1555.0
            assert classic.stock == 3
            owner = db.query(User).filter(User.email == "owner.pre@example.com").first()
            assert verify_password(existing_pwd, owner.hashed_password)
        finally:
            db.close()
    finally:
        eng.dispose()


def test_bootstrap_rejects_production_live_and_unrecognized_db_names():
    for bad_url in (
        "postgresql://user:secret@host:5432/sanand_prod",
        "postgresql://user:secret@host:5432/sanand_production",
        "postgres://user:secret@host:5432/sanand_primary",
        "postgresql://user:secret@prod.db.internal:5432/sanand_staging",
    ):
        with pytest.raises(BootstrapError, match="production/live/primary"):
            validate_staging_pg_url(bad_url)

    for live_url in (
        "postgresql://user:secret@host:5432/sanand_live",
        "postgres://user:secret@host:5432/live_store",
    ):
        with pytest.raises(BootstrapError, match="production/live/primary"):
            validate_staging_pg_url(live_url)

    for missing_id_url in (
        "postgresql://user:secret@host:5432/sanand_db",
        "postgresql://user:secret@host:5432/artisanos",
        "postgresql://user:secret@host:5432/official_db",
        "postgresql://user:secret@host:5432/",
        "postgresql:///sanand_staging",
        "postgresql://user:secret@host:5432/sanand_staging/extra",
    ):
        with pytest.raises(BootstrapError):
            validate_staging_pg_url(missing_id_url)


def test_bootstrap_accepts_valid_staging_postgres_urls():
    cases = (
        ("postgres://u:p@host.example:5432/sanand_staging", "postgresql+psycopg2://u:p@host.example:5432/sanand_staging"),
        ("postgresql://u:p@host.example:5432/sanand-test", "postgresql+psycopg2://u:p@host.example:5432/sanand-test"),
        ("postgresql://u:p@host.example:5432/app_sandbox", "postgresql+psycopg2://u:p@host.example:5432/app_sandbox"),
        ("postgresql://u:p@host.example:5432/ci_db", "postgresql+psycopg2://u:p@host.example:5432/ci_db"),
        ("postgresql+psycopg2://u:p@host.example:5432/staging", "postgresql+psycopg2://u:p@host.example:5432/staging"),
    )
    for raw, expected in cases:
        assert validate_staging_pg_url(raw) == expected


def test_bootstrap_main_sanitizes_unexpected_exceptions(monkeypatch, capsys):
    secret_url = "postgresql://admin:UltraSecretDbPass!99@db.example:5432/sanand_staging"
    secret_pwd = "SuperSecretOwnerPwd#99"
    secret_tok = "tok_secret_xyz123"

    def _boom(**_kwargs):
        raise RuntimeError(f"driver failed for {secret_url} pwd={secret_pwd} token={secret_tok}")

    monkeypatch.setattr(bootstrap_mod, "run_bootstrap", _boom)
    rc = bootstrap_main(["--confirm-staging"])
    captured = capsys.readouterr()

    assert rc == 1
    assert "RuntimeError" in captured.err
    assert secret_url not in captured.err and secret_url not in captured.out
    assert "UltraSecretDbPass!99" not in captured.err and "UltraSecretDbPass!99" not in captured.out
    assert secret_pwd not in captured.err and secret_pwd not in captured.out
    assert secret_tok not in captured.err and secret_tok not in captured.out
    assert "Traceback" not in captured.err


def test_bootstrap_rolls_back_transaction_on_failure(tmp_path, monkeypatch):
    db_dir = tmp_path / "rollback"
    db_dir.mkdir()
    eng, Session = _create_isolated_migrated_db(db_dir, target="head")
    try:
        def _fail_hash(_password):
            raise RuntimeError("simulated hashing failure")

        monkeypatch.setattr("backend.app.auth.get_password_hash", _fail_hash)
        db = Session()
        try:
            with pytest.raises(RuntimeError, match="simulated hashing failure"):
                apply_bootstrap_records(
                    db,
                    owner_email="rollback.owner@example.com",
                    owner_password="StrongRollbackPass#123",
                    with_inventory=True,
                )
            # Transaction rolled back cleanly: 0 products, 0 owners, 0 inventory persisted
            assert db.query(Product).count() == 0
            assert db.query(User).count() == 0
            assert db.query(InventoryItem).count() == 0
        finally:
            db.close()
    finally:
        eng.dispose()


def test_bootstrap_concurrent_execution_creates_no_duplicates(tmp_path):
    db_dir = tmp_path / "concurrent"
    db_dir.mkdir()
    eng, Session = _create_isolated_migrated_db(db_dir, target="head")
    try:
        def _worker(_idx):
            with acquire_bootstrap_lock(eng):
                db = Session()
                try:
                    return apply_bootstrap_records(
                        db,
                        owner_email="concurrent.owner@example.com",
                        owner_password="ConcurrentStrong#2026",
                        with_inventory=True,
                    )
                finally:
                    db.close()

        with ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(_worker, range(4)))

        assert sum(r["products_created"] for r in results) == 6
        assert sum(r["owner_created"] for r in results) == 1
        assert sum(r["inventory_created"] for r in results) == len(AUTHENTIC_INVENTORY)

        db = Session()
        try:
            assert db.query(Product).count() == 6
            assert db.query(User).count() == 1
            assert db.query(InventoryItem).count() == len(AUTHENTIC_INVENTORY)
        finally:
            db.close()
    finally:
        eng.dispose()


def test_postgres_advisory_lock_always_unlocks_on_failure():
    events = []

    class _FakeDialect:
        name = "postgresql"

    class _FakeConn:
        def execute(self, stmt, params=None):
            events.append(("exec", str(stmt), params))

        def commit(self):
            events.append(("commit",))

        def close(self):
            events.append(("close",))

    class _FakeEngine:
        dialect = _FakeDialect()

        def connect(self):
            events.append(("connect",))
            return _FakeConn()

    with pytest.raises(RuntimeError, match="boom inside lock"):
        with acquire_bootstrap_lock(_FakeEngine()):
            events.append(("body",))
            raise RuntimeError("boom inside lock")

    assert events[0] == ("connect",)
    assert events[1][0] == "exec" and "pg_advisory_lock" in events[1][1]
    assert events[1][2] == {"key": BOOTSTRAP_ADVISORY_LOCK_KEY}
    assert events[2] == ("commit",)
    assert events[3] == ("body",)
    assert events[4][0] == "exec" and "pg_advisory_unlock" in events[4][1]
    assert events[4][2] == {"key": BOOTSTRAP_ADVISORY_LOCK_KEY}
    assert events[5] == ("commit",)
    assert events[6] == ("close",)
