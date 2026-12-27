"""CWNG shows as Calibre-Web NextGen, not as the title-cased type name."""

from app.models import MediaServer
from app.services.media.service import server_type_label

HX = {"HX-Request": "true"}


def _cwng_server(session):
    server = MediaServer(
        name="Livros",
        server_type="cwng",
        url="http://cwng.lan:8083",
        api_key="cwng_st_test",
    )
    session.add(server)
    session.commit()
    return server


def test_server_type_label_uses_the_product_name():
    assert server_type_label("cwng") == "Calibre-Web NextGen"
    assert server_type_label("plex") == "Plex"
    assert server_type_label("jellyfin") == "Jellyfin"


def test_servers_page_shows_calibre_web_nextgen(admin_client, session):
    _cwng_server(session)

    body = admin_client.get("/settings/servers", headers=HX).get_data(as_text=True)

    assert "Calibre-Web NextGen" in body
    assert "Cwng" not in body


def test_invite_form_shows_calibre_web_nextgen(admin_client, session):
    _cwng_server(session)

    body = admin_client.get("/invite", headers=HX).get_data(as_text=True)

    assert "Calibre-Web NextGen" in body
    assert "Cwng" not in body


def test_people_filters_show_calibre_web_nextgen(admin_client, session):
    _cwng_server(session)

    members = admin_client.get("/users", headers=HX).get_data(as_text=True)
    invites = admin_client.get("/invites", headers=HX).get_data(as_text=True)

    assert "Livros (Calibre-Web NextGen)" in members
    assert "Livros (Calibre-Web NextGen)" in invites
    assert "Cwng" not in members
    assert "Cwng" not in invites
