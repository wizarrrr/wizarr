"""The Navidrome connection check signs its request the way Navidrome accepts.

Navidrome checks the Subsonic token as md5(password + salt) and nothing else
(server/subsonic/middlewares.go, validateCredentials). A token made with any
other hash is refused with error 40, "Wrong username or password", whatever
the password is.
"""

import hashlib
from unittest.mock import Mock, patch

from app.services.servers import check_navidrome

URL = "http://navidrome.local:4533"


def _ping_with(password):
    """Run the check against a fake server and return the query it sent."""
    ok = Mock(status_code=200, url=f"{URL}/rest/ping")
    ok.json.return_value = {"subsonic-response": {"status": "ok"}}
    with patch("app.services.outbound.get", return_value=ok) as get:
        result, message = check_navidrome(URL, password)
    assert result is True, message
    return get.call_args.kwargs["params"]


def test_token_is_the_md5_of_the_password_and_the_salt():
    """The `t` parameter is md5(password + salt), the only form Navidrome accepts."""
    params = _ping_with("s3cret")

    expected = hashlib.md5(  # noqa: S324 - the Subsonic API specifies md5
        f"s3cret{params['s']}".encode()
    ).hexdigest()
    assert params["t"] == expected


def test_password_is_not_sent_in_the_query():
    """Only the salted token goes over the wire, never the password itself."""
    params = _ping_with("s3cret")

    assert "p" not in params
    assert "s3cret" not in params.values()
