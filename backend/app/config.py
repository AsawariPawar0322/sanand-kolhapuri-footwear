import os
from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_SECRET_KEY = "artisanos-bhanudas-kolhapuri-super-secret-key-2026"
_DEFAULT_DB = (
    "/tmp/artisanos.db"
    if os.getenv("VERCEL")
    else os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "artisanos.db")).replace("\\", "/")
)

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    PROJECT_NAME: str = "Sanand Kolhapuri Footwear"
    API_V1_STR: str = "/api"
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")
    DEMO_MODE: bool = os.getenv(
        "DEMO_MODE",
        "false" if os.getenv("ENVIRONMENT", "development").lower() in ("production", "staging") else "true",
    ).lower() in ("1", "true", "yes")
    ALLOW_SEED_IN_PRODUCTION: bool = os.getenv("ALLOW_SEED_IN_PRODUCTION", "false").lower() in ("1", "true", "yes")

    # Public storefront metadata (safe to expose via /api/config/public)
    SITE_URL: str = os.getenv("SITE_URL", "")
    CONTACT_EMAIL: str = os.getenv("CONTACT_EMAIL", "hello@sanandkolhapuri.in")
    CONTACT_PHONE: str = os.getenv("CONTACT_PHONE", "+91 98220 11223")
    WORKSHOP_ADDRESS: str = os.getenv("WORKSHOP_ADDRESS", "Kolhapur, Maharashtra, India")

    SECRET_KEY: str = os.getenv("SECRET_KEY", _DEFAULT_SECRET_KEY)
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 hours
    DATABASE_URL: str = os.getenv("DATABASE_URL", f"sqlite:///{_DEFAULT_DB}")
    CORS_ORIGINS: str = os.getenv("CORS_ORIGINS", "")

    # Payment Gateway (Razorpay) & COD settings
    RAZORPAY_KEY_ID: str = os.getenv("RAZORPAY_KEY_ID", "")
    RAZORPAY_KEY_SECRET: str = os.getenv("RAZORPAY_KEY_SECRET", "")
    RAZORPAY_WEBHOOK_SECRET: str = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
    COD_ENABLED: bool = os.getenv("COD_ENABLED", "true").lower() in ("1", "true", "yes")
    # Shipping fee settings (INR) — defaults to 0.0 matching free local workshop delivery
    STANDARD_SHIPPING_FEE: float = float(os.getenv("STANDARD_SHIPPING_FEE", "0") or 0)
    FREE_SHIPPING_THRESHOLD: float = float(os.getenv("FREE_SHIPPING_THRESHOLD", "0") or 0)

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.lower() == "production"

    @property
    def is_staging(self) -> bool:
        return self.ENVIRONMENT.lower() == "staging"

    @property
    def is_local_dev(self) -> bool:
        return self.ENVIRONMENT.lower() in ("development", "dev", "local", "test")

    @property
    def uses_default_secret(self) -> bool:
        return self.SECRET_KEY == _DEFAULT_SECRET_KEY or len(self.SECRET_KEY.strip()) < 32

    @property
    def cors_origins_list(self) -> List[str]:
        if self.CORS_ORIGINS.strip():
            return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]
        if self.is_production or self.is_staging:
            return []
        return ["*"]

    @property
    def razorpay_configured(self) -> bool:
        return bool(self.RAZORPAY_KEY_ID.strip() and self.RAZORPAY_KEY_SECRET.strip())

    @property
    def razorpay_is_live_key(self) -> bool:
        return self.RAZORPAY_KEY_ID.strip().startswith("rzp_live_")

    @property
    def razorpay_is_test_key(self) -> bool:
        return self.RAZORPAY_KEY_ID.strip().startswith("rzp_test_")

    @property
    def payment_mode(self) -> str:
        if self.is_staging and self.razorpay_is_live_key:
            return "disabled"
        if self.razorpay_configured:
            return "razorpay"
        if self.DEMO_MODE and self.is_local_dev:
            return "sandbox"
        return "disabled"

settings = Settings()
