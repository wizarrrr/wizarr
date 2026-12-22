"""A fake Navidrome for the tests. No test uses the network.

The answers follow the source of Navidrome v0.65.0, checked against a real
server of that version:

- ``POST /auth/login``: 200 with ``id``, ``username``, ``isAdmin`` and
  ``token``, or 401 (server/auth.go).
- ``/api/user``: an administrator gets, creates, replaces and deletes users
  (server/nativeapi/native_api.go, persistence/user_repository.go). ``PUT``
  replaces the record: a field that the body does not have becomes empty.
- ``GET /api/library`` and ``PUT /api/user/{id}/library``: since v0.58.0
  (server/nativeapi/library.go). Before that, both give 404.
- The Subsonic ``createUser``, ``updateUser`` and ``deleteUser`` give 501
  (server/subsonic/api.go).
"""

import json
import re
from urllib.parse import unquote, urlsplit

import requests

URL = "http://navidrome.lan:4533"
PASSWORD = "nd-admin-password"  # test fixture, not a real credential
ZERO_TIME = "0001-01-01T00:00:00Z"
CREATED_AT = "2026-01-02T03:04:05Z"

_USER_PATH = re.compile(r"/api/user/([^/]+)")
_USER_LIBRARY_PATH = re.compile(r"/api/user/([^/]+)/library")
_REPLACED_FIELDS = {
    "userName": "",
    "name": "",
    "email": "",
    "isAdmin": False,
    "createdAt": ZERO_TIME,
    "lastLoginAt": None,
    "lastAccessAt": None,
    "scrobbleFilter": "",
}


def _response(url, status=200, body=None, headers=None):
    response = requests.Response()
    response.status_code = status
    response.url = url
    response.encoding = "utf-8"
    if isinstance(body, str):
        response._content = body.encode()
        response.headers["Content-Type"] = "text/plain"
    else:
        response._content = json.dumps(body).encode()
        response.headers["Content-Type"] = "application/json"
    response.headers.update(headers or {})
    return response


