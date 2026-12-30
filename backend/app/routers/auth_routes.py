import ipaddress
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User, CustomerProfile
from ..schemas import UserLogin, UserRegister, Token, ChangePasswordRequest
from ..auth import verify_password, get_password_hash, create_access_token, get_current_user
from ..config import settings

router = APIRouter(prefix="/auth", tags=["Authentication"])

# Lightweight in-memory sliding-window rate limiter for brute-force protection.
# LIMITATION: State is per-process and resets on restart/cold start (acceptable for
# single-worker WEB_CONCURRENCY=1 staging; use Redis/WAF rate limits when scaling out).
_RATE_LOCK = threading.Lock()
_ATTEMPTS = defaultdict(deque)
_MAX_RATE_BUCKETS = 10_000


def _sweep_expired_buckets(now: float, max_window: int = 600) -> None:
    """Remove only expired buckets; never evict active attacker buckets to reset throttling."""
    stale = [k for k, q in _ATTEMPTS.items() if not q or now - q[-1] > max_window]
    for k in stale:
        _ATTEMPTS.pop(k, None)


def _check_rate_limit(key: str, limit: int, window_seconds: int) -> None:
    now = time.monotonic()
    with _RATE_LOCK:
        if key not in _ATTEMPTS and len(_ATTEMPTS) >= _MAX_RATE_BUCKETS:
            _sweep_expired_buckets(now)
            if len(_ATTEMPTS) >= _MAX_RATE_BUCKETS:
                # Fail closed instead of evicting active throttle records or exceeding memory cap
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many attempts right now. Please wait a few minutes and try again.",
                )
        bucket = _ATTEMPTS[key]
        while bucket and now - bucket[0] > window_seconds:
            bucket.popleft()
        if len(bucket) >= limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many attempts. Please wait a few minutes and try again.",
            )
        bucket.append(now)


def _clear_rate_limit(key: str) -> None:
    with _RATE_LOCK:
        _ATTEMPTS.pop(key, None)


def _parse_trusted_proxy_networks() -> list:
    raw = (settings.TRUSTED_PROXY_IPS or "").strip()
    if not raw:
        return []
    nets = []
    for entry in raw.split(","):
        token = entry.strip()
        if not token:
            continue
        try:
            nets.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            continue
    return nets


def _is_trusted_proxy(addr_str: str, trusted_nets: list) -> bool:
    try:
        ip_obj = ipaddress.ip_address(addr_str)
    except ValueError:
        return False
    return any(ip_obj in net for net in trusted_nets)


def _client_ip(request: Request) -> str:
    """
    Only trust X-Forwarded-For when BOTH TRUST_PROXY_HEADERS=true AND the direct
    connecting peer matches an explicit IP/CIDR configured in TRUSTED_PROXY_IPS.
    No proxy CIDRs are guessed or hardcoded. When trusted, walks X-Forwarded-For
    from right to left and returns the first valid IP outside TRUSTED_PROXY_IPS.
    """
    peer_host = request.client.host if request.client else "unknown"
    if settings.TRUST_PROXY_HEADERS:
        trusted_nets = _parse_trusted_proxy_networks()
        if trusted_nets and _is_trusted_proxy(peer_host, trusted_nets):
            fwd = request.headers.get("x-forwarded-for", "")
            hops = [h.strip() for h in fwd.split(",") if h.strip()]
            for hop in reversed(hops):
                try:
                    hop_ip = ipaddress.ip_address(hop)
                except ValueError:
                    continue
                if not any(hop_ip in net for net in trusted_nets):
                    return str(hop_ip)
    return peer_host


@router.post("/login", response_model=Token)
def login(login_data: UserLogin, request: Request, db: Session = Depends(get_db)):
    email_norm = login_data.email.strip().lower()
    ip = _client_ip(request)
    ip_email_key = f"login:{ip}:{email_norm}"
    account_key = f"login_acct:{email_norm}"
    ip_key = f"login_ip:{ip}"
    # Enforce both per-(IP,account) and per-account limits so spoofed IP headers cannot bypass throttling
    _check_rate_limit(ip_email_key, limit=12, window_seconds=300)
    _check_rate_limit(account_key, limit=20, window_seconds=300)
    _check_rate_limit(ip_key, limit=60, window_seconds=300)

    user = db.query(User).filter(User.email == email_norm).first()

    # Generic error message to prevent enumeration attacks
    if not user or not verify_password(login_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    _clear_rate_limit(ip_email_key)
    _clear_rate_limit(account_key)

    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={"sub": str(user.id), "role": user.role, "email": user.email, "name": user.name},
        expires_delta=access_token_expires
    )

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": user
    }

@router.post("/register", response_model=Token)
def register(reg_data: UserRegister, request: Request, db: Session = Depends(get_db)):
    _check_rate_limit(f"reg:{_client_ip(request)}", limit=10, window_seconds=600)

    email_norm = reg_data.email.strip().lower()
    existing = db.query(User).filter(User.email == email_norm).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A user with this email address already exists"
        )

    # Security rule: Public registration can only create CUSTOMER accounts.
    new_user = User(
        name=reg_data.name.strip(),
        email=email_norm,
        phone=reg_data.phone.strip() if reg_data.phone else "",
        hashed_password=get_password_hash(reg_data.password),
        role="CUSTOMER"
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    # Create associated customer profile
    profile = CustomerProfile(user_id=new_user.id, address="", city="Kolhapur", state="Maharashtra", pincode="", total_orders=0)
    db.add(profile)
    db.commit()

    # Issue JWT token
    access_token = create_access_token(
        data={"sub": str(new_user.id), "role": new_user.role, "email": new_user.email, "name": new_user.name}
    )

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": new_user
    }

@router.get("/me")
def get_me(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    profile_data = {}
    if current_user.role == "CUSTOMER":
        profile = db.query(CustomerProfile).filter(CustomerProfile.user_id == current_user.id).first()
        if profile:
            profile_data = {
                "address": profile.address,
                "city": profile.city,
                "state": getattr(profile, "state", "Maharashtra") or "Maharashtra",
                "pincode": profile.pincode,
                "total_orders": profile.total_orders
            }

    return {
        "id": current_user.id,
        "name": current_user.name,
        "email": current_user.email,
        "phone": current_user.phone,
        "role": current_user.role,
        "profile": profile_data
    }

@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.current_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )
    if payload.new_password == payload.current_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from your current password",
        )
    current_user.hashed_password = get_password_hash(payload.new_password)
    db.commit()
    return {"message": "Password updated successfully"}

@router.get("/demo-accounts")
def get_demo_accounts():
    """Expose dev-only demo login shortcuts strictly in local dev when DEMO_MODE=true."""
    if not settings.is_local_dev or not settings.DEMO_MODE:
        raise HTTPException(status_code=404, detail="Not found")
    return {
        "accounts": {
            "OWNER": {"email": "bhanudas@artisanos.com", "pass": "bhanudas123", "label": "Role: OWNER"},
            "CUSTOMER": {"email": "asawari@gmail.com", "pass": "customer123", "label": "Role: CUSTOMER"},
            "DELIVERY_MAN": {"email": "ravi.delivery@artisanos.com", "pass": "delivery123", "label": "Role: DELIVERY"},
        }
    }

@router.post("/logout")
def logout(current_user: User = Depends(get_current_user)):
    return {"message": "Logged out successfully", "user_id": current_user.id}
