import logging
import re
import ssl
from collections.abc import Callable

from flask_babel import _
from plexapi.exceptions import PlexApiException
from plexapi.server import PlexServer
from requests import exceptions as req_exc

from app.services import outbound
from app.services.media.auth_headers import media_browser_auth_headers

# The status codes of a server that refuses the key or the password.
REFUSED = (401, 403)


def _key_refused(status_code: int) -> str:
    return _(
        "The server did not accept the API key (status code %(status_code)s). "
        "Check the key, or create a new key on the server and enter it in Wizarr.",
        status_code=status_code,
    )


def _plex_token_refused(status_code: int) -> str:
    return _(
        "The server did not accept the Plex token (status code %(status_code)s). "
        "Enter a new Plex token.",
        status_code=status_code,
    )


def _romm_login_refused(status_code: int) -> str:
    return _(
        "The server did not accept the username and password "
        "(status code %(status_code)s). Check them and enter them again.",
        status_code=status_code,
    )


def _navidrome_login_refused(status_code: int) -> str:
    return _(
        "The server did not accept the sign-in as the Navidrome account 'admin' "
        "(status code %(status_code)s). Enter the password of this account again. "
        "If you use a reverse proxy, let it pass /rest.",
        status_code=status_code,
    )


# Raised when a server returns a non-200 status code.
class ServerResponseError(Exception):
    """*refused* gives the text for a server that refuses the sign-in.

    Leave it out for a request without the key: then the key is not the cause.
    """

    def __init__(
        self,
        status_code: int,
        url: str,
        refused: Callable[[int], str] | None = None,
    ):
        self.status_code = status_code
        self.url = url
        if refused and status_code in REFUSED:
            message = refused(status_code)
        else:
            message = _(
                "Server returned status code %(status_code)s", status_code=status_code
            )
        super().__init__(message)


def _certificate_refused(e: BaseException) -> bool:
    """Tell if *e* comes from a failed check of the server certificate.

    requests and urllib3 wrap the error of the ssl module, so look at the
    errors behind *e* too.
    """
    pending: list[BaseException | None] = [e]
    seen: set[int] = set()
    while pending:
        error = pending.pop()
        if error is None or id(error) in seen:
            continue
        if isinstance(error, ssl.SSLCertVerificationError):
            return True
        seen.add(id(error))
        pending += [error.__cause__, error.__context__]
    return False


# Handle connection errors for both Plex and Jellyfin servers.
def handle_connection_error(e: Exception, server_type: str) -> tuple[bool, str]:
    # Remove the user info, query and fragment of each URL from the error
    # text before the log lines and the message.
    outbound.redact_exception(e)
    if isinstance(e, ServerResponseError):
        error_msg = str(e)
        logging.error(
            "%s check failed: %s → %s",
            server_type,
            outbound.redact_urls(str(e.url)),
            e.status_code,
        )
    elif isinstance(e, PlexApiException):
        # plexapi puts the body of the reply in the message. Show only the
        # status code, so that the admin never sees the body of a reply.
        status = re.match(r"\((\d{3})\)", str(e))
        if status and int(status.group(1)) in REFUSED:
            error_msg = _plex_token_refused(int(status.group(1)))
        else:
            error_msg = _(
                "%(server_type)s server returned an error: %(error)s",
                server_type=server_type,
                error=f"HTTP {status.group(1)}" if status else type(e).__name__,
            )
        logging.error("%s API error: %s", server_type, str(e))
    elif isinstance(e, outbound.BlockedURLError):
        error_msg = str(e)
        logging.error("%s check refused: %s", server_type, str(e))
    elif isinstance(e, req_exc.InvalidHeader | UnicodeEncodeError):
        # Wizarr sends the key in a header.
        error_msg = _(
            "The API key has a character that cannot be sent, for example a line "
            "break. Copy the key again."
        )
        logging.error("%s check failed: %s", server_type, type(e).__name__)
    elif isinstance(e, req_exc.SSLError):
        if _certificate_refused(e):
            # Also for an expired or a self-signed certificate.
            error_msg = _(
                "Wizarr does not trust the certificate of the %(server_type)s server at this address. On your own network, use http:// instead of https://. Otherwise use the name that is in the certificate. The certificate must not be expired or self-signed.",
                server_type=server_type,
            )
        else:
            error_msg = _(
                "The %(server_type)s server did not accept a secure connection at this address. If the server uses plain HTTP, use http:// instead of https://.",
                server_type=server_type,
            )
        logging.error("%s connection error: %s", server_type, str(e))
    elif isinstance(e, req_exc.ConnectionError):
        error_msg = _(
            "Could not connect to the %(server_type)s server. Please check if the server is running and the URL is correct.",
            server_type=server_type,
        )
        logging.error("%s connection error: %s", server_type, str(e))
    elif isinstance(e, req_exc.Timeout):
        error_msg = _(
            "Connection to %(server_type)s server timed out. Please check if the server is running and accessible.",
            server_type=server_type,
        )
        logging.error("%s connection timeout", server_type)
    elif isinstance(e, req_exc.RequestException):
        error_msg = _(
            "An error occurred while connecting to the %(server_type)s server: %(error)s",
            server_type=server_type,
            error=str(e),
        )
        logging.error("%s request error: %s", server_type, str(e))
    else:
        error_msg = _(
            "An unexpected error occurred while connecting to the %(server_type)s server: %(error)s",
            server_type=server_type,
            error=str(e),
        )
        logging.error("%s check failed: %s", server_type, str(e), exc_info=True)
    return False, error_msg


