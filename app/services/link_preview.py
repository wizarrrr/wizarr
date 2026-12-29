"""The preview that chat apps show for an invite link.

public/_link_preview.html writes it (og:title and og:description) for each
page that sets preview_name: the invite page, the steps before the join and
the small page for chat apps (link-preview.html).
"""

import re

from flask_babel import gettext as _

# The User-Agents of the chat apps that fetch a page for its preview. WhatsApp,
# Facebook, Slack and Discord document theirs. Signal sends "WhatsApp/2" (its
# source code), and Apple Messages the names of Facebook and X. It is only a
# hint that anyone can send: never give access because of it.
_CHAT_APPS = re.compile(
    r"^WhatsApp/|facebookexternalhit/|Slackbot|Discordbot"
    r"|TelegramBot|Twitterbot|LinkedInBot"
)


def is_chat_app(user_agent: str) -> bool:
    """Is this the fetcher of a chat app? Many of them keep no cookies."""
    return bool(_CHAT_APPS.search(user_agent))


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
