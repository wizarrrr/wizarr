"""A bundle that the admin made public is a setup guide for everyone (#1579).

The route /wizard/guide/<bundle_id>/<idx> opens a bundle only when the bundle
has "Public guide" on and "Protect Wizard Access" is off. That is the rule of
the guides of the server types. All other bundles stay closed, as in the
advisory GHSA-q8qw-8jxw-4h7v: a visitor gets the same answer for a private
bundle, an empty bundle and an ID that does not exist.
"""

import io
import json
import re

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import create_engine, text

from app import create_app
from app.config import BaseConfig
from app.models import (
    Invitation,
    MediaServer,
    Settings,
    WizardBundle,
    WizardBundleStep,
    WizardStep,
)
from app.services import wizard_access
from app.services.wizard_access import public_wizard_guides
from app.services.wizard_export_import import WizardExportImportService

PUBLIC_TEXT = "Music guide for everyone"
SECOND_TEXT = "Second public step"
PRIVATE_TEXT = "Private steps of the family"
MISSING_ID = 987650
INTERNAL_URL = "http://jellyfin.lan:8096"
EXTERNAL_URL = "https://media.example.org"
REVISION = "20261223_bundle_is_public"
PREVIOUS_REVISION = "20261221_admin_whats_new_seen"


def _add_bundle(session, name, texts, *, is_public, require=(), bundle_id=None):
    bundle = WizardBundle(id=bundle_id, name=name, is_public=is_public)
    session.add(bundle)
    session.flush()
    for position, markdown in enumerate(texts):
        last = (
            WizardStep.query.filter_by(server_type="custom")
            .order_by(WizardStep.position.desc())
            .first()
        )
        step = WizardStep(
            server_type="custom",
            category="post_invite",
            position=(last.position + 1) if last else 0,
            markdown=markdown,
            require_interaction=position in require,
        )
        session.add(step)
        session.flush()
        session.add(
            WizardBundleStep(bundle_id=bundle.id, step_id=step.id, position=position)
        )
    session.commit()
    return bundle


@pytest.fixture
def bundles(session):
    """A server, an invitation and a public, a private and an empty bundle."""
    server = MediaServer(
        name="Jellyfin",
        server_type="jellyfin",
        url=INTERNAL_URL,
        external_url=EXTERNAL_URL,
        api_key="SERVER-TOKEN-1579",
    )
    invitation = Invitation(code="GUIDE001", used=False)
    invitation.servers.append(server)
    session.add_all([server, invitation])
    session.commit()
    public = _add_bundle(
        session,
        "Music guide",
        [f"# One\n\n{PUBLIC_TEXT}", f"# Two\n\n{SECOND_TEXT}"],
        is_public=True,
        bundle_id=987610,
    )
    private = _add_bundle(
        session,
        "Family",
        [f"# Family\n\n{PRIVATE_TEXT}"],
        is_public=False,
        bundle_id=987620,
    )
    # The IDs have the same length and are in no other part of a response.
    empty = _add_bundle(session, "Empty", [], is_public=True, bundle_id=987630)
    return {
        "public": public.id,
        "private": private.id,
        "empty": empty.id,
        "missing": MISSING_ID,
    }


def _protect(session, protected: bool) -> None:
    """Set "Protect Wizard Access". Without a row, the setting is on."""
    Settings.query.filter_by(key="wizard_acl_enabled").delete()
    if not protected:
        session.add(Settings(key="wizard_acl_enabled", value="false"))
    session.commit()


@pytest.fixture
def actor(request, client, session, bundles):
    """The client of a visitor, of an invitee or of an admin."""
    if request.param == "invitee":
        assert client.get("/j/GUIDE001").status_code == 200
    elif request.param == "admin":
        admin = request.getfixturevalue("admin_user")
        with client.session_transaction() as sess:
            sess["_user_id"] = admin.get_id()
            sess["_fresh"] = True
    client.actor = request.param
    return client


ACTORS = ["visitor", "invitee", "admin"]
KINDS = ["public", "private", "missing", "empty"]
PROTECTION = [True, False]
matrix = pytest.mark.parametrize("protected", PROTECTION)
all_actors = pytest.mark.parametrize("actor", ACTORS, indirect=True)
all_kinds = pytest.mark.parametrize("kind", KINDS)


