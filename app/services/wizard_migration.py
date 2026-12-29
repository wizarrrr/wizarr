"""
Wizard Step Migration Service

This module handles automatic migration of wizard steps to use dynamic variables.
It runs during app startup to ensure wizard steps are always up-to-date.
"""

import hashlib
import logging

from flask_babel import lazy_gettext as _l

logger = logging.getLogger(__name__)

# Links of default steps that no longer work, with the page that replaces
# them. The database of each install has its own copy of the default steps.
DEAD_LINKS = {
    "https://komga.org/guides/apps.html": "https://komga.org/docs/category/readers",
}

# The default download steps of all releases before the "Get the app" block:
# server type -> SHA-256 of the text of the step -> its title. A step with
# another text or title was changed by an admin.
OLD_DOWNLOAD_STEPS = {
    "plex": {
        # 2025.5 to v2025.9.7
        "3db2482e3e7cd3c1a68ace6f0de607369bdd8cbca36c3e89b1455a975355b3e7": (
            "Join & download Plex"
        ),
        # v2025.10.0 to v2026.12.2
        "8c98050eba6470257c7b8a7ccdc29256592f653f10591884fe51fe4b3980438c": (
            "{{ _('Download Plex Clients') }}"
        ),
    },
    "jellyfin": {
        # 2025.5 to v2025.9.7
        "0f41a60d19e1d152235d6c62563f4231aa0fc109f8d690ac932747564f20b1e9": (
            "Join & download Jellyfin"
        ),
        # v2025.10.0 to v2026.12.2
        "694c3d0f3e155792da8049c791fde60883b18bf5ec7fb8d861a1cafe31e51657": (
            "{{ _('Download Jellyfin Clients') }}"
        ),
    },
    "emby": {
        # 2025.5 to v2025.9.7
        "3a639991dcc8c36ebda332cb9caf57ec0cc83a3a594792f2427ab8dac5698eca": (
            "Join & download Emby"
        ),
        # v2025.10.0 to v2026.12.2
        "9d3a5efb877e908633e3f91e556b5d8419028680bf6499d30876455e46e93d97": (
            "{{ _('Download Emby Clients') }}"
        ),
    },
}
# The card and the button of these steps. They are not in the default steps
# now, but an edited step keeps them: these calls keep the texts in the
# translations.
KEPT_TEXTS = (
    _l("Watch Anywhere"),
    _l("Plex works almost everywhere — install the app on your favourite devices:"),
    _l("Jellyfin works almost everywhere — install the app on your favourite devices:"),
    _l("Emby works almost everywhere — install the app on your favourite devices:"),
    _l("Mobile"),
    _l("iOS & Android phones/tablets"),
    _l("Desktop"),
    _l("Windows, macOS, Linux"),
    _l("Smart TVs & Streaming Devices"),
    _l("Apple TV, Fire TV, Roku, Chromecast"),
    _l("Apple TV, Fire TV, Roku, Chromecast, Android TV"),
    _l("Consoles"),
    _l("PlayStation & Xbox"),
    _l("Web App"),
    _l("Watch instantly in your browser"),
    _l("⬇️ Download Plex Clients"),
    _l("⬇️ Download Jellyfin Clients"),
    _l("⬇️ Download Emby Clients"),
)


def update_wizard_external_url_references() -> tuple[bool, str]:
    """
    Update wizard steps to use dynamic external_url variable instead of static settings.external_url.

    Returns:
        Tuple[bool, str]: (success, message)
    """
    try:
        from app.extensions import db
        from app.models import WizardStep

        # Check if WizardStep table exists (might not exist during initial setup)
        try:
            # Test if we can query the table
            WizardStep.query.count()
        except Exception as e:
            logger.debug(f"WizardStep table not available, skipping migration: {e}")
            return True, "WizardStep table not available, skipping migration"

        # Find all wizard steps that contain the old pattern
        steps_with_old_pattern = WizardStep.query.filter(
            WizardStep.markdown.like("%{{ settings.external_url%")
        ).all()

        if not steps_with_old_pattern:
            logger.debug(
                "No wizard steps found with legacy {{ settings.external_url }} pattern"
            )
            return True, "No wizard steps needed updating"

        updated_count = 0

        logger.info(f"Found {len(steps_with_old_pattern)} wizard steps to update")

        for step in steps_with_old_pattern:
            original_markdown = step.markdown

            # Replace various patterns of settings.external_url with external_url
            replacements = [
                ('{{ settings.external_url or "" }}', '{{ external_url or "" }}'),
                ('{{ settings.external_url or"" }}', '{{ external_url or "" }}'),
                ("{{ settings.external_url or '' }}", '{{ external_url or "" }}'),
                ('{{settings.external_url or ""}}', '{{ external_url or "" }}'),
                ('{{settings.external_url or""}}', '{{ external_url or "" }}'),
                ("{{settings.external_url or ''}}", '{{ external_url or "" }}'),
                ("{{ settings.external_url}}", "{{ external_url }}"),
                ("{{settings.external_url}}", "{{ external_url }}"),
            ]

            for old_pattern, new_pattern in replacements:
                step.markdown = step.markdown.replace(old_pattern, new_pattern)

            # Track if this step was actually changed
            if step.markdown != original_markdown:
                updated_count += 1
                logger.debug(
                    f"Updated wizard step {step.id} ({step.server_type}): {step.title or 'Untitled'}"
                )

        # Save changes if any were made
        if updated_count > 0:
            try:
                db.session.commit()
                message = f"Successfully updated {updated_count} wizard steps to use dynamic external_url"
                logger.info(message)
                return True, message
            except Exception as e:
                db.session.rollback()
                error_msg = f"Failed to save wizard step updates: {e}"
                logger.error(error_msg)
                return False, error_msg
        else:
            logger.debug(
                "All wizard steps already use the correct external_url pattern"
            )
            return True, "All wizard steps already up-to-date"

    except Exception as e:
        error_msg = f"Unexpected error during wizard step migration: {e}"
        logger.error(error_msg, exc_info=True)
        return False, error_msg


