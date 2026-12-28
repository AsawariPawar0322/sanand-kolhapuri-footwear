import datetime
import os
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import settings
from .database import engine, Base, SessionLocal, ensure_sqlite_schema
from .seed_data import seed_database
from .routers import auth_routes, owner_routes, customer_routes, delivery_routes, ai_routes, order_routes, payment_routes

# Initialize Database Schema & Seed Data
Base.metadata.create_all(bind=engine)
ensure_sqlite_schema()
if settings.is_production and settings.uses_default_secret:
    print("SECURITY WARNING: Default or short (<32 chars) SECRET_KEY is active in production! Set a strong SECRET_KEY env var immediately.")

if not settings.is_production or settings.ALLOW_SEED_IN_PRODUCTION:
    try:
        seed_database()
    except Exception as e:
        print(f"Database initialization notice: {e}")

# Hide interactive API docs in production to reduce surface area
docs_url = None if settings.is_production else "/docs"
redoc_url = None if settings.is_production else "/redoc"
openapi_url = None if settings.is_production else "/openapi.json"

app = FastAPI(
    title=f"{settings.PROJECT_NAME} API",
    description="Digital commerce and workshop platform for Sanand Kolhapuri Footwear connecting Customers, Artisans, and Delivery Partners.",
    version="1.0.0",
    docs_url=docs_url,
    redoc_url=redoc_url,
    openapi_url=openapi_url,
)

# CORS Middleware (configured via CORS_ORIGINS env var in production)
cors_origins = settings.cors_origins_list
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=(cors_origins != ["*"]),
    allow_methods=["*"],
    allow_headers=["*"],
)

_BLOCKED_PUBLIC_PATHS = {"/test_orders.js"}

@app.middleware("http")
async def add_security_and_cache_headers(request: Request, call_next):
    path = request.url.path
    if path in _BLOCKED_PUBLIC_PATHS:
        return JSONResponse(status_code=404, content={"detail": "Not found"})

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if settings.is_production:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    if path.startswith("/assets/"):
        response.headers.setdefault("Cache-Control", "public, max-age=86400")
    elif path.endswith(".html") or path == "/":
        response.headers.setdefault("Cache-Control", "no-cache")
    return response

# Mount API Routers
app.include_router(auth_routes.router, prefix=settings.API_V1_STR)
app.include_router(owner_routes.router, prefix=settings.API_V1_STR)
app.include_router(customer_routes.router, prefix=settings.API_V1_STR)
app.include_router(order_routes.router, prefix=settings.API_V1_STR)
app.include_router(delivery_routes.router, prefix=settings.API_V1_STR)
app.include_router(payment_routes.router, prefix=settings.API_V1_STR)
app.include_router(ai_routes.router, prefix=settings.API_V1_STR)

@app.get("/api/config/public")
def public_config():
    """Public runtime configuration (safe to expose to browser; no secrets)."""
    return {
        "project_name": settings.PROJECT_NAME,
        "environment": settings.ENVIRONMENT,
        "demo_mode": settings.DEMO_MODE,
        "payment_mode": settings.payment_mode,  # razorpay | sandbox | disabled
        "razorpay_enabled": settings.razorpay_configured,
        "razorpay_key_id": settings.RAZORPAY_KEY_ID if settings.razorpay_configured else "",
        "cod_enabled": settings.COD_ENABLED,
        "contact_email": settings.CONTACT_EMAIL,
        "contact_phone": settings.CONTACT_PHONE,
        "workshop_address": settings.WORKSHOP_ADDRESS,
    }

@app.get("/api/config/check-delivery")
def check_public_delivery_serviceability(area: str = ""):
    """Public delivery coverage check (returns availability count only, no rider PII)."""
    from .models import DeliveryPartnerProfile
    from .delivery_service import check_service_area_match

    area_clean = (area or "").strip()
    if not area_clean:
        return {"serviceable": False, "area": "", "active_partners_count": 0}

    db = SessionLocal()
    try:
        active_profiles = db.query(DeliveryPartnerProfile).filter(
            DeliveryPartnerProfile.is_active == True,
            DeliveryPartnerProfile.availability_status != "Offline",
        ).all()
        matching = sum(1 for p in active_profiles if check_service_area_match(p.service_areas, area_clean))
        return {
            "serviceable": matching > 0,
            "area": area_clean,
            "active_partners_count": matching,
        }
    finally:
        db.close()

@app.get("/api/health")
def healthcheck():
    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    finally:
        db.close()

    payload = {
        "status": "healthy" if db_ok else "degraded",
        "service": settings.PROJECT_NAME,
        "environment": settings.ENVIRONMENT,
        "database": "ok" if db_ok else "error",
        "payment_mode": settings.payment_mode,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    return JSONResponse(status_code=200 if db_ok else 503, content=payload)

# Serve Frontend static assets and HTML pages seamlessly from the frontend directory
frontend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "frontend"))
if not os.path.exists(frontend_dir):
    frontend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404 and not request.url.path.startswith("/api/"):
        not_found_page = os.path.join(frontend_dir, "404.html")
        accept = request.headers.get("accept", "")
        if os.path.exists(not_found_page) and ("text/html" in accept or not os.path.splitext(request.url.path)[1]):
            return FileResponse(not_found_page, status_code=404)
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

if os.path.exists(frontend_dir) and not os.getenv("VERCEL"):
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app.main:app", host="127.0.0.1", port=8000, reload=True)
