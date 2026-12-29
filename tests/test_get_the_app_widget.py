"""The "Get the app" block of the guide: {{ widget:get_the_app }}."""

import re
from html import unescape

import pytest

from app.models import (
    Invitation,
    MediaServer,
    Settings,
    WizardBundle,
    WizardBundleStep,
    WizardStep,
)
from app.services import server_address
from app.services.app_links import APP_LINKS

INTERNAL = "http://media.lan:8096"
EXTERNAL = "https://media.example.org"
BLOCK = "Before the block\n\n{{ widget:get_the_app }}\n\nAfter the block"
NOTE = "Only admins see this note"


@pytest.fixture
def guide(session):
    """Make a server with one step, open for everyone. Give the page to open."""

    def make(server_type="jellyfin", external=EXTERNAL, markdown=BLOCK):
        session.add(Settings(key="wizard_acl_enabled", value="false"))
        session.add(
            MediaServer(
                name="Family",
                server_type=server_type,
                url=INTERNAL,
                external_url=external,
            )
        )
        session.add(
            WizardStep(
                server_type=server_type,
                category="post_invite",
                position=0,
                markdown=markdown,
            )
        )
        session.commit()
        return f"/wizard/{server_type}/0"

    return make


def _html(response) -> str:
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _links(html: str) -> dict[str, str]:
    """The address of each device of the list."""
    return {
        key: unescape(url)
        for key, url in re.findall(
            r'<li data-device="(\w+)">\s*<a href="([^"]+)"', html
        )
    }


@pytest.mark.parametrize("server_type", ["plex", "jellyfin", "emby"])
def test_the_page_has_the_full_list_without_javascript(client, guide, server_type):
    html = _html(client.get(guide(server_type)))

    apps = dict(APP_LINKS[server_type])
    all_apps = apps.pop("all")
    assert _links(html) == {**apps, "browser": EXTERNAL}
    assert f'href="{all_apps}"' in html
    # Phones first: most guests read the guide on a phone.
    assert list(_links(html))[:3] == ["iphone", "ipad", "android"]
    # Only the empty place for "On this device" waits for the script.
    block = html[html.index("data-get-the-app") : html.index("After the block")]
    assert re.findall(r"<(\w+)[^>]*\shidden\b", block) == ["div"]
    assert "Before the block" in html
    assert NOTE not in html


def test_the_block_never_shows_the_internal_address(client, guide):
    html = _html(client.get(guide(external=None)))

    assert "browser" not in _links(html)
    assert "Open in your browser" not in html
    assert "media.lan" not in html
    assert _links(html)["iphone"]


@pytest.mark.parametrize("address", ["javascript:alert(1)", "media.example.org", "  "])
def test_an_external_address_that_is_not_a_web_address(client, guide, address):
    html = _html(client.get(guide(external=address)))

    assert "browser" not in _links(html)
    assert "javascript:" not in html


def test_the_address_for_the_visitor(client, session, guide):
    page = guide()
    server = MediaServer.query.one()
    server_address.store(server.id, {"localhost": "https://media.vpn.example.org"})
    session.commit()

    assert _links(_html(client.get(page)))["browser"] == "https://media.vpn.example.org"


def test_the_server_of_the_invitation(client, session, guide):
    guide()
    second = MediaServer(
        name="Second",
        server_type="jellyfin",
        url="http://second.lan",
        external_url="https://second.example.org",
    )
    invitation = Invitation(code="SECOND01", unlimited=True)
    invitation.servers.append(second)
    session.add_all([second, invitation])
    session.commit()
    with client.session_transaction() as visitor:
        visitor["wizard_access"] = "SECOND01"

    html = _html(client.get("/wizard/post-wizard"))

    assert _links(html)["browser"] == "https://second.example.org"


def _bundle(session, *steps) -> str:
    bundle = WizardBundle(name="Family", is_public=True)
    session.add(bundle)
    session.flush()
    for position, markdown in enumerate(steps):
        step = WizardStep(
            server_type="custom",
            category="post_invite",
            position=position,
            markdown=markdown,
        )
        session.add(step)
        session.flush()
        session.add(
            WizardBundleStep(bundle_id=bundle.id, step_id=step.id, position=position)
        )
    session.commit()
    return f"/wizard/guide/{bundle.id}"


def test_a_bundle_step_uses_the_server_of_the_guest(client, session, guide):
    guide("emby")
    page = _bundle(session, BLOCK, '{{ widget:get_the_app server="plex" }}')

    first = _links(_html(client.get(f"{page}/0")))
    assert first["android"] == APP_LINKS["emby"]["android"]
    assert first["browser"] == EXTERNAL

    # The step names another server type: its apps, not the address of Emby.
    second = _links(_html(client.get(f"{page}/1")))
    assert second["android"] == APP_LINKS["plex"]["android"]
    assert "browser" not in second


def test_a_server_type_with_only_a_general_page(client, guide):
    html = _html(client.get(guide("audiobookshelf")))

    assert _links(html) == {}
    assert f'href="{APP_LINKS["audiobookshelf"]["all"]}"' in html
    assert NOTE not in html


@pytest.mark.parametrize(
    ("server_type", "markdown"),
    [
        ("komga", BLOCK),
        ("jellyfin", BLOCK.replace("get_the_app", 'get_the_app server="kodi"')),
    ],
)
def test_no_apps_give_a_note_to_the_admin_only(
    client, admin_client, guide, server_type, markdown
):
    page = guide(server_type, markdown=markdown)

    preview = _html(admin_client.get(page))
    assert NOTE in preview
    assert "Before the block" in preview

    with client.session_transaction() as visitor:
        visitor.clear()
    html = _html(client.get(page))
    assert "Before the block" in html
    assert "After the block" in html
    assert NOTE not in html
    assert "data-get-the-app" not in html


@pytest.mark.parametrize("server_type", ["plex", "jellyfin", "emby"])
def test_the_default_download_step_has_the_block(client, session, server_type):
    session.add(Settings(key="wizard_acl_enabled", value="false"))
    session.add(MediaServer(name="Family", server_type=server_type, url=INTERNAL))
    session.commit()

    # No steps in the database: the page shows the files.
    html = _html(client.get(f"/wizard/{server_type}/1"))

    assert _links(html)["android"] == APP_LINKS[server_type]["android"]
    assert "btn btn-primary" in html
    assert "widget:" not in html
