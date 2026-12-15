# config.py
import json
import logging
import os
import secrets
from pathlib import Path
from typing import ClassVar

from dotenv import load_dotenv

from app.utils.session_cache import RobustFileSystemCache

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(key: str, default: bool = False) -> bool:
    value = os.getenv(key)
    if value is None:
        return default

    return value.lower() in {"1", "true", "yes", "on"}


def env_int(key: str, default: int) -> int:
    value = os.getenv(key)
    if value is None:
        return default

    try:
        return int(value)
    except ValueError:
        return default


def env_cookie_secure(key: str) -> tuple[bool, bool]:
    """Read a *_COOKIE_SECURE variable: "auto" (default), true or false.

    Returns (secure, auto). With "auto", app/security/cookies.py adds the
    Secure attribute on each HTTPS request (request.is_secure), so plain-HTTP
    installs keep working.
    """
    value = os.getenv(key, "auto").strip().lower()
    if value == "auto":
        return False, True
    return value in {"1", "true", "yes", "on"}, False


def session_file_threshold() -> int:
    """Read SESSION_FILE_THRESHOLD: 0 is no limit, a value below 100 is 100."""
    value = env_int("SESSION_FILE_THRESHOLD", 10000)
    if value == 0:
        return 0
    if value < 100:
        logging.getLogger(__name__).warning(
            "SESSION_FILE_THRESHOLD=%s is below 100; Wizarr uses 100.", value
        )
        return 100
    return value


# Initialize session cache at module level so Flask-Session can access it

# Ensure database directory exists
# Use /data/database for container deployments, fall back to local for development


if Path("/data").exists():
    DATABASE_DIR = Path("/data/database")
else:
    DATABASE_DIR = BASE_DIR / "database"
DATABASE_DIR.mkdir(exist_ok=True)

# Seconds without activity before a session ends. Flask-Session gives each
# session file this timeout (app.permanent_session_lifetime); default_timeout
# below applies only to a value stored without a timeout.
SESSION_LIFETIME = env_int("PERMANENT_SESSION_LIFETIME", 7 * 86400)

SESSION_CACHELIB = RobustFileSystemCache(
    str(DATABASE_DIR / "sessions"),
    # Above this number of files, the expired sessions go first, then the
    # sessions of visitors who are not signed in. 0: no limit.
    threshold=session_file_threshold(),
    default_timeout=SESSION_LIFETIME,
    mode=0o600,  # Restrict file permissions
)

# Define secrets file location next to database
SECRETS_FILE = DATABASE_DIR / "secrets.json"


def generate_secret_key():
    """Generate a secure random secret key."""
    return secrets.token_hex(32)


def load_secrets():
    """Load secrets from the secrets file."""
    if not SECRETS_FILE.exists():
        return {}

    try:
        with SECRETS_FILE.open() as f:
            return json.load(f)
    except (json.JSONDecodeError, FileNotFoundError):
        return {}


def save_secrets(secrets_dict):
    """Save secrets to the secrets file."""
    # Ensure database directory exists
    DATABASE_DIR.mkdir(exist_ok=True)

    with SECRETS_FILE.open("w") as f:
        json.dump(secrets_dict, f, indent=2)


def get_or_create_secret(key, generator_func):
    """Get a secret from the secrets file or create it if it doesn't exist."""
    secrets_dict = load_secrets()

    if key not in secrets_dict:
        secrets_dict[key] = generator_func()
        save_secrets(secrets_dict)

    return secrets_dict[key]