class FakeNavidrome:
    """Keeps users and libraries, and answers as Navidrome does.

    ``multi_library=False`` is a server before v0.58.0. ``fail`` maps
    ``(method, path)`` to a ``(status, body)`` that the fake gives instead
    of its own answer, or to an exception that it raises. For a
    ``(method, path)`` in ``lose_answer`` the fake does the work and then
    raises a read timeout.
    """

    def __init__(self, *, multi_library=True):
        self.multi_library = multi_library
        self.password = PASSWORD
        self.libraries = {1: "Music Library", 2: "Second"}
        self.default_libraries = {1}
        self.users: dict[str, dict] = {}
        self.passwords: dict[str, str] = {}
        self.user_libraries: dict[str, set[int]] = {}
        self.tokens: set[str] = set()
        self.fail: dict[tuple[str, str], object] = {}
        self.lose_answer: set[tuple[str, str]] = set()
        self.calls: list[tuple[str, str, dict]] = []
        self.logins = 0
        self.created = 0
        self.add_user("admin", password=self.password, is_admin=True)

    # ── state ────────────────────────────────────────────────────────────

    def add_user(self, username, *, password=None, email="", is_admin=False):
        # Navidrome never gives the id of a deleted user to a new one.
        self.created += 1
        user_id = f"nd-{self.created}"
        self.users[user_id] = {
            **_REPLACED_FIELDS,
            "id": user_id,
            "userName": username,
            "name": username,
            "email": email,
            "isAdmin": is_admin,
            "createdAt": CREATED_AT,
        }
        self.passwords[user_id] = password or "Password-0"
        self.user_libraries[user_id] = set(self.default_libraries)
        return user_id

    def user(self, username):
        return next((u for u in self.users.values() if u["userName"] == username), None)

    def libraries_of(self, username):
        return sorted(self.user_libraries[self.user(username)["id"]])

    def expire_tokens(self):
        self.tokens.clear()

    def requests_to(self, method, path=None):
        return [
            (m, p, kwargs)
            for m, p, kwargs in self.calls
            if m == method and (path is None or p == path)
        ]

    @property
    def paths(self):
        return [f"{method} {path}" for method, path, _kwargs in self.calls]

    # ── HTTP ─────────────────────────────────────────────────────────────

    def request(self, method, url, **kwargs):
        method = method.upper()
        path = unquote(urlsplit(url).path)
        self.calls.append((method, path, kwargs))

        planned = self.fail.get((method, path))
        if isinstance(planned, Exception):
            raise planned
        status, body, *headers = planned or self._answer(method, path, kwargs)
        if (method, path) in self.lose_answer:
            # Navidrome did the work, and the answer did not arrive.
            raise requests.ReadTimeout("Read timed out.")
        # The shared session does not raise for a status. The client does.
        return _response(url, status, body, *headers)

    def _answer(self, method, path, kwargs):
        if path.startswith("/rest/"):
            return self._subsonic(path)
        if (method, path) == ("POST", "/auth/login"):
            return self._login(kwargs.get("json") or {})
        if path.startswith("/api/"):
            sent = (kwargs.get("headers") or {}).get("x-nd-authorization", "")
            if sent.removeprefix("Bearer ") not in self.tokens:
                return 401, {"error": "Not authenticated"}
            return self._native(method, path, kwargs.get("json"))
        return 404, "404 page not found"

    def _login(self, body):
        self.logins += 1
        admin = next(u for u in self.users.values() if u["userName"].lower() == "admin")
        if (
            str(body.get("username", "")).lower() != "admin"
            or body.get("password") != self.password
        ):
            return 401, {"error": "Invalid username or password"}
        token = f"eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhZG1pbiJ9.sig{self.logins}"
        self.tokens.add(token)
        return 200, {
            "id": admin["id"],
            "name": admin["name"],
            "username": admin["userName"],
            "isAdmin": admin["isAdmin"],
            "token": token,
        }

    def _record(self, user_id):
        record = dict(self.users[user_id])
        if self.multi_library:
            ids = (
                self.libraries
                if record.get("isAdmin")
                else self.user_libraries[user_id]
            )
            record["libraries"] = [
                {"id": i, "name": self.libraries[i]} for i in sorted(ids)
            ]
        return record

    def _native(self, method, path, body):
        if path == "/api/user":
            if method == "GET":
                users = [self._record(user_id) for user_id in self.users]
                return 200, users, {"X-Total-Count": str(len(users))}
            if method == "POST":
                return self._create(body or {})
        if path == "/api/library" and self.multi_library and method == "GET":
            return 200, [
                {"id": i, "name": name, "defaultNewUsers": i in self.default_libraries}
                for i, name in self.libraries.items()
            ]
        if (match := _USER_LIBRARY_PATH.fullmatch(path)) and self.multi_library:
            return self._set_libraries(method, match.group(1), body or {})
        if match := _USER_PATH.fullmatch(path):
            return self._one_user(method, match.group(1), body or {})
        return 404, "404 page not found"

    def _name_taken(self, username, user_id=None):
        return any(
            u["userName"].lower() == username.lower() and u["id"] != user_id
            for u in self.users.values()
        )

    def _create(self, body):
        if self._name_taken(body.get("userName", "")):
            return 400, {"errors": {"userName": "ra.validation.unique"}}
        user_id = self.add_user(
            body.get("userName", ""),
            password=body.get("password", ""),
            email=body.get("email", ""),
            is_admin=body.get("isAdmin", False),
        )
        self.users[user_id]["name"] = body.get("name", "")
        return 200, {"id": user_id}

    def _one_user(self, method, user_id, body):
        if user_id not in self.users:
            return 404, {"error": f"User(id:{user_id}) not found"}
        if method == "GET":
            return 200, self._record(user_id)
        if method == "DELETE":
            del self.users[user_id]
            return 200, {}
        if method == "PUT":
            if self._name_taken(body.get("userName", ""), user_id):
                return 400, {"errors": {"userName": "ra.validation.unique"}}
            # PUT replaces the record: a field not in the body becomes empty.
            self.users[user_id] = {
                "id": user_id,
                **{
                    key: body.get(key, empty) for key, empty in _REPLACED_FIELDS.items()
                },
            }
            if body.get("password"):
                self.passwords[user_id] = body["password"]
            return 200, self._record(user_id)
        return 405, "405 Method Not Allowed"

    def _set_libraries(self, method, user_id, body):
        if user_id not in self.users:
            return 404, "User not found\n"
        if method == "PUT":
            ids = body.get("libraryIds") or []
            if self.users[user_id]["isAdmin"]:
                return 400, "validation error: cannot manually assign libraries\n"
            if not ids:
                return 400, "validation error: at least one library must be assigned\n"
            if not set(ids) <= set(self.libraries):
                return 400, "validation error: one or more library IDs are invalid\n"
            self.user_libraries[user_id] = set(ids)
        return 200, self._record(user_id)["libraries"]

    def _subsonic(self, path):
        endpoint = path.removeprefix("/rest/")
        if endpoint in ("createUser", "updateUser", "deleteUser", "changePassword"):
            return 501, "This endpoint is not implemented"
        answer = {"status": "ok"}
        if endpoint == "getMusicFolders":
            answer["musicFolders"] = {
                "musicFolder": [
                    {"id": i, "name": name} for i, name in self.libraries.items()
                ]
            }
        return 200, {"subsonic-response": answer}


def library_puts(fake):
    """The requests that set the libraries of a user."""
    return [
        path for path in fake.paths if path.startswith("PUT") and "/library" in path
    ]
