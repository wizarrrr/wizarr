"""The password prompt /j/<code>/password gives a new Emby user a safe policy.

The policy turns off admin rights and the features that the server and the
invitation do not allow.
"""

from unittest.mock import patch

from app.blueprints.public.routes import PLEX_JOIN_SESSION_KEY
from app.models import Invitation, MediaServer, User


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class PolicyCapturingClient:
    def __init__(self):
        self.user_id = "emby-user-1"
        self.policy_updates = []

    def create_user(self, username, password):
        return self.user_id

    def get(self, endpoint):
        assert endpoint == f"/Users/{self.user_id}"
        return _Response(
            {
                "Policy": {
                    "IsAdministrator": True,
                    "EnableContentDeletion": True,
                    "EnableContentDownloading": True,
                    "EnableLiveTvAccess": True,
                    "EnableLiveTvManagement": True,
                    "AllowCameraUpload": True,
                    "EnablePublicSharing": True,
                    "AllowSharingPersonalItems": True,
                    "EnableSubtitleManagement": True,
                    "EnableRemoteControlOfOtherUsers": True,
                }
            }
        )

    def set_policy(self, user_id, policy):
        assert user_id == self.user_id
        self.policy_updates.append(policy)


def test_password_prompt_applies_safe_emby_policy(client, session):
    plex = MediaServer(
        name="Plex", server_type="plex", url="http://plex.local", api_key="plex-key"
    )
    server = MediaServer(
        name="Emby",
        server_type="emby",
        url="http://emby.local",
        api_key="emby-key",
        allow_downloads=False,
        allow_live_tv=False,
        allow_mobile_uploads=False,
    )
    invitation = Invitation(
        code="EMBYPOLICY",
        used=False,
        unlimited=True,
        allow_downloads=False,
        allow_live_tv=False,
        allow_mobile_uploads=False,
    )
    invitation.servers = [plex, server]
    session.add_all([plex, server, invitation])
    session.commit()

    # The Plex step of the invite created this user in this browser session.
    plex_user = User(
        token="plex-user-token",
        username="viewer",
        email="viewer@example.com",
        code="EMBYPOLICY",
        server_id=plex.id,
    )
    session.add(plex_user)
    session.commit()
    with client.session_transaction() as sess:
        sess[PLEX_JOIN_SESSION_KEY] = {
            "code": "EMBYPOLICY",
            "user_id": plex_user.id,
            "username": "viewer",
            "email": "viewer@example.com",
        }

    media_client = PolicyCapturingClient()

    with patch(
        "app.services.media.service.get_client_for_media_server",
        return_value=media_client,
    ):
        response = client.post(
            "/j/EMBYPOLICY/password",
            data={
                "password": "TestPassword123",
                "confirm": "TestPassword123",
            },
        )

    assert response.status_code == 302
    assert len(media_client.policy_updates) == 1
    policy = media_client.policy_updates[0]
    assert policy["IsAdministrator"] is False
    assert policy["EnableContentDeletion"] is False
    assert policy["EnableContentDownloading"] is False
    assert policy["EnableLiveTvAccess"] is False
    assert policy["EnableLiveTvManagement"] is False
    assert policy["AllowCameraUpload"] is False
    assert policy["EnablePublicSharing"] is False
    assert policy["AllowSharingPersonalItems"] is False
    assert policy["EnableSubtitleManagement"] is False
    assert policy["EnableRemoteControlOfOtherUsers"] is False
