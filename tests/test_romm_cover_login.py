"""The image proxy sends the RomM login only to the address of that RomM.

The servers are on this computer, so the real requests are sent. Another port
is another server.
"""

import re

import pytest

from app.models import MediaServer
from app.services.image_proxy import ImageProxyService
from app.services.media import service
from tests.fake_romm import TOKEN, FakeRomm
from tests.local_server import local_server

COVER = "/assets/romm/resources/roms/1/42/cover/small.png"
GAME = {
    "user_id": 7,
    "username": "sam",
    "rom_id": 42,
    "rom_name": "Tetris",
    "rom_cover_path": "roms/1/42/cover/small.png",
    "device_id": "handheld",
    "device_type": "muOS",
}


@pytest.fixture
def other():
    """Another server. It keeps the path and the login of each request."""
    requests = []

    def answer(_method, target, headers, _body):
        requests.append((target, headers["Authorization"]))
        return 200, {"Content-Type": "image/png"}, "other image"

    with local_server(answer) as url:
        yield url, requests


@pytest.fixture
def romm(session):
    """A RomM with one game. ``covers`` is the answer for the cover."""
    fake = FakeRomm((5, 5, 2))
    fake.activity = [GAME]
    fake.covers = (200, {"Content-Type": "image/png"}, "the cover")
    fake.logins = []

    def answer(method, target, headers, body):
        if target.startswith("/assets/"):
            fake.logins.append((target, headers["Authorization"]))
            return fake.covers
        return fake(method, target, headers, body)

    service.invalidate_server_caches()
    with local_server(answer) as url:
        fake.server = MediaServer(
            name="Games", server_type="romm", url=url, api_key=TOKEN
        )
        session.add(fake.server)
        session.commit()
        yield fake
    service.invalidate_server_caches()


def _cover_on_the_card(admin_client):
    card = admin_client.get("/now-playing-cards").get_data(as_text=True)
    [src] = re.findall(r'<img src="(/image-proxy\?token=[^"]+)"', card)
    assert TOKEN not in card
    return admin_client.get(src)


def test_the_card_shows_the_cover_with_the_login(admin_client, romm):
    answer = _cover_on_the_card(admin_client)

    assert answer.data == b"the cover"
    assert romm.logins == [(COVER, f"Basic {TOKEN}")]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_does_not_take_the_login_away(admin_client, romm, other, status):
    other_url, other_requests = other
    romm.covers = (status, {"Location": f"{other_url}/cover.png"}, "")

    answer = _cover_on_the_card(admin_client)

    assert answer.status_code == 502
    assert romm.logins == [(COVER, f"Basic {TOKEN}")]
    assert other_requests == []


def test_an_image_of_another_server_gets_no_login(app, client, romm, other):
    other_url, other_requests = other
    token = ImageProxyService.generate_token(f"{other_url}/a.png", romm.server.id)

    assert client.get(f"/image-proxy?token={token}").data == b"other image"

    assert other_requests == [("/a.png", None)]