# (connect, read) timeout in seconds for Plex connection checks. Without a
# connect timeout, an offline host holds the request for a long time.
PLEX_CHECK_TIMEOUT: tuple[float, float] = (5, 30)


def check_plex(url: str, token: str) -> tuple[bool, str]:
    try:
        PlexServer(
            url,
            token=token,
            session=outbound.guarded_session(),
            timeout=PLEX_CHECK_TIMEOUT,
        )
        return True, ""
    except Exception as e:
        return handle_connection_error(e, _("Plex"))


def check_jellyfin_or_emby_internal(url: str, token: str) -> tuple[bool, str]:
    # /System/Info needs a valid token, so it checks the token. It returns a
    # small object. /Users also checks the token, but it returns all users
    # with their policies, which is several MB on a large server.
    resp = outbound.get(
        f"{url.rstrip('/')}/System/Info",
        headers=media_browser_auth_headers(token),
        timeout=10,
    )
    if resp.status_code != 200:
        raise ServerResponseError(resp.status_code, resp.url, _key_refused)
    return True, ""


def check_jellyfin(url: str, token: str) -> tuple[bool, str]:
    try:
        return check_jellyfin_or_emby_internal(url, token)
    except Exception as e:
        return handle_connection_error(e, _("Jellyfin"))


def check_emby(url: str, token: str) -> tuple[bool, str]:
    try:
        return check_jellyfin_or_emby_internal(url, token)
    except Exception as e:
        return handle_connection_error(e, _("Emby"))


def check_audiobookshelf(url: str, token: str) -> tuple[bool, str]:
    """Validate Audiobookshelf credentials.

    The most lightweight endpoint to probe is ``/ping`` which returns
    ``{"success": true}`` without requiring authentication.  When a
    token is provided we additionally fetch ``/api/libraries`` to verify
    the token works and that we can access the libraries list.
    """
    try:
        # 1) base connectivity – even works on brand-new instances
        resp = outbound.get(f"{url.rstrip('/')}/ping", timeout=10)
        if resp.status_code != 200:
            raise ServerResponseError(resp.status_code, resp.url)

        if token:
            headers = {"Authorization": f"Bearer {token}"}
            lib_resp = outbound.get(
                f"{url.rstrip('/')}/api/libraries", headers=headers, timeout=10
            )
            if lib_resp.status_code != 200:
                raise ServerResponseError(
                    lib_resp.status_code, lib_resp.url, _key_refused
                )
        return True, ""
    except Exception as e:
        return handle_connection_error(e, _("Audiobookshelf"))


# ---------------------------------------------------------------------------
# RomM – new media-server backend
# ---------------------------------------------------------------------------


def check_romm(url: str, token: str) -> tuple[bool, str]:
    """Quick connectivity check for a RomM instance.

    We perform a lightweight GET request to ``/api/platforms`` which is
    available to any authenticated user and returns a list of platforms in
    JSON.  When *token* is set we send it as a *Basic* header.
    """
    try:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Basic {token}"

        resp = outbound.get(
            f"{url.rstrip('/')}/api/platforms", headers=headers, timeout=10
        )
        if resp.status_code != 200:
            raise ServerResponseError(resp.status_code, resp.url, _romm_login_refused)
        # Basic sanity check – ensure response is JSON list
        if not isinstance(resp.json(), list):
            raise ValueError("Unexpected RomM response format")
        return True, ""
    except Exception as e:
        return handle_connection_error(e, _("RomM"))


