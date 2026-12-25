"""A fake Calibre-Web NextGen for the tests. No test uses the network.

The answers follow the CWNG v4.1.87+ service-token contract
(docs/service-tokens.md and cps/api/admin.py):

- ``Authorization: Bearer cwng_st_...``; a wrong or revoked token is 401.
- ``GET /api/v1/admin/users`` returns ``{"items": [...]}`` of reader
  accounts only. Guest and trusted accounts are omitted.
- ``POST /api/v1/admin/users`` returns 201. A taken name or email is 400,
  also in other letters. No email is fine: CWNG stores NULL. Blocked roles
  are 403.
- A password must follow the rules of CWNG (valid_password in cps/helper.py).
  This fake has the default rules: 8 characters, a small and a capital letter,
  a digit and a special character. ``min_length`` makes them stricter.
- ``POST /api/v1/admin/users/<id>`` updates a reader.
- ``POST /api/v1/admin/users/<id>/delete`` returns 204. Hidden accounts
  and missing ids are 404.
- ``POST /api/v1/admin/users/<id>/reset-password`` emails a random
  password and needs mail. Wizarr sets the chosen password through the
  update endpoint instead.
"""

from __future__ import annotations

import json
import re
import unicodedata
from urllib.parse import unquote, urlsplit

import requests

URL = "http://cwng.lan:8083"
TOKEN = "cwng_st_test_token_not_a_real_secret"
BLOCKED_ROLES = ("admin", "upload", "edit", "delete_books")

PASSWORD_REFUSED = "Password doesn't comply with password validation rules"

_USER_PATH = re.compile(r"^/api/v1/admin/users/(\d+)$")
_DELETE_PATH = re.compile(r"^/api/v1/admin/users/(\d+)/delete$")
_RESET_PATH = re.compile(r"^/api/v1/admin/users/(\d+)/reset-password$")


def _response(url, status=200, body=None, headers=None):
    response = requests.Response()
    response.status_code = status
    response.url = url
    response.encoding = "utf-8"
    if body is None or body == "":
        response._content = b""
        response.headers["Content-Type"] = "application/json"
    elif isinstance(body, str):
        response._content = body.encode()
        response.headers["Content-Type"] = "text/plain"
    else:
        response._content = json.dumps(body).encode()
        response.headers["Content-Type"] = "application/json"
    response.headers.update(headers or {})
    return response


def _error(code, message, status):
    return status, {"error": {"code": code, "message": message}}


def password_ok(password, min_length=8):
    """The default rules. Special is ``[^\\p{Letter}\\s0-9]`` in CWNG."""
    kinds = [unicodedata.category(character) for character in password]
    return (
        len(password) >= min_length
        and {"Lu", "Ll", "Nd"} <= set(kinds)
        and any(
            not kind.startswith("L") and not re.match(r"[\s0-9]", character)
            for kind, character in zip(kinds, password, strict=True)
        )
    )


