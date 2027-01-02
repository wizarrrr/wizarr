from flask_babel import get_locale

from app.extensions import db
from app.models import Settings
from app.services.invite_page import invite_tagline, plex_product
from app.services.update_check import get_app_version
from app.settings_cache import get_cached_setting


def _load_server_name() -> str | None:
    # Use no_autoflush to prevent triggering pending session changes
    with db.session.no_autoflush:
        setting = Settings.query.filter_by(key="server_name").first()
        return setting.value if setting else "Wizarr"


def inject_server_name():
    from sqlalchemy.exc import OperationalError, PendingRollbackError

    try:
        # Each render needs the name. A short cache saves one query per request.
        server_name = get_cached_setting("server_name", _load_server_name)
    except (OperationalError, PendingRollbackError) as e:
        if "database is locked" in str(e).lower():
            # Fallback to default if database is locked
            server_name = "Wizarr"
        else:
            raise

    return {"server_name": server_name}


def inject_invite_page():
    """The words of the invite page. As functions: only its templates read them."""
    return {"invite_tagline": invite_tagline, "plex_product": plex_product}


def inject_plus_features():
    """Inject Plus features availability into template context."""
    try:
        import plus

        is_plus_enabled = plus.is_plus_enabled()  # type: ignore
    except (ImportError, AttributeError):
        is_plus_enabled = False

    return {"is_plus_enabled": is_plus_enabled}


def inject_app_version():
    """Inject current app version into template context for cache busting."""
    return {"app_version": get_app_version()}


def inject_html_locale():
    """Give <html> the language and the text direction of the active locale.

    Babel knows the direction of each language, so Hebrew and Persian (and
    any right-to-left language that is added later) get dir="rtl".
    """
    locale = get_locale()
    if locale is None:
        return {"html_lang": "en", "html_dir": "ltr"}
    # BCP 47 uses "-": pt_BR becomes pt-BR, zh_Hans becomes zh-Hans.
    return {
        "html_lang": str(locale).replace("_", "-"),
        "html_dir": locale.text_direction,
    }
