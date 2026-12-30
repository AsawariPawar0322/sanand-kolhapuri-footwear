"""
Test-only session JWT token cache so unrelated test modules reuse valid tokens
instead of exhausting the production single-IP login rate limiter (60 / 300s).
Never import from production code; tests that exercise auth/rate-limiting still call /api/auth/login directly.
"""
from typing import Dict, Tuple
from fastapi.testclient import TestClient

_TOKEN_CACHE: Dict[Tuple[str, str], str] = {}


def cached_auth_headers(client: TestClient, email: str, password: str) -> dict:
    key = (email.strip().lower(), password)
    token = _TOKEN_CACHE.get(key)
    if not token:
        res = client.post("/api/auth/login", json={"email": email, "password": password})
        assert res.status_code == 200, res.text
        token = res.json()["access_token"]
        _TOKEN_CACHE[key] = token
    return {"Authorization": f"Bearer {token}"}