class FakeCwng:
    """Keeps users, and answers as CWNG does for a service token."""

    def __init__(self, *, token=TOKEN, mail_configured=False):
        self.token = token
        self.mail_configured = mail_configured
        self.min_length = 8
        self.users: dict[int, dict] = {}
        self.passwords: dict[int, str] = {}
        self.next_id = 1
        self.calls: list[tuple[str, str, dict]] = []
        # The answer to each request while CWNG is down: an error to raise, or
        # (status, body) of the proxy before it.
        self.down: Exception | tuple[int, object] | None = None
        self.add_user(
            "admin",
            password="Admin-Password-1",
            email="admin@example.com",
            roles={"admin": True, "viewer": True, "download": True},
        )
        self.add_user(
            "Guest",
            password="",
            email="",
            roles={},
            is_guest=True,
        )

    def add_user(
        self,
        name,
        *,
        password,
        email="",
        roles=None,
        is_guest=False,
    ):
        user_id = self.next_id
        self.next_id += 1
        role_map = {
            "admin": False,
            "download": False,
            "upload": False,
            "edit": False,
            "passwd": False,
            "edit_shelfs": False,
            "delete_books": False,
            "viewer": False,
            **(roles or {}),
        }
        self.users[user_id] = {
            "id": user_id,
            "name": name,
            "email": email or "",
            "kindle_mail": "",
            "locale": "en",
            "default_language": "all",
            "is_guest": is_guest or name == "Guest",
            "roles": role_map,
        }
        self.passwords[user_id] = password
        return user_id

    def user(self, name):
        return next((u for u in self.users.values() if u["name"] == name), None)

    def _hidden(self, user):
        if user.get("is_guest") or user["name"] == "Guest":
            return True
        roles = user.get("roles") or {}
        return any(roles.get(role) for role in BLOCKED_ROLES)

    def _serialize(self, user):
        return {
            "id": user["id"],
            "name": user["name"],
            "email": user["email"],
            "kindle_mail": user.get("kindle_mail", ""),
            "locale": user.get("locale", "en"),
            "default_language": user.get("default_language", "all"),
            "is_guest": bool(user.get("is_guest")),
            "roles": dict(user.get("roles") or {}),
        }

    def request(self, method, url, **kwargs):
        method = method.upper()
        path = unquote(urlsplit(url).path)
        self.calls.append((method, path, kwargs))
        if isinstance(self.down, Exception):
            raise self.down
        status, body = self.down or self._answer(method, path, kwargs)
        return _response(url, status, body)

    def handle_http(self, method, path, headers, body_bytes):
        """Answer a real HTTP request. Used by the local contract server."""
        kwargs = {"headers": headers, "json": None}
        if body_bytes:
            try:
                kwargs["json"] = json.loads(body_bytes.decode())
            except ValueError:
                kwargs["json"] = None
        return self._answer(method.upper(), path, kwargs)

    def _token_ok(self, headers):
        sent = ""
        for key, value in (headers or {}).items():
            if str(key).lower() == "authorization":
                sent = value
                break
        return sent == f"Bearer {self.token}"

    def _answer(self, method, path, kwargs):
        headers = kwargs.get("headers") or {}
        if not self._token_ok(headers):
            return _error("unauthorized", "Invalid token", 401)

        if (method, path) == ("GET", "/api/v1/admin/users"):
            items = [
                self._serialize(user)
                for user in self.users.values()
                if not self._hidden(user)
            ]
            return 200, {"items": items}

        if (method, path) == ("POST", "/api/v1/admin/users"):
            return self._create(kwargs.get("json") or {})

        match = _USER_PATH.match(path)
        if match and method == "POST":
            return self._update(int(match.group(1)), kwargs.get("json") or {})

        match = _DELETE_PATH.match(path)
        if match and method == "POST":
            return self._delete(int(match.group(1)))

        match = _RESET_PATH.match(path)
        if match and method == "POST":
            return self._reset(int(match.group(1)))

        return 404, {"error": {"code": "not_found", "message": "Not found"}}

    def _create(self, data):
        name = (data.get("name") or "").strip()
        password = data.get("password") or ""
        if not name or not password:
            return _error("invalid_request", "Username and password are required", 400)
        roles = data.get("roles")
        if isinstance(roles, dict):
            asked = [key for key in BLOCKED_ROLES if roles.get(key)]
            if asked:
                return _error(
                    "forbidden",
                    "A service token can't grant these roles: " + ", ".join(asked),
                    403,
                )
        if self._is_taken("name", name):
            return _error("invalid_request", "This username is already taken", 400)
        if not password_ok(password, self.min_length):
            return _error("invalid_request", PASSWORD_REFUSED, 400)
        if self._is_taken("email", data.get("email")):
            return _error(
                "invalid_request",
                "Found an existing account for this Email address",
                400,
            )
        user_id = self.add_user(
            name,
            password=password,
            email=data.get("email") or "",
            roles=roles if isinstance(roles, dict) else {"viewer": True},
        )
        return 201, self._serialize(self.users[user_id])

    def _is_taken(self, field, value):
        value = (value or "").strip().lower()
        return bool(value) and any(
            user[field].lower() == value for user in self.users.values()
        )

    def _visible(self, user_id):
        user = self.users.get(user_id)
        if user is None or self._hidden(user):
            return None
        return user

    def _update(self, user_id, data):
        user = self._visible(user_id)
        if user is None:
            return _error("not_found", "User not found", 404)
        roles = data.get("roles")
        if isinstance(roles, dict):
            asked = [key for key in BLOCKED_ROLES if roles.get(key)]
            if asked:
                return _error(
                    "forbidden",
                    "A service token can't grant these roles: " + ", ".join(asked),
                    403,
                )
            user["roles"].update({k: bool(v) for k, v in roles.items()})
        if "email" in data:
            user["email"] = data.get("email") or ""
        if "password" in data:
            password = data.get("password")
            if not isinstance(password, str) or not password:
                return _error(
                    "invalid_request", "password must be a non-empty string", 400
                )
            if not password_ok(password, self.min_length):
                return _error("invalid_request", PASSWORD_REFUSED, 400)
            self.passwords[user_id] = password
        return 200, self._serialize(user)

    def _delete(self, user_id):
        user = self._visible(user_id)
        if user is None:
            return _error("not_found", "User not found", 404)
        del self.users[user_id]
        self.passwords.pop(user_id, None)
        return 204, ""

    def _reset(self, user_id):
        user = self._visible(user_id)
        if user is None:
            return _error("not_found", "User not found", 404)
        if not self.mail_configured:
            return _error(
                "mail_not_configured",
                "Configure mail before resetting passwords",
                409,
            )
        return 202, {"ok": True, "message": "A password reset email has been queued."}
