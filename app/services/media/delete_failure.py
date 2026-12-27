"""Why a media server did not delete an account, in plain words.

``delete_user`` of a client raises the error of its library: requests,
plexapi, or a class of ``client_base``. The admin gets a short sentence, and
the log has the full error.
"""

import requests
from flask_babel import gettext as _
from plexapi.exceptions import Unauthorized
from sqlalchemy.exc import SQLAlchemyError

from .client_base import NotConfirmedError, ProtectedAccountError

# A reverse proxy gives these when the server behind it does not answer.
_GATEWAY_ERRORS = frozenset({502, 503, 504})


def _request_error(exc: BaseException) -> BaseException:
    """Return the error behind a ``NotConfirmedError``, or *exc*."""
    if isinstance(exc, NotConfirmedError) and exc.__cause__ is not None:
        return exc.__cause__
    return exc


def _status(exc: BaseException) -> int | None:
    return getattr(getattr(exc, "response", None), "status_code", None)


def server_is_unreachable(exc: BaseException) -> bool:
    """True when the next request to the same server will fail in the same way."""
    error = _request_error(exc)
    return (
        isinstance(error, requests.ConnectionError | requests.Timeout)
        or _status(error) in _GATEWAY_ERRORS
    )


def failure_reason(exc: BaseException) -> str:
    """Return one or two short sentences for the admin."""
    if server_is_unreachable(exc):
        return _("Wizarr could not reach the server.")
    error = _request_error(exc)
    if isinstance(error, ProtectedAccountError):
        return _("This account is an administrator on the server. Remove it there.")
    if isinstance(error, SQLAlchemyError):
        return _("Wizarr could not save the change.")
    if isinstance(error, Unauthorized) or _status(error) in (401, 403):
        return _("The server refused the request. Check its API key in Wizarr.")
    return _("The server did not confirm that it removed the account.")