def _closed(response, actor: str, protected: bool) -> bool:
    """The answer for a bundle that this actor cannot open as a guide."""
    if actor == "visitor" and protected:
        return response.status_code == 302 and response.location == "/wizard/help"
    if actor == "invitee" and protected:
        return response.status_code == 302 and "/login" in response.location
    return response.status_code == 404


def _body(response, bundle_id: int) -> str:
    """The response without the ID that the request had in its URL."""
    return response.get_data(as_text=True).replace(str(bundle_id), "ID")


# ── The matrix: who opens which bundle on which address ─────────────────────


@all_actors
@all_kinds
@matrix
@pytest.mark.parametrize("htmx", [False, True])
def test_guide_route_opens_only_a_public_bundle_of_a_public_wizard(
    actor, session, bundles, kind, protected, htmx
):
    _protect(session, protected)
    headers = {"HX-Request": "true"} if htmx else {}

    response = actor.get(f"/wizard/guide/{bundles[kind]}/0", headers=headers)

    opens = kind == "public" and (not protected or actor.actor == "admin")
    if opens:
        assert response.status_code == 200
        assert PUBLIC_TEXT in response.get_data(as_text=True)
        assert ("<html" in response.get_data(as_text=True)) is not htmx
        if htmx:
            assert response.headers["X-Wizard-Idx"] == "0"
    else:
        assert _closed(response, actor.actor, protected)
    assert PRIVATE_TEXT not in response.get_data(as_text=True)


@pytest.mark.parametrize("actor", ["visitor", "invitee"], indirect=True)
@matrix
@pytest.mark.parametrize("htmx", [False, True])
def test_closed_bundles_give_the_same_answer(actor, session, bundles, protected, htmx):
    """No difference shows which IDs exist."""
    _protect(session, protected)
    headers = {"HX-Request": "true"} if htmx else {}
    closed = ["private", "missing", "empty"] + (["public"] if protected else [])

    answers = set()
    for path in ("/wizard/guide/{}/0", "/wizard/bundle-preview/{}/0"):
        for kind in closed:
            response = actor.get(path.format(bundles[kind]), headers=headers)
            answers.add(
                (
                    path,
                    response.status_code,
                    (response.location or "").replace(str(bundles[kind]), "ID"),
                    tuple(sorted(k for k, _v in response.headers)),
                    _body(response, bundles[kind]),
                )
            )

    assert len(answers) == 2  # one answer for each of the two addresses


@all_actors
@all_kinds
@matrix
def test_old_link_goes_to_the_guide_only_for_a_public_bundle(
    actor, session, bundles, kind, protected
):
    _protect(session, protected)

    response = actor.get(f"/wizard/bundle-preview/{bundles[kind]}/1")

    body = response.get_data(as_text=True)
    if actor.actor == "admin":
        # The preview of the admin did not change.
        if kind == "public":
            assert response.status_code == 200
            assert SECOND_TEXT in body
            assert "/wizard/bundle-preview/" in body
        elif kind == "private":
            assert response.status_code == 200
            assert PRIVATE_TEXT in body
        elif kind == "missing":
            assert response.status_code == 404
        else:
            assert response.status_code == 302
            assert response.location == "/settings/wizard/bundles"
        return

    assert PUBLIC_TEXT not in body
    assert SECOND_TEXT not in body
    assert PRIVATE_TEXT not in body
    assert response.status_code == 302
    if actor.actor == "visitor" and protected:
        assert response.location == "/wizard/help"
    elif kind == "public" and not protected:
        assert response.location == f"/wizard/guide/{bundles[kind]}/1"
    else:
        assert "/login" in response.location


@all_actors
@matrix
def test_server_route_with_custom_stays_closed(actor, session, bundles, protected):
    """A public bundle does not open the "custom" steps of all bundles."""
    _protect(session, protected)

    for index in range(4):
        response = actor.get(f"/wizard/custom/{index}")

        if actor.actor == "admin":
            assert response.status_code == 200
        else:
            assert _closed(response, actor.actor, protected)
            body = response.get_data(as_text=True)
            assert PUBLIC_TEXT not in body
            assert PRIVATE_TEXT not in body


