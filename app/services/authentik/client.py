"""The part of the Authentik API that Wizarr uses: single-use invitations.

The token needs three permissions only: view flows, view invitations and add
invitations. Wizarr never reads, makes or changes a user of Authentik.
"""

import datetime
from typing import Any
from urllib.parse import quote, urlencode

import requests

TIMEOUT = 10


class AuthentikError(Exception):
    """Authentik did not answer, or refused the request. For logs and admins."""


class AuthentikClient:
    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self._token = token

    def _request(
        self, method: str, path: str, *, json: dict[str, Any] | None = None
    ) -> requests.Response:
        try:
            # No redirects: they could send the token to another address.
            return requests.request(
                method,
                f"{self.base_url}/api/v3/{path}",
                json=json,
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Accept": "application/json",
                },
                timeout=TIMEOUT,
                allow_redirects=False,
            )
        except requests.RequestException as e:
            raise AuthentikError(
                f"Authentik does not answer: {type(e).__name__}"
            ) from e

    def _json(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        response = self._request(method, path, **kwargs)
        if not response.ok or response.is_redirect:
            raise AuthentikError(f"Authentik answered {response.status_code} on {path}")
        try:
            data = response.json()
        except ValueError as e:
            raise AuthentikError(f"Authentik sent no JSON on {path}") from e
        if not isinstance(data, dict):
            raise AuthentikError(f"Authentik sent an unexpected answer on {path}")
        return data

    def enrollment_flow_id(self, slug: str) -> str:
        """The id of the enrollment flow *slug*."""
        flow = self._json("GET", f"flows/instances/{quote(slug, safe='')}/")
        if flow.get("designation") != "enrollment" or not flow.get("pk"):
            raise AuthentikError(f"The flow {slug} is not an enrollment flow")
        return str(flow["pk"])

    def check(self, slug: str) -> None:
        """Raise AuthentikError when the token cannot see the flow or invitations."""
        self.enrollment_flow_id(slug)
        self._json("GET", "stages/invitation/invitations/?page_size=1")

    def create_invitation(
        self, name: str, slug: str, expires: datetime.datetime
    ) -> str:
        """Make a single-use invitation for the flow *slug*, and return its id."""
        invitation = self._json(
            "POST",
            "stages/invitation/invitations/",
            json={
                "name": name,
                "flow": self.enrollment_flow_id(slug),
                "single_use": True,
                "expires": expires.isoformat(),
            },
        )
        if not invitation.get("pk"):
            raise AuthentikError("Authentik sent no id for the invitation")
        return str(invitation["pk"])

    def invitation_exists(self, invitation_id: str) -> bool:
        """False after its use: Authentik deletes a used single-use invitation."""
        path = f"stages/invitation/invitations/{quote(invitation_id, safe='')}/"
        response = self._request("GET", path)
        if response.status_code == 404:
            return False
        if response.status_code == 200:
            return True
        raise AuthentikError(f"Authentik answered {response.status_code} on {path}")

    def enrollment_url(self, slug: str, invitation_id: str) -> str:
        query = urlencode({"itoken": invitation_id})
        return f"{self.base_url}/if/flow/{quote(slug, safe='')}/?{query}"
