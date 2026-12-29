import atexit
import os
import sys
import tempfile
from urllib.parse import urlparse

# Ensure project root and backend dir are in python path for all tests
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

if project_root not in sys.path:
    sys.path.insert(0, project_root)
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)


def validate_staging_pg_url(raw_url: str, allow_override: bool = False) -> str:
    """
    Validate and normalize a PostgreSQL staging/test database URL.
    Refuses non-PostgreSQL URLs, production/live database names, or ambiguous names
    unless explicitly confirmed via ALLOW_STAGING_TEST_DB=true.
    """
    url = (raw_url or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if not url.startswith("postgresql://"):
        raise RuntimeError("STAGING_TEST_DATABASE_URL must be a PostgreSQL URL (postgresql:// or postgres://).")

    parsed = urlparse(url)
    db_name = (parsed.path or "").lstrip("/").lower()
    if not db_name:
        raise RuntimeError("STAGING_TEST_DATABASE_URL must include an explicit database name.")

    forbidden_tokens = ("prod", "production", "live", "primary")
    if any(tok in db_name for tok in forbidden_tokens):
        raise RuntimeError(
            f"Refusing to run tests against database '{db_name}' (looks like production/live)."
        )

    safe_tokens = ("staging", "test", "ci", "sandbox")
    if not allow_override and not any(tok in db_name for tok in safe_tokens):
        raise RuntimeError(
            f"Refusing to run tests against unrecognized database '{db_name}'. "
            "Name it with 'staging' or 'test', or set ALLOW_STAGING_TEST_DB=true explicitly."
        )
    return url


def redact_db_url(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.hostname or "unknown-host"
    port = f":{parsed.port}" if parsed.port else ""
    db = parsed.path or ""
    return f"{parsed.scheme}://***@{host}{port}{db}"


_staging_url_raw = os.getenv("STAGING_TEST_DATABASE_URL", "").strip()
if _staging_url_raw:
    # Honor explicit staging PostgreSQL DB; NEVER silently replace it with SQLite.
    _allow = os.getenv("ALLOW_STAGING_TEST_DB", "false").lower() in ("1", "true", "yes")
    _validated_pg = validate_staging_pg_url(_staging_url_raw, allow_override=_allow)
    os.environ["DATABASE_URL"] = _validated_pg
    os.environ.setdefault("ENVIRONMENT", "development")
    os.environ.setdefault("DEMO_MODE", "true")
    print(f"[conftest] Running tests against staging PostgreSQL: {redact_db_url(_validated_pg)}")
else:
    # Isolate default pytest runs onto a fresh temporary SQLite database so live artisanos.db is never mutated
    _test_db_fd, _test_db_path = tempfile.mkstemp(prefix="artisanos_test_", suffix=".db")
    os.close(_test_db_fd)
    os.environ["DATABASE_URL"] = "sqlite:///" + _test_db_path.replace("\\", "/")
    os.environ["ENVIRONMENT"] = "development"
    os.environ["DEMO_MODE"] = "true"

    def _cleanup_test_db():
        try:
            if os.path.exists(_test_db_path):
                os.remove(_test_db_path)
        except OSError:
            pass

    atexit.register(_cleanup_test_db)
