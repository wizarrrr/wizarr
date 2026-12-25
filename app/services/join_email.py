"""The fields of the join form.

The servers' clients declare which fields they need. The email field is
required, optional or hidden.
"""

from collections.abc import Iterable
from typing import Any, cast

from app.forms.join import JoinForm, JoinFormOptionalEmail, JoinFormWithoutEmail
from app.models import Invitation, MediaServer, Settings
from app.services.media.client_base import (
    CLIENTS,
    JOIN_FIELD_ORDER,
    capabilities_for,
    join_fields_for,
)

_FORMS: dict[str | None, type[JoinForm]] = {
    "required": JoinForm,
    "optional": JoinFormOptionalEmail,
    "hidden": JoinFormWithoutEmail,
}


def join_form(
    invitation: Invitation | None, servers: Iterable[MediaServer] = (), **kwargs: Any
) -> JoinForm:
    """Return the join form for the servers and the ``join_email`` setting.

    The form has the fields that the servers' clients declare
    (``ClientCapabilities.join_fields``).

    When a server of the invitation refuses an account without an email
    (``MediaClient.needs_email``), the setting has no effect and the email is
    required. All servers of the invitation count, also a server that is
    already used, so that the page and the submit use the same form.
    """
    all_servers = list(servers)
    if invitation is not None:
        all_servers += [*cast(Any, invitation.servers), cast(Any, invitation.server)]
    all_servers = [server for server in all_servers if server]
    if any(_needs_email(server) for server in all_servers):
        form = JoinForm(**kwargs)
    else:
        setting = Settings.query.filter_by(key="join_email").first()
        form = _FORMS.get(setting.value if setting else None, JoinForm)(**kwargs)

    wanted = join_fields_for(server.server_type for server in all_servers)
    for name in JOIN_FIELD_ORDER:
        if name not in wanted and name in form:
            del form[name]
    if "password" not in wanted:
        del form.confirm_password
    return form


def _needs_email(server: MediaServer) -> bool:
    """True when an account on this server cannot be made without an email."""
    client_class = CLIENTS.get(server.server_type)
    if client_class is not None and client_class.needs_email:
        return True
    # Without a username, the email is what names the account.
    return "username" not in capabilities_for(server.server_type).join_fields