def check_komga(url: str, token: str) -> tuple[bool, str]:
    """Quick connectivity check for a Komga instance.

    We perform a lightweight GET request to ``/api/v1/libraries`` which is
    available to authenticated users and returns a list of libraries in
    JSON. When *token* is set we send it as an *X-API-Key* header.
    """
    try:
        headers = {"Accept": "application/json"}
        if token:
            headers["X-API-Key"] = token

        resp = outbound.get(
            f"{url.rstrip('/')}/api/v1/libraries", headers=headers, timeout=10
        )
        if resp.status_code != 200:
            raise ServerResponseError(resp.status_code, resp.url, _key_refused)
        # Basic sanity check – ensure response is JSON list
        if not isinstance(resp.json(), list):
            raise ValueError("Unexpected Komga response format")
        return True, ""
    except Exception as e:
        return handle_connection_error(e, _("Komga"))


def check_kavita(url: str, token: str) -> tuple[bool, str]:
    """Quick connectivity check for a Kavita instance.

    We perform a lightweight GET request to ``/api/Health`` which is
    available to check server health. If an API key is provided, we authenticate
    to get a JWT token and test access to libraries.
    """
    try:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}

        # First check health endpoint (no auth required)
        resp = outbound.get(
            f"{url.rstrip('/')}/api/Health", headers=headers, timeout=10
        )
        if resp.status_code != 200:
            raise ServerResponseError(resp.status_code, resp.url)

        # If API key provided, authenticate and test access
        if token:
            # Step 1: Use API key to get JWT token
            auth_url = f"{url.rstrip('/')}/api/Plugin/authenticate"
            auth_params = {"apiKey": token, "pluginName": "Wizarr"}
            auth_resp = outbound.post(
                auth_url, params=auth_params, headers=headers, timeout=10
            )
            if auth_resp.status_code != 200:
                raise ServerResponseError(
                    auth_resp.status_code, auth_resp.url, _key_refused
                )

            auth_data = auth_resp.json()
            jwt_token = auth_data.get("token", "")
            if not jwt_token:
                raise ValueError("No JWT token returned from Kavita authentication")

            # Step 2: Use JWT token to test library access
            jwt_headers = {**headers, "Authorization": f"Bearer {jwt_token}"}
            lib_resp = outbound.get(
                f"{url.rstrip('/')}/api/Library/libraries",
                headers=jwt_headers,
                timeout=10,
            )
            if lib_resp.status_code != 200:
                raise ServerResponseError(
                    lib_resp.status_code, lib_resp.url, _key_refused
                )

            # Basic sanity check – ensure response is JSON list
            if not isinstance(lib_resp.json(), list):
                raise ValueError("Unexpected Kavita response format")

        return True, ""
    except Exception as e:
        return handle_connection_error(e, _("Kavita"))


def check_navidrome(url: str, token: str) -> tuple[bool, str]:
    """Quick connectivity check for a Navidrome instance.

    We perform a lightweight request to the ``/rest/ping`` endpoint which is
    available to check server connectivity using the Subsonic API.
    When *token* (password) is provided, we authenticate using the salted hash method.
    """
    try:
        import hashlib
        import secrets
        import string

        # Build Subsonic API authentication parameters
        params = {
            "u": "admin",  # Default username for API access
            "v": "1.16.1",  # Supported API version
            "c": "wizarr",  # Client identifier
            "f": "json",  # Response format
        }

        if token:
            # A new salt for each request, from a CSPRNG so that it does not repeat
            salt = "".join(
                secrets.choice(string.ascii_letters + string.digits) for _ in range(16)
            )

            # The Subsonic token is md5(password + salt). Navidrome accepts no
            # other hash and answers error 40 for any password if it gets one.
            token_hash = hashlib.md5((token + salt).encode()).hexdigest()  # noqa: S324  # Required by Subsonic API specification

            params.update(
                {
                    "t": token_hash,
                    "s": salt,
                }
            )
        else:
            # If no token provided, try without authentication (some endpoints allow this)
            params["p"] = ""

        resp = outbound.get(f"{url.rstrip('/')}/rest/ping", params=params, timeout=10)
        if resp.status_code != 200:
            raise ServerResponseError(
                resp.status_code, resp.url, _navidrome_login_refused
            )

        # Check for Subsonic API errors in response
        data = resp.json()
        subsonic_response = data.get("subsonic-response", {})
        if subsonic_response.get("status") != "ok":
            # Show only the numeric code, not the message text of the reply.
            code = subsonic_response.get("error", {}).get("code")
            if code == 40:
                # Subsonic: "Wrong username or password".
                return False, _navidrome_password_refused()
            raise ValueError(
                f"Navidrome API error (code {code if isinstance(code, int) else '?'})"
            )
    except Exception as e:
        return handle_connection_error(e, _("Navidrome"))

    if not token:
        return True, ""
    return _check_navidrome_native_api(url, token)