# ── IDs and indexes that the database cannot store ──────────────────────────

# SQLite stores integers up to 2**63 - 1.
HUGE_IDS = [2**63 - 1, 2**63, 2**64, 10**30]


def _answer(response, bundle_id: int) -> tuple:
    return (
        response.status_code,
        (response.location or "").replace(str(bundle_id), "ID"),
        _body(response, bundle_id),
    )


@all_actors
@matrix
@pytest.mark.parametrize("huge_id", HUGE_IDS)
@pytest.mark.parametrize("path", ["/wizard/guide/{}/0", "/wizard/bundle-preview/{}/0"])
def test_huge_id_is_an_id_that_does_not_exist(
    actor, session, bundles, protected, huge_id, path
):
    _protect(session, protected)

    missing = actor.get(path.format(MISSING_ID))
    huge = actor.get(path.format(huge_id))

    assert huge.status_code in (302, 404)
    assert _answer(huge, huge_id) == _answer(missing, MISSING_ID)


@all_actors
@pytest.mark.parametrize(
    "path", ["/wizard/guide/{}/{}", "/wizard/bundle-preview/{}/{}"]
)
def test_huge_index_shows_the_last_step_or_stays_closed(actor, session, bundles, path):
    _protect(session, False)

    public = actor.get(path.format(bundles["public"], 10**30), follow_redirects=True)
    missing = actor.get(path.format(MISSING_ID, 10**30))

    assert public.status_code == 200
    assert SECOND_TEXT in public.get_data(as_text=True)
    assert missing.status_code in (302, 404)


# ── The order of the steps, the session ─────────────────────────────────────


def test_steps_before_the_invitation_come_first(client, admin_user, session, bundles):
    """The bundle order is: after, before, after. The guide shows before first."""
    _protect(session, False)
    bundle = _add_bundle(
        session,
        "Mixed",
        ["# A\n\nAfter one", "# B\n\nBefore", "# C\n\nAfter two"],
        is_public=True,
    )
    middle = bundle.steps[1].step
    middle.category = "pre_invite"
    session.commit()
    expected = ["Before", "After one", "After two"]

    for index, text_of_step in enumerate(expected):
        html = client.get(f"/wizard/guide/{bundle.id}/{index}").get_data(as_text=True)
        assert text_of_step in html
        assert not any(other in html for other in expected if other != text_of_step)

    with client.session_transaction() as sess:
        sess["_user_id"] = admin_user.get_id()
        sess["_fresh"] = True
    for index, (text_of_step, label) in enumerate(
        zip(
            expected,
            ["Before Invitation", "After Invitation", "After Invitation"],
            strict=True,
        )
    ):
        response = client.get(
            f"/wizard/bundle-preview/{bundle.id}/{index}",
            headers={"HX-Request": "true"},
        )
        assert text_of_step in response.get_data(as_text=True)
        assert label in response.get_data(as_text=True)
        assert response.headers["X-Wizard-Step-Phase"] == (
            "pre" if index == 0 else "post"
        )


@pytest.mark.parametrize("htmx", [False, True])
def test_guide_writes_nothing_into_the_session(client, session, bundles, htmx):
    """A visitor of a guide must not get the wizard of an invitee."""
    _protect(session, False)
    headers = {"HX-Request": "true"} if htmx else {}

    for index in (0, 1):
        opened = client.get(
            f"/wizard/guide/{bundles['public']}/{index}", headers=headers
        )
        assert opened.status_code == 200
    client.get(f"/wizard/bundle-preview/{bundles['public']}/0", headers=headers)

    with client.session_transaction() as sess:
        assert "wizard_bundle_id" not in sess
        assert "wizard_access" not in sess
        assert not [key for key in sess if "invite" in key or "wizard" in key]
    # The wizard of an invitee stays closed for this visitor.
    assert client.get("/wizard/bundle/0").status_code == 302
    _protect(session, True)
    assert client.get("/wizard/jellyfin/0").location == "/wizard/help"


