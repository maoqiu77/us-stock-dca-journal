from __future__ import annotations

import os
from pathlib import Path
from typing import Literal


PROJECT_ROOT = Path(__file__).resolve().parents[4]


def resolve_project_path(value: str) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path


DATA_HOME = resolve_project_path(os.getenv("STOCK_APP_DATA_HOME", "storage/local"))
TEMPLATE_HOME = resolve_project_path(
    os.getenv("STOCK_APP_TEMPLATE_HOME", "storage/templates")
)
DB_PATH = resolve_project_path(os.getenv("STOCK_APP_DB_PATH", "storage/local/app.db"))
MARKET_PROVIDER = os.getenv("STOCK_APP_MARKET_PROVIDER", "yfinance")
LOCAL_DEFAULT_USER_ID = "local-default"
LOCAL_DEFAULT_USER_EMAIL = "local@localhost"


def get_app_mode() -> Literal["local", "cloud"]:
    mode = os.getenv("APP_MODE", "local").strip().lower()
    if mode in ("local", "cloud"):
        return mode
    raise ValueError("APP_MODE must be local or cloud")


def is_cloud_mode() -> bool:
    return get_app_mode() == "cloud"


def get_database_url() -> str:
    if not is_cloud_mode():
        return f"sqlite:///{DB_PATH}"
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("APP_MODE=cloud requires DATABASE_URL")
    return url


def should_auto_create_cloud_schema() -> bool:
    """Disposable SQLite databases can bootstrap; production uses Alembic."""
    value = os.getenv("CLOUD_AUTO_CREATE_SCHEMA", "").strip().lower()
    if value in {"1", "true", "yes"}:
        return True
    if value in {"0", "false", "no"}:
        return False
    if value:
        raise ValueError("CLOUD_AUTO_CREATE_SCHEMA must be a boolean")
    return get_database_url().startswith("sqlite:")


def get_cors_origins() -> list[str]:
    origins = [] if is_cloud_mode() else [
        f"http://{host}:{port}" for host in ("localhost", "127.0.0.1") for port in (3000, 3001)
    ]
    origins.extend(origin.strip() for origin in os.getenv("CORS_ALLOW_ORIGINS", "").split(",") if origin.strip())
    domain = os.getenv("APP_DOMAIN", "").strip()
    if domain:
        origins.append(f"https://{domain}")
    return list(dict.fromkeys(origins))


def get_firebase_project_id() -> str:
    return os.getenv("FIREBASE_PROJECT_ID", "").strip()


def get_firebase_credentials_json() -> str:
    return os.getenv("FIREBASE_CREDENTIALS_JSON", "").strip()


def get_firebase_credentials_path() -> str:
    return os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()


def get_encryption_master_key() -> str:
    return os.getenv("ENCRYPTION_MASTER_KEY", "").strip()


def get_encryption_previous_keys() -> list[str]:
    return [key.strip() for key in os.getenv("ENCRYPTION_PREVIOUS_MASTER_KEYS", "").split(",") if key.strip()]


def get_encryption_key_version() -> int:
    version = int(os.getenv("ENCRYPTION_KEY_VERSION", "1"))
    if not 1 <= version <= 2_147_483_647:
        raise ValueError("ENCRYPTION_KEY_VERSION must be a positive database integer")
    return version


def get_redis_url() -> str:
    return os.getenv("REDIS_URL", "").strip()


def get_fallback_market_data_api_key() -> str:
    return os.getenv("FALLBACK_MARKET_DATA_API_KEY", "").strip()


def get_fallback_market_data_provider() -> str:
    return os.getenv("FALLBACK_MARKET_DATA_PROVIDER", "finnhub").strip().lower()


def get_default_fred_api_key() -> str:
    return os.getenv("DEFAULT_FRED_API_KEY", "").strip()


def get_quant_max_active_runs_per_user() -> int:
    return max(1, min(5, int(os.getenv("QUANT_MAX_ACTIVE_RUNS_PER_USER", "2"))))


def get_worker_max_jobs() -> int:
    return max(1, min(16, int(os.getenv("ARQ_WORKER_MAX_JOBS", "4"))))