def _check_navidrome_native_api(url: str, token: str) -> tuple[bool, str]:
    """Check that Wizarr can sign in to the native API of Navidrome.

    Wizarr lists, creates, changes and deletes the Navidrome users through
    the native API (``/auth/login`` and ``/api``). The Subsonic API under
    ``/rest`` cannot do that. A reverse proxy that passes only ``/rest``
    gives a server that answers the ping and cannot take an invitation.

    The check uses the token that the Navidrome clients of this process
    share, and logs in only when there is none. Navidrome allows 5 logins
    in 20 seconds from one address, and the Servers page runs this check
    each time it opens: a login for each check used up the limit, and then
    an invitation failed.
    """
    from app.services.media.navidrome import NavidromeClient, NavidromeLoginError

    client = NavidromeClient.for_credentials(url, token)
    client.timeout = 10
    not_admin = False
    try:
        client.check_native_api()
    except NavidromeLoginError as e:
        if e.reason == "limit":
            # The limit is on the login route, so the route is there, and
            # the ping accepted the password.
            return True, ""
        if e.reason == "not_admin":
            not_admin = True
        if e.reason == "password":
            return False, _navidrome_password_refused()
        logging.error("Navidrome check failed: %s", e)
    except req_exc.HTTPError as e:
        status = getattr(e.response, "status_code", None)
        if status == 403:
            # Navidrome gives the user list only to an administrator.
            not_admin = True
        logging.error("Navidrome check failed: GET /api/user → %s", status)
    except req_exc.RequestException as e:
        return handle_connection_error(e, _("Navidrome"))
    except ValueError as e:
        logging.error("Navidrome check failed: %s", e)
    else:
        return True, ""
    if not_admin:
        return False, _("The Navidrome account 'admin' is not an administrator.")
    return False, _(
        "Navidrome answers on /rest, but Wizarr could not sign in on /auth/login. "
        "Wizarr needs /auth/login and /api of Navidrome to manage users. "
        "If you use a reverse proxy, let it pass these paths."
    )


def _navidrome_password_refused() -> str:
    return _(
        "Navidrome refused the password. Wizarr signs in as the "
        "Navidrome account 'admin': enter the password of this account."
    )


def check_drop(url: str, token: str) -> tuple[bool, str]:
    """Quick connectivity check for a Drop instance.

    We request ``/api/v1/admin/users``, which needs a System token with the
    ``user:read`` ACL. ``/api/v1/user`` is not useful here: it answers 200 for
    any token, also a wrong one.
    """
    try:
        # Build request to Drop API
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}

        response = outbound.get(
            f"{url.rstrip('/')}/api/v1/admin/users", headers=headers, timeout=10
        )

        # Check for successful response
        if response.status_code == 200:
            return True, ""
        if response.status_code in (401, 403):
            return False, _(
                "Invalid API token, or the token does not have the 'user:read' ACL."
            )
        response.raise_for_status()
        return True, ""

    except req_exc.ConnectionError:
        return False, _("Could not connect to Drop server.")
    except req_exc.Timeout:
        return False, _("Connection to Drop server timed out.")
    except req_exc.HTTPError as e:
        if e.response.status_code == 404:
            return False, _("Drop API not found. Check the server URL.")
        return False, f"Drop API error: {e.response.status_code}"
    except Exception as e:
        return handle_connection_error(e, _("Drop"))


def check_cwng(url: str, token: str) -> tuple[bool, str]:
    """Check a Calibre-Web NextGen server with a service token.

    ``GET /api/v1/admin/users`` needs a CWNG v4.1.87+ service token
    (``cwng_st_...``). A wrong or revoked token answers 401. Upstream
    Calibre-Web and Calibre-Web-Automated have no such endpoint.
    """
    try:
        if not (token.startswith("cwng_st_") and token.isprintable()):
            return False, _(
                "Enter a Calibre-Web NextGen service token "
                "(starts with cwng_st_). Create one in CWNG under "
                "Admin → Service tokens. This needs CWNG v4.1.87 or later."
            )

        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        }
        response = outbound.get(
            f"{url.rstrip('/')}/api/v1/admin/users", headers=headers, timeout=10
        )
        if response.status_code in (401, 403):
            return False, _("Invalid or revoked Calibre-Web NextGen service token.")
        if response.status_code == 404:
            return False, _(
                "Calibre-Web NextGen user API not found. Use CWNG v4.1.87 "
                "or later; upstream Calibre-Web is not supported."
            )
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError:  # for example a sign-in page
            payload = None
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            return False, _(
                "The server did not answer as Calibre-Web NextGen. "
                "Check the URL, and use CWNG v4.1.87 or later."
            )
        return True, ""
    except req_exc.ConnectionError:
        return False, _("Could not connect to Calibre-Web NextGen.")
    except req_exc.Timeout:
        return False, _("Connection to Calibre-Web NextGen timed out.")
    except Exception as e:
        return handle_connection_error(e, _("Calibre-Web NextGen"))
