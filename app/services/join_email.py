"""The email field of the join form: required, optional or hidden."""

from collections.abc import Iterable
from typing import Any, cast

from app.forms.join import JoinForm, JoinFormOptionalEmail, JoinFormWithoutEmail
from app.models import Invitation, MediaServer, Settings
from app.services.media.client_base import CLIENTS

_FORMS: dict[str | None, type[JoinForm]] = {
    "required": JoinForm,
    "optional": JoinFormOptionalEmail,
    "hidden": JoinFormWithoutEmail,
}


def join_form(
    invitation: Invitation | None, servers: Iterable[MediaServer] = (), **kwargs: Any
) -> JoinForm:
    """Return the join form for the ``join_email`` setting of the admin.

    When a server of the invitation refuses an account without an email
    (``MediaClient.needs_email``), the setting has no effect and the email is
    required. All servers of the invitation count, also a server that is
    already used, so that the page and the submit use the same form.
    """
    all_servers = list(servers)
    if invitation is not None:
        all_servers += [*cast(Any, invitation.servers), cast(Any, invitation.server)]
    if any(_needs_email(server) for server in all_servers if server):
        return JoinForm(**kwargs)
    setting = Settings.query.filter_by(key="join_email").first()
    return _FORMS.get(setting.value if setting else None, JoinForm)(**kwargs)


def _needs_email(server: MediaServer) -> bool:
    client_class = CLIENTS.get(server.server_type)
    return client_class is not None and client_class.needs_email