def test_admin_sees_why_an_empty_bundle_has_no_preview(admin_client, session, bundles):
    """The preview of an empty bundle opens the bundle list with the notice."""
    response = admin_client.get(f"/wizard/bundle-preview/{bundles['empty']}/0")

    assert response.status_code == 302
    page = admin_client.get(response.location)
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "<html" in html
    # The Settings page opens on the Wizard entry and loads the bundle list.
    load = re.search(r'<[^>]*hx-get="/settings/wizard/bundles"[^>]*>', html)
    assert load and 'hx-trigger="load"' in load.group(0)
    assert "selected: 'wizard'" in html or "tabs('wizard')" in html
    bundle_list = admin_client.get(
        "/settings/wizard/bundles", headers={"HX-Request": "true"}
    ).get_data(as_text=True)
    assert "This bundle has no steps to preview." in bundle_list
    assert "data-public-bundle" in bundle_list


# ── The limits of a public bundle ───────────────────────────────────────────


def test_turning_the_switch_off_closes_the_link_at_once(
    client, admin_user, session, bundles
):
    _protect(session, False)
    guide = f"/wizard/guide/{bundles['public']}/0"
    old_link = f"/wizard/bundle-preview/{bundles['public']}/0"
    assert client.get(guide).status_code == 200
    assert client.get(old_link).location == guide

    with client.session_transaction() as sess:
        sess["_user_id"] = admin_user.get_id()
        sess["_fresh"] = True
    # A switch that is off is not in the form data.
    saved = client.post(
        f"/settings/wizard/bundle/{bundles['public']}/edit",
        data={"name": "Music guide", "description": ""},
    )
    assert saved.status_code == 302
    client.get("/logout")
    with client.session_transaction() as sess:
        sess.clear()

    assert session.get(WizardBundle, bundles["public"]).is_public is False
    assert client.get(guide).status_code == 404
    assert "/login" in client.get(old_link).location
    assert client.get(guide, headers={"HX-Request": "true"}).status_code == 404


def test_protecting_the_wizard_closes_the_link_at_once(client, session, bundles):
    _protect(session, False)
    guide = f"/wizard/guide/{bundles['public']}/0"
    assert client.get(guide).status_code == 200

    _protect(session, True)

    assert client.get(guide).location == "/wizard/help"


@pytest.mark.parametrize("index", [0, 1, 2, 3, 50])
def test_public_bundle_does_not_reach_a_step_of_a_private_bundle(
    client, session, bundles, index
):
    _protect(session, False)

    response = client.get(f"/wizard/guide/{bundles['public']}/{index}")

    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert PRIVATE_TEXT not in body
    # An index after the last step shows the last step of this bundle.
    assert (PUBLIC_TEXT if index == 0 else SECOND_TEXT) in body


def test_negative_and_text_indexes_do_not_open_a_bundle(client, session, bundles):
    _protect(session, False)

    for index in ("-1", "x", "0/0"):
        response = client.get(f"/wizard/guide/{bundles['private']}/{index}")
        assert response.status_code == 404
        assert PRIVATE_TEXT not in response.get_data(as_text=True)


def test_orphaned_rows_do_not_make_a_bundle_a_guide(client, session, bundles):
    """A bundle that has only rows without a step is an empty bundle."""
    _protect(session, False)
    step = WizardStep(server_type="custom", position=90, markdown="# Gone")
    session.add(step)
    session.flush()
    session.add(
        WizardBundleStep(bundle_id=bundles["empty"], step_id=step.id, position=0)
    )
    session.commit()
    session.execute(text("PRAGMA foreign_keys=OFF"))
    session.execute(text("DELETE FROM wizard_step WHERE id = :id"), {"id": step.id})
    session.commit()
    session.execute(text("PRAGMA foreign_keys=ON"))

    assert client.get(f"/wizard/guide/{bundles['empty']}/0").status_code == 404
    old_link = client.get(f"/wizard/bundle-preview/{bundles['empty']}/0")
    assert "/login" in old_link.location
    assert [b.id for b in wizard_access.public_wizard_bundles()] == [bundles["public"]]


