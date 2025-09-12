import os
from dotenv import load_dotenv

load_dotenv()

def get_env(name: str, default: str | None = None) -> str | None:
    return os.getenv(name, default)

SMTP_USERNAME = get_env("SMTP_USERNAME") or ""
SMTP_PASSWORD = get_env("SMTP_PASSWORD") or ""
SENDER_EMAIL = get_env("SENDER_EMAIL") or (SMTP_USERNAME if "@" in SMTP_USERNAME else "")
SENDER_NAME = get_env("SENDER_NAME") or (SENDER_EMAIL.split("@")[0] if SENDER_EMAIL else "")
TRACKING_BASE_URL = get_env("TRACKING_BASE_URL") or "http://localhost:8000"
RATE_LIMIT_PER_MINUTE = int(get_env("RATE_LIMIT_PER_MINUTE") or "20")
BATCH_SIZE = int(get_env("BATCH_SIZE") or "10")
DB_URL = get_env("DB_URL") or "sqlite:///./emailwatch.db"
SMTP_HOST = get_env("SMTP_HOST") or "smtp-mail.outlook.com"
SMTP_PORT = int(get_env("SMTP_PORT") or "587")
SMTP_USE_SSL = (get_env("SMTP_USE_SSL") or "false").strip().lower() in {"1","true","yes","y"}

def ensure_smtp_credentials():
    missing = []
    if not SMTP_USERNAME:
        missing.append("SMTP_USERNAME")
    if not SMTP_PASSWORD:
        missing.append("SMTP_PASSWORD")
    if not SENDER_EMAIL:
        missing.append("SENDER_EMAIL")
    if missing:
        raise RuntimeError("Missing required SMTP env vars: " + ", ".join(missing))