class BaseConfig:
    SIGNUP_PUBLIC_URL = os.getenv("SIGNUP_PUBLIC_URL", "")
    SIGNUP_ADMIN_EMAIL = os.getenv("SIGNUP_ADMIN_EMAIL", "")
    SIGNUP_SMTP_HOST = os.getenv("SIGNUP_SMTP_HOST", "")
    SIGNUP_SMTP_PORT = env_int("SIGNUP_SMTP_PORT", 587)
    SIGNUP_SMTP_SSL = env_bool("SIGNUP_SMTP_SSL", False)
    SIGNUP_SMTP_FROM = os.getenv("SIGNUP_SMTP_FROM", "")
    SIGNUP_SMTP_USERNAME = os.getenv("SIGNUP_SMTP_USERNAME", "")
    SIGNUP_SMTP_PASSWORD = os.getenv("SIGNUP_SMTP_PASSWORD", "")
    # Flask
    SECRET_KEY = get_or_create_secret("SECRET_KEY", generate_secret_key)
    # Sessions
    SESSION_TYPE = "cachelib"  # Changed from 'filesystem' to 'cachelib'
    SESSION_CACHELIB = SESSION_CACHELIB  # Reference the module-level cache

    # Reverse proxy support
    TRUST_PROXY_HEADERS = env_bool("TRUST_PROXY_HEADERS", False)
    PROXY_FIX_X_FOR = env_int("PROXY_FIX_X_FOR", 1)
    PROXY_FIX_X_PROTO = env_int("PROXY_FIX_X_PROTO", 1)
    PROXY_FIX_X_HOST = env_int("PROXY_FIX_X_HOST", 1)
    PROXY_FIX_X_PORT = env_int("PROXY_FIX_X_PORT", 1)
    PROXY_FIX_X_PREFIX = env_int("PROXY_FIX_X_PREFIX", 1)

    # Cookies. SameSite=Lax: the browser does not send the cookies with a
    # POST from another site. Top-level GET returns (Plex sign-in, Cloudflare
    # Access, forward auth) still send them. Durations are in seconds.
    SESSION_COOKIE_SAMESITE = os.getenv("SESSION_COOKIE_SAMESITE", "Lax") or None
    SESSION_COOKIE_HTTPONLY = env_bool("SESSION_COOKIE_HTTPONLY", True)
    SESSION_COOKIE_SECURE, SESSION_COOKIE_SECURE_AUTO = env_cookie_secure(
        "SESSION_COOKIE_SECURE"
    )
    REMEMBER_COOKIE_SAMESITE = os.getenv("REMEMBER_COOKIE_SAMESITE", "Lax") or None
    REMEMBER_COOKIE_HTTPONLY = env_bool("REMEMBER_COOKIE_HTTPONLY", True)
    REMEMBER_COOKIE_SECURE, REMEMBER_COOKIE_SECURE_AUTO = env_cookie_secure(
        "REMEMBER_COOKIE_SECURE"
    )
    REMEMBER_COOKIE_DURATION = env_int("REMEMBER_COOKIE_DURATION", 30 * 86400)
    PERMANENT_SESSION_LIFETIME = SESSION_LIFETIME

    # CSRF (Flask-WTF). app/security/csrf.py checks each POST, PUT, PATCH and
    # DELETE request. A token stays valid for the life of the session
    # (WTF_CSRF_TIME_LIMIT=0), so an open tab does not go stale after an hour.
    # The referrer check is off by default: many reverse proxies change the
    # Host header, and the token check alone stops cross-site requests.
    WTF_CSRF_ENABLED = env_bool("WTF_CSRF_ENABLED", True)
    WTF_CSRF_TIME_LIMIT = env_int("WTF_CSRF_TIME_LIMIT", 0) or None
    WTF_CSRF_SSL_STRICT = env_bool("WTF_CSRF_SSL_STRICT", False)

    # Rate limits (Flask-Limiter). The key is the client IP that Flask sees,
    # so set TRUST_PROXY_HEADERS behind a reverse proxy. The in-memory storage
    # counts per process (each of GUNICORN_WORKERS). Other storages, such as
    # redis://, need a client library that the image does not include.
    RATELIMIT_ENABLED = env_bool("RATELIMIT_ENABLED", True)
    RATELIMIT_STORAGE_URI = os.getenv("RATELIMIT_STORAGE_URI", "memory://")

    # Babel / i18n
    LANGUAGES: ClassVar[dict[str, str]] = {
        "en": "English",
        "ca": "Catalan",
        "cs": "Czech",
        "da": "Danish",
        "de": "German",
        "es": "Spanish",
        "et": "Estonian",
        "fa": "Persian",
        "fr": "French",
        "gsw": "Swiss German",
        "he": "Hebrew",
        "hr": "Croatian",
        "hu": "Hungarian",
        "is": "Icelandic",
        "it": "Italian",
        "lt": "Lithuanian",
        "nb_NO": "Norwegian Bokmål",
        "nl": "Dutch",
        "pl": "Polish",
        "pt": "Portuguese",
        "pt_BR": "Portuguese (Brazil)",
        "ro": "Romanian",
        "ru": "Russian",
        "sv": "Swedish",
        "zh_Hans": "Chinese (Simplified)",
        "zh_Hant": "Chinese (Traditional)",
    }
    BABEL_DEFAULT_LOCALE = "en"
    BABEL_TRANSLATION_DIRECTORIES = str(BASE_DIR / "app" / "translations")
    # Allow forcing a specific language via environment variable
    FORCE_LANGUAGE = os.getenv("FORCE_LANGUAGE")
    # Scheduler. The REST API stays off for security. The job store is in
    # memory: the jobs keep a reference to the app, so they cannot be saved.
    SCHEDULER_API_ENABLED = False
    SCHEDULER_JOB_DEFAULTS: ClassVar[dict] = {
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 300,
    }
    # Compression (Flask-Compress). app/static_assets.py applies it only to
    # static files. Do NOT compress text/html: HTML responses contain CSRF
    # tokens and reflected input, and compression makes them open to the
    # BREACH attack.
    COMPRESS_REGISTER = False
    COMPRESS_MIMETYPES: ClassVar[list[str]] = [
        "text/css",
        "text/javascript",
        "application/javascript",
        "image/svg+xml",
        "application/json",
        "application/manifest+json",
    ]
    # SQLAlchemy
    SQLALCHEMY_DATABASE_URI = f"sqlite:///{DATABASE_DIR / 'database.db'}"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # SQLite engine options for concurrent write support
    SQLALCHEMY_ENGINE_OPTIONS: ClassVar[dict] = {
        "connect_args": {
            "timeout": 30,  # 30 second timeout for lock waits
            "check_same_thread": False,  # Allow multi-threaded access
        },
        # No pool_pre_ping: a SQLite connection is a local file, so it does not
        # drop. A ping only adds one "SELECT 1" to each checkout.
        "pool_recycle": 3600,  # Recycle connections after 1 hour
    }


class DevelopmentConfig(BaseConfig):
    DEBUG = True
    # Check the template files for changes on each render (development only).
    TEMPLATES_AUTO_RELOAD = True


class ProductionConfig(BaseConfig):
    DEBUG = False
