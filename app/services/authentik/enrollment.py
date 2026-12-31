"""The Authentik account of a guest, before the accounts on the media servers.

The admin makes the Wizarr invitation. When the guest opens it and continues,
Wizarr asks Authentik for one single-use invitation and sends the guest there.
The guest makes the account in Authentik, which then sends the browser back.

One row of AuthentikEnrollment is one Authentik invitation. An invitation for
one person has one row, for all browsers: whoever opens the link again gets the
same Authentik invitation. An invitation for a number of people has one row for
each browser, and never more rows than people.
"""

import datetime
import logging
import secrets

from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import AuthentikConfiguration, AuthentikEnrollment, Invitation
from app.services import browser_id
from app.services.ldap.encryption import decrypt_credential

from .client import AuthentikClient, AuthentikError

logger = logging.getLogger(__name__)

# The Authentik invitation of a Wizarr invitation that never expires.
LONGEST = datetime.timedelta(days=30)
# A row without an Authentik invitation is a request in progress, or a request
# that stopped before its end. After this time it is the second one.
IN_PROGRESS = datetime.timedelta(seconds=60)


class NoPlaceLeft(Exception):
    """All people of the invitation have an Authentik invitation."""


class InProgress(Exception):
    """Another request makes the Authentik invitation at this moment."""


def _now() -> datetime.datetime:
    # The database keeps UTC without a time zone.
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


def configuration() -> AuthentikConfiguration | None:
    """The settings, when the admin turned Authentik on."""
    return AuthentikConfiguration.query.filter_by(enabled=True).first()


def client_for(config: AuthentikConfiguration) -> AuthentikClient:
    return AuthentikClient(
        config.base_url, decrypt_credential(config.api_token_encrypted or "")
    )


def is_required(invitation: Invitation) -> bool:
    return bool(invitation.create_authentik_user) and configuration() is not None


def _browser(invitation: Invitation) -> str:
    return (browser_id.current() or "") if invitation.max_people else ""


def _row(invitation: Invitation) -> AuthentikEnrollment | None:
    return AuthentikEnrollment.query.filter_by(
        invite_id=invitation.id, browser=_browser(invitation)
    ).first()


def is_done(invitation: Invitation) -> bool:
    """True when the guest used the Authentik invitation.

    Asks Authentik, and does not trust the page that sends the guest back.
    Raises AuthentikError when Authentik cannot tell.
    """
    row = _row(invitation)
    if row is None:
        return False
    if row.done:
        return True
    if row.authentik_id is None or row.expires is None or row.expires <= _now():
        # Authentik also deletes an expired invitation: that is not a use.
        return False
    config = configuration()
    if config is None or client_for(config).invitation_exists(row.authentik_id):
        return False
    row.done = True
    db.session.commit()
    return True


def _take_row(invitation: Invitation) -> AuthentikEnrollment:
    """The row of this guest, reserved before the request to Authentik."""
    row = _row(invitation)
    if row is not None:
        if row.authentik_id is None and row.started > _now() - IN_PROGRESS:
            raise InProgress
        row.started = _now()
        db.session.commit()
        return row

    row = AuthentikEnrollment(
        invite_id=invitation.id, browser=_browser(invitation), started=_now()
    )
    db.session.add(row)
    try:
        db.session.flush()
    except IntegrityError as e:
        db.session.rollback()
        raise InProgress from e
    # Count after the insert, so that two guests cannot both take the last place.
    people = AuthentikEnrollment.query.filter_by(invite_id=invitation.id).count()
    if people > (invitation.max_people or 1):
        db.session.rollback()
        raise NoPlaceLeft
    db.session.commit()
    return row


def start(invitation: Invitation) -> str:
    """The Authentik page where this guest makes the account.

    The same page again while its invitation is not used and not expired.
    """
    config = configuration()
    if config is None:
        raise AuthentikError("Authentik is not configured")
    client = client_for(config)

    row = _row(invitation)
    if row and row.authentik_id and row.expires and row.expires > _now():
        return client.enrollment_url(config.enrollment_flow, row.authentik_id)

    row = _take_row(invitation)
    expires = invitation.expires or _now() + LONGEST
    try:
        # Authentik shows this name to its admins. It does not hold the code.
        authentik_id = client.create_invitation(
            f"wizarr-{invitation.id}-{secrets.token_hex(4)}",
            config.enrollment_flow,
            expires.replace(tzinfo=datetime.UTC),
        )
    except AuthentikError:
        db.session.delete(row)  # the guest can try again at once
        db.session.commit()
        raise
    row.authentik_id, row.expires, row.done = authentik_id, expires, False
    db.session.commit()
    return client.enrollment_url(config.enrollment_flow, authentik_id)
