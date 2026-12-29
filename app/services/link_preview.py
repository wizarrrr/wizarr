"""The preview that chat apps show for an invite link.

base.html writes it (og:title and og:description) for each page that sets
preview_name: the invite page and the steps before the join.
"""

from flask_babel import gettext as _

from app.models import MediaServer
from app.services.server_name_resolver import resolve_invitation_server_name


def preview_text(name: str) -> str:
    """The sentence of the preview, in the language of the visitor.

    A language that does not have this sentence yet keeps its translation of
    the old one. When no language needs the old one, remove it.
    """
    english = "You've been invited to join "
    text = _("You've been invited to join %(name)s!")
    old = _("You've been invited to join the %(name)s server!")
    if text.startswith(english) and not old.startswith(english):
        text = old
    return text % {"name": name}


def step_preview_name(servers: list[MediaServer], step_server_name: str) -> str:
    """The name for the preview of a step before the join, or "".

    It is the name of the invite page, but only when the step shows it too:
    the page title has the display name, and the step has the name of one
    server. The other servers of the invitation stay out of the preview.
    """
    names = [server.name for server in servers]
    name = resolve_invitation_server_name(servers)
    if name != ", ".join(names):
        return name
    return step_server_name if step_server_name in names else ""
