import os

# Ensure a safe secret is present for tests when .env is absent/incomplete.
os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-production")
os.environ.setdefault("ACCESS_TOKEN_EXPIRE_MINUTES", "30")
os.environ.setdefault("PAYMENT_WEBHOOK_SECRET", "test-webhook-secret-not-for-production")
os.environ.setdefault("PAYMENT_WEBHOOK_TOLERANCE_SECONDS", "300")

from app.core.config import get_settings

get_settings.cache_clear()
