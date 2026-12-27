"""A fake RomM, for ``tests.local_server``."""

import json
from urllib.parse import parse_qs, urlsplit

TOKEN = "Ym9zczpzZWNyZXQ="  # boss:secret
GUEST = {
    "id": 7,
    "username": "sam",
    "email": "sam@example.com",
    "role": "viewer",
    "enabled": True,
}
ADMIN = {**GUEST, "id": 1, "username": "boss", "email": None, "role": "admin"}


class FakeRomm:
    """The user and activity API of RomM. ``refuse`` is the status of each change.

    ``activity`` is the list of ``GET /api/activity`` (RomM 5.0 and later).
    """

    def __init__(self, version):
        self.version = version
        self.activity = []
        self.fields_in_query = version[0] == 3
        self.wants_csrf_token = version < (3, 7, 3)
        self.users = {"1": dict(ADMIN), "7": {**GUEST, "password": "hash"}}
        self.refuse = None
        self.requests = []

    def __call__(self, method, target, headers, body):
        status, answer = self._answer(method, target, headers, body)
        return status, {"Content-Type": "application/json"}, json.dumps(answer)

    def _answer(self, method, target, headers, body):
        url = urlsplit(target)
        self.requests.append((method, url.path))
        if headers["Authorization"] != f"Basic {TOKEN}":
            return 403, {"detail": "Forbidden"}
        if method not in ("GET", "HEAD") and self.wants_csrf_token:
            return 403, "CSRF token verification failed"
        if url.path == "/api/heartbeat":
            return 200, {"SYSTEM": {"VERSION": ".".join(map(str, self.version))}}
        if url.path == "/api/activity":
            if self.version < (5, 0, 0):
                return 404, {"detail": "Not Found"}  # FastAPI: no such route
            return 200, self.activity
        user = self.users.get(url.path.removeprefix("/api/users/"))
        if user is None:
            return 404, {"detail": "Not found"}
        if method == "PUT":
            if self.refuse:
                return self.refuse, {"detail": "refused"}
            is_form = headers["Content-Type"] == "application/x-www-form-urlencoded"
            self._update(user, url.query if self.fields_in_query else is_form and body)
        elif method != "GET":
            return 405, {"detail": "Method Not Allowed"}
        return 200, {k: v for k, v in user.items() if k != "password"}

    def _update(self, user, fields):
        form = {k: v[0] for k, v in parse_qs(fields or "").items()}
        for name in ("username", "password", "email"):
            if form.get(name):
                user[name] = form[name]
        # RomM leaves out these two for the account that sends the request.
        if user["id"] != ADMIN["id"]:
            user["role"] = form.get("role", user["role"])
            if "enabled" in form:
                user["enabled"] = {"true": True, "false": False}[form["enabled"]]