def replace_dead_links() -> tuple[bool, str]:
    """
    Replace the DEAD_LINKS in the stored wizard steps. The other text stays.

    Returns:
        Tuple[bool, str]: (success, message)
    """
    from app.extensions import db
    from app.models import WizardStep

    try:
        # The table does not exist before the first database migration.
        WizardStep.query.count()
    except Exception as e:
        logger.debug(f"WizardStep table not available, skipping migration: {e}")
        return True, "WizardStep table not available, skipping migration"

    try:
        updated_count = 0
        for old_link, new_link in DEAD_LINKS.items():
            for step in WizardStep.query.filter(
                WizardStep.markdown.contains(old_link, autoescape=True)
            ):
                step.markdown = step.markdown.replace(old_link, new_link)
                updated_count += 1
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        error_msg = f"Failed to replace dead links in wizard steps: {e}"
        logger.error(error_msg)
        return False, error_msg

    message = f"Replaced dead links in {updated_count} wizard steps"
    if updated_count:
        logger.info(message)
    return True, message


def update_default_download_steps() -> tuple[bool, str]:
    """
    Replace the default download steps of older releases with the default step
    of a new install. A step that an admin edited stays as it is.

    Returns:
        Tuple[bool, str]: (success, message)
    """
    from app.extensions import db
    from app.models import WizardStep
    from app.services.wizard_seed import BASE_DIR, _parse_markdown

    try:
        # The table does not exist before the first database migration.
        WizardStep.query.count()
    except Exception as e:
        logger.debug(f"WizardStep table not available, skipping migration: {e}")
        return True, "WizardStep table not available, skipping migration"

    try:
        updated_count = 0
        for step in WizardStep.query.filter(
            WizardStep.server_type.in_(OLD_DOWNLOAD_STEPS)
        ):
            digest = hashlib.sha256((step.markdown or "").encode()).hexdigest()
            old_title = OLD_DOWNLOAD_STEPS[step.server_type].get(digest)
            if old_title and step.title == old_title:
                default = _parse_markdown(
                    BASE_DIR / step.server_type / "02_download.md"
                )
                step.title, step.markdown = default["title"], default["markdown"]
                updated_count += 1
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        error_msg = f"Failed to update the default download steps: {e}"
        logger.error(error_msg)
        return False, error_msg

    message = f"Updated {updated_count} default download steps"
    if updated_count:
        logger.info(message)
    return True, message


def run_wizard_migrations() -> bool:
    """
    Run all wizard-related migrations during app startup.

    Returns:
        bool: True if all migrations succeeded, False otherwise
    """
    try:
        # Skip migrations during testing to avoid side effects
        import os

        if os.environ.get("TESTING") == "True":
            logger.debug("Skipping wizard migrations during testing")
            return True

        logger.debug("Running wizard step migrations...")

        # Update external_url references
        success, message = update_wizard_external_url_references()
        if not success:
            logger.error(f"Wizard migration failed: {message}")
            return False

        success, message = replace_dead_links()
        if not success:
            logger.error(f"Wizard migration failed: {message}")
            return False

        success, message = update_default_download_steps()
        if not success:
            logger.error(f"Wizard migration failed: {message}")
            return False

        logger.debug("Wizard step migrations completed successfully")
        return True

    except Exception as e:
        logger.error(f"Critical error during wizard migrations: {e}", exc_info=True)
        return False