# ── Navigation of a visitor ─────────────────────────────────────────────────


def test_navigation_of_the_guide_stays_on_the_guide(client, session, bundles):
    _protect(session, False)
    bundle_id = bundles["public"]

    html = client.get(f"/wizard/guide/{bundle_id}/0").get_data(as_text=True)

    assert f'hx-get="/wizard/guide/{bundle_id}/1"' in html
    assert f'href="/wizard/guide/{bundle_id}/1"' in html
    assert f'data-step-url="/wizard/guide/{bundle_id}/987654321"' in html
    assert "bundle-preview" not in html
    assert "/wizard/bundle/" not in html
    assert "Step 1 of 2" in html
    # The labels of the admin preview are not for a visitor.
    assert "After Invitation" not in html
    # The last step has no "Finish": a visitor has no invitation to finish.
    last = client.get(f"/wizard/guide/{bundle_id}/1").get_data(as_text=True)
    assert f'href="/wizard/guide/{bundle_id}/0"' in last
    assert 'data-completion-url=""' in last
    assert "/wizard/complete" not in last


def test_htmx_step_of_the_guide_gives_the_step_state(client, session, bundles):
    _protect(session, False)

    response = client.get(
        f"/wizard/guide/{bundles['public']}/1?dir=next",
        headers={"HX-Request": "true"},
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert response.headers["X-Wizard-Idx"] == "1"
    assert response.headers["X-Require-Interaction"] == "false"
    assert SECOND_TEXT in html
    assert 'data-direction="next"' in html
    assert "Step 2 of 2" in html


def test_step_that_requires_interaction_blocks_next_for_a_visitor(client, session):
    _protect(session, False)
    bundle = _add_bundle(
        session,
        "Gated",
        ["# Gate\n\n[Open the app](#app)", "# Done"],
        is_public=True,
        require={0},
    )

    page = client.get(f"/wizard/guide/{bundle.id}/0")
    swap = client.get(f"/wizard/guide/{bundle.id}/0", headers={"HX-Request": "true"})

    assert page.get_data(as_text=True).count('aria-disabled="true"') == 2
    assert swap.headers["X-Require-Interaction"] == "true"


# ── What a step shows ───────────────────────────────────────────────────────

LEAK_STEP = """# Links

server: {{ server_url }} / {{ settings.server_url }}
external: {{ external_url }}
key: {{ api_key }} {{ settings.api_key }} {{ ombi_api_key }} {{ invite_code }}
all: {{ settings }}
"""


@pytest.mark.parametrize("actor", ["visitor", "invitee"], indirect=True)
def test_guide_does_not_show_internal_url_token_or_invitation_code(
    actor, session, bundles
):
    _protect(session, False)
    session.add(Settings(key="ombi_api_key", value="OMBI-SECRET-1579"))
    bundle = _add_bundle(session, "Links", [LEAK_STEP], is_public=True)

    html = actor.get(f"/wizard/guide/{bundle.id}/0").get_data(as_text=True)

    assert EXTERNAL_URL in html
    assert "jellyfin.lan" not in html
    assert "SERVER-TOKEN-1579" not in html
    assert "OMBI-SECRET-1579" not in html
    assert "GUIDE001" not in html


def test_guide_shows_the_server_url_when_there_is_no_external_url(
    client, session, bundles
):
    """As in the guides of the server types: then this is the only address."""
    _protect(session, False)
    MediaServer.query.one().external_url = None
    bundle = _add_bundle(session, "Links", [LEAK_STEP], is_public=True)

    html = client.get(f"/wizard/guide/{bundle.id}/0").get_data(as_text=True)

    assert INTERNAL_URL in html
    assert "SERVER-TOKEN-1579" not in html


# ── The help page ───────────────────────────────────────────────────────────


def test_help_page_lists_the_public_bundles(client, session, bundles):
    _protect(session, False)

    html = client.get("/wizard/help").get_data(as_text=True)

    assert f'href="/wizard/guide/{bundles["public"]}/0"' in html
    assert "Music guide" in html
    assert 'href="/wizard/jellyfin/0"' in html
    assert "Family" not in html
    assert f"/wizard/guide/{bundles['private']}/" not in html
    assert f"/wizard/guide/{bundles['empty']}/" not in html
    assert "bundle-preview" not in html


def test_help_page_of_a_protected_wizard_lists_no_bundle(client, session, bundles):
    html = client.get("/wizard/help").get_data(as_text=True)

    assert "/wizard/guide/" not in html
    assert "Music guide" not in html
    assert wizard_access.public_wizard_bundles() == []


def test_help_page_lists_a_public_bundle_without_a_server(client, session):
    """A bundle can be the guide of a service that has no server in Wizarr."""
    _protect(session, False)
    bundle = _add_bundle(session, "Requests", ["# Requests"], is_public=True)

    html = client.get("/wizard/help").get_data(as_text=True)

    assert f'href="/wizard/guide/{bundle.id}/0"' in html
    assert "Select a setup guide" in html or "Requests" in html


def test_public_bundles_do_not_add_a_server_type_guide(session, bundles):
    """The guides of step() stay the server types that have a server."""
    _protect(session, False)

    assert [guide.server_type for guide in public_wizard_guides()] == ["jellyfin"]
    assert [bundle.id for bundle in wizard_access.public_wizard_bundles()] == [
        bundles["public"]
    ]


# ── The switch in the form, the badge in the list ───────────────────────────


def test_new_bundle_is_private_without_the_switch(admin_client, session):
    admin_client.post("/settings/wizard/bundle/create", data={"name": "Plain"})

    assert WizardBundle.query.filter_by(name="Plain").one().is_public is False
    assert WizardBundle(name="Model default").is_public in (None, False)


def test_admin_makes_a_bundle_public_and_private_again(admin_client, session):
    admin_client.post(
        "/settings/wizard/bundle/create", data={"name": "Guide", "is_public": "1"}
    )
    bundle = WizardBundle.query.filter_by(name="Guide").one()
    assert bundle.is_public is True

    admin_client.post(
        f"/settings/wizard/bundle/{bundle.id}/edit",
        data={"name": "Guide", "is_public": "1"},
    )
    session.refresh(bundle)
    assert bundle.is_public is True

    admin_client.post(f"/settings/wizard/bundle/{bundle.id}/edit", data={"name": "G"})
    session.refresh(bundle)
    assert bundle.is_public is False


@pytest.mark.parametrize("htmx", [False, True])
@pytest.mark.parametrize("protected", PROTECTION)
def test_bundle_form_has_the_public_guide_switch(
    admin_client, session, bundles, htmx, protected
):
    _protect(session, protected)
    headers = {"HX-Request": "true"} if htmx else {}

    new = admin_client.get("/settings/wizard/bundle/create", headers=headers)
    edit = admin_client.get(
        f"/settings/wizard/bundle/{bundles['public']}/edit", headers=headers
    )

    for response, checked in ((new, False), (edit, True)):
        html = response.get_data(as_text=True)
        switch = re.search(r'<input[^>]*name="is_public"[^>]*>', html)
        assert switch, html
        assert 'role="switch"' in switch.group(0)
        assert ("checked" in switch.group(0)) is checked
        assert "Public guide" in html
        assert "without an invitation" in html
        assert "help page" in html
        assert ("Protect Wizard Access" in html) is protected


@pytest.mark.parametrize("protected", PROTECTION)
def test_bundle_list_shows_the_badge_and_the_link(
    admin_client, session, bundles, protected
):
    _protect(session, protected)

    html = admin_client.get(
        "/settings/wizard/bundles", headers={"HX-Request": "true"}
    ).get_data(as_text=True)

    assert html.count("data-public-bundle") == 2  # the public and the empty one
    assert f'data-copy-path="/wizard/guide/{bundles["public"]}/0"' in html
    assert f"/wizard/guide/{bundles['private']}/" not in html
    assert "Copy the public link" in html
    assert ("Protect Wizard Access" in html) is protected


# ── Export and import ───────────────────────────────────────────────────────


def test_export_of_a_public_bundle_has_the_same_fields_as_before(session, bundles):
    data = WizardExportImportService(session).export_bundle(bundles["public"]).to_dict()

    assert set(data) == {"export_date", "export_type", "bundle", "total_count"}
    assert set(data["bundle"]) == {"name", "description", "steps"}
    assert "is_public" not in json.dumps(data)


def _public_file(name: str) -> dict:
    return {
        "export_type": "bundle",
        "is_public": True,
        "bundle": {
            "name": name,
            "description": None,
            "is_public": True,
            "public": True,
            "steps": [
                {
                    "server_type": "custom",
                    "position": 0,
                    "markdown": "# Imported",
                    "is_public": True,
                }
            ],
        },
    }


def test_imported_bundle_is_private_when_the_file_says_public(session, bundles):
    result = WizardExportImportService(session).import_data(_public_file("Imported"))

    assert result.success
    assert WizardBundle.query.filter_by(name="Imported").one().is_public is False


def test_import_that_replaces_a_public_bundle_makes_it_private(
    admin_client, session, bundles
):
    _protect(session, False)
    upload = io.BytesIO(json.dumps(_public_file("Music guide")).encode())

    response = admin_client.post(
        "/settings/wizard/import",
        data={"file": (upload, "bundle.json"), "replace_existing": "y"},
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    bundle = WizardBundle.query.filter_by(name="Music guide").one()
    assert bundle.is_public is False
    admin_client.get("/logout")
    for bundle_id in {bundle.id, bundles["public"]}:
        assert admin_client.get(f"/wizard/guide/{bundle_id}/0").status_code == 404


def test_export_then_import_of_a_public_bundle_gives_a_private_copy(session, bundles):
    service = WizardExportImportService(session)
    data = service.export_bundle(bundles["public"]).to_dict()
    data["bundle"]["name"] = "Copy"

    assert service.import_data(data).success

    assert WizardBundle.query.filter_by(name="Copy").one().is_public is False
    assert session.get(WizardBundle, bundles["public"]).is_public is True


def test_api_does_not_show_or_set_the_switch(client, session, bundles):
    """The API has no bundle resource. It only takes the ID for an invitation."""
    spec = client.get("/api/swagger.json")

    assert spec.status_code == 200
    assert "is_public" not in spec.get_data(as_text=True)


# ── The migration ───────────────────────────────────────────────────────────


class _MigrationConfig(BaseConfig):
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = None


def _bundle_columns(connection) -> dict:
    rows = connection.execute(text("PRAGMA table_info(wizard_bundle)"))
    return {row[1]: row for row in rows}


def test_migration_keeps_each_bundle_private_and_can_go_down(tmp_path):
    url = f"sqlite:///{tmp_path / 'bundles.db'}"
    config = _MigrationConfig()
    config.SQLALCHEMY_DATABASE_URI = url
    app = create_app(config)  # type: ignore
    engine = create_engine(url)

    with app.app_context():
        upgrade(revision=PREVIOUS_REVISION)
        with engine.begin() as connection:
            assert "is_public" not in _bundle_columns(connection)
            connection.execute(
                text(
                    "INSERT INTO wizard_step (id, server_type, position, markdown,"
                    " category, require_interaction, created_at, updated_at)"
                    " VALUES (1, 'custom', 0, '# Old', 'post_invite', 0,"
                    " '2026-12-01 00:00:00', '2026-12-01 00:00:00')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO wizard_bundle (id, name, description) VALUES"
                    " (1, 'Old guide', 'Shared before'), (2, 'Other', NULL)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO wizard_bundle_step (bundle_id, step_id, position)"
                    " VALUES (1, 1, 0)"
                )
            )

        upgrade(revision=REVISION)
        upgrade(revision=REVISION)  # a second start changes nothing

        with engine.begin() as connection:
            column = _bundle_columns(connection)["is_public"]
            assert column[3] == 1  # NOT NULL
            assert column[4] is not None  # a server default
            rows = connection.execute(
                text("SELECT id, name, description, is_public FROM wizard_bundle")
            ).fetchall()
            assert rows == [(1, "Old guide", "Shared before", 0), (2, "Other", None, 0)]
            # A row without a value gets the server default: private.
            connection.execute(
                text("INSERT INTO wizard_bundle (id, name) VALUES (3, 'New')")
            )
            connection.execute(
                text("UPDATE wizard_bundle SET is_public = 1 WHERE id = 1")
            )
            assert connection.execute(
                text("SELECT is_public FROM wizard_bundle WHERE id = 3")
            ).scalar() in (0, False)
            assert (
                connection.execute(
                    text("SELECT COUNT(*) FROM wizard_bundle_step")
                ).scalar()
                == 1
            )

        downgrade(revision=PREVIOUS_REVISION)

        with engine.begin() as connection:
            assert "is_public" not in _bundle_columns(connection)
            names = connection.execute(
                text("SELECT id, name FROM wizard_bundle ORDER BY id")
            ).fetchall()
            assert names == [(1, "Old guide"), (2, "Other"), (3, "New")]
            # The steps of the bundles stay through the table rebuild.
            assert connection.execute(
                text("SELECT bundle_id, step_id FROM wizard_bundle_step")
            ).fetchall() == [(1, 1)]

        upgrade(revision=REVISION)

        with engine.begin() as connection:
            # After down and up again, no bundle is public.
            assert (
                connection.execute(
                    text("SELECT COUNT(*) FROM wizard_bundle WHERE is_public")
                ).scalar()
                == 0
            )
    engine.dispose()


def _migrated_to_previous(tmp_path):
    url = f"sqlite:///{tmp_path / 'bundles.db'}"
    config = _MigrationConfig()
    config.SQLALCHEMY_DATABASE_URI = url
    return create_app(config), create_engine(url)  # type: ignore


def test_migration_skips_a_column_that_is_there(tmp_path):
    """A start that stopped after the ALTER TABLE must not fail the next start."""
    app, engine = _migrated_to_previous(tmp_path)
    with app.app_context():
        upgrade(revision=PREVIOUS_REVISION)
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE wizard_bundle ADD COLUMN is_public BOOLEAN"
                    " NOT NULL DEFAULT 0"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO wizard_bundle (id, name, is_public) VALUES (1, 'A', 1)"
                )
            )

        upgrade(revision=REVISION)

        with engine.begin() as connection:
            rows = connection.execute(
                text("SELECT id, is_public FROM wizard_bundle")
            ).fetchall()
            assert rows == [(1, 1)]
            connection.execute(text("ALTER TABLE wizard_bundle DROP COLUMN is_public"))

        # Down without the column changes nothing and does not fail.
        downgrade(revision=PREVIOUS_REVISION)

        with engine.begin() as connection:
            assert "is_public" not in _bundle_columns(connection)
            assert connection.execute(
                text("SELECT id, name FROM wizard_bundle")
            ).fetchall() == [(1, "A")]
    engine.dispose()


def test_migration_drops_the_table_that_a_failed_rebuild_left(tmp_path):
    app, engine = _migrated_to_previous(tmp_path)
    leftover = "CREATE TABLE _alembic_tmp_wizard_bundle (id INTEGER, junk TEXT)"
    tables = text(
        "SELECT COUNT(*) FROM sqlite_master WHERE name = '_alembic_tmp_wizard_bundle'"
    )
    with app.app_context():
        upgrade(revision=PREVIOUS_REVISION)
        with engine.begin() as connection:
            connection.execute(text(leftover))
            connection.execute(
                text("INSERT INTO wizard_bundle (id, name) VALUES (1, 'A')")
            )

        upgrade(revision=REVISION)

        with engine.begin() as connection:
            assert connection.execute(tables).scalar() == 0
            assert "is_public" in _bundle_columns(connection)
            connection.execute(text(leftover))

        downgrade(revision=PREVIOUS_REVISION)

        with engine.begin() as connection:
            assert connection.execute(tables).scalar() == 0
            assert "is_public" not in _bundle_columns(connection)
            assert connection.execute(
                text("SELECT id, name FROM wizard_bundle")
            ).fetchall() == [(1, "A")]
    engine.dispose()
