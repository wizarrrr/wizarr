"""The preview that chat apps show for an invite link.

base.html writes it (og:title and og:description) for each page that sets
preview_name: the invite page and the steps before the join.
"""

from flask_babel import gettext as _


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
