"""The wizard step forms take their server types from the client registry.

The step editor and the "from preset" form listed seven server types by hand,
so steps for Navidrome or Drop could not be made. They now use
server_type_choices(), the helper the server modals use.
"""

import re

from app.extensions import db
from app.forms.wizard import WizardPresetForm, WizardStepForm
from app.models import WizardStep
from app.services.media.client_base import CLIENTS
from app.services.media.service import server_type_choices


def _server_type_options(html):
    """Return the option values of the server_type <select> only."""
    m = re.search(r'<select[^>]*name="server_type"[^>]*>(.*?)</select>', html, re.S)
    assert m, "no server_type select in page"
    return re.findall(r'<option[^>]*value="([^"]+)"', m.group(1))


def _selected_server_type(html):
    m = re.search(r'<select[^>]*name="server_type"[^>]*>(.*?)</select>', html, re.S)
    sel = re.search(
        r'<option[^>]*selected[^>]*value="([^"]+)"|<option[^>]*value="([^"]+)"[^>]*selected',
        m.group(1),
    )
    return sel and (sel.group(1) or sel.group(2))


def test_both_forms_use_the_registry(app):
    with app.test_request_context():
        expected = server_type_choices()
        assert WizardStepForm().server_type.choices == expected
        assert WizardPresetForm().server_type.choices == expected
    assert "navidrome" in [v for v, _ in expected]


def test_step_editor_offers_every_registered_type(admin_client):
    html = admin_client.get("/settings/wizard/create").get_data(as_text=True)
    options = _server_type_options(html)
    assert set(options) == set(CLIENTS)
    assert options[:3] == ["plex", "jellyfin", "emby"]


def test_preset_form_offers_navidrome(admin_client):
    html = admin_client.get("/settings/wizard/create-preset").get_data(as_text=True)
    assert "navidrome" in _server_type_options(html)


def test_a_navidrome_step_can_be_created(app, admin_client):
    resp = admin_client.post(
        "/settings/wizard/create",
        data={
            "server_type": "navidrome",
            "category": "post_invite",
            "title": "Hello",
            "markdown": "# Welcome to the music",
        },
    )
    assert resp.status_code in (200, 302)
    with app.app_context():
        step = WizardStep.query.filter_by(title="Hello").one()
        assert step.server_type == "navidrome"


def test_editing_keeps_an_unregistered_type(app, admin_client):
    """A step for a type with no client must not be re-typed when saved."""
    with app.app_context():
        step = WizardStep(
            server_type="mystery",
            category="post_invite",
            position=0,
            title="Old",
            markdown="body",
        )
        db.session.add(step)
        db.session.commit()
        step_id = step.id

    html = admin_client.get(f"/settings/wizard/{step_id}/edit").get_data(as_text=True)
    assert _selected_server_type(html) == "mystery"

    resp = admin_client.post(
        f"/settings/wizard/{step_id}/edit",
        data={
            "server_type": "mystery",
            "category": "post_invite",
            "title": "New",
            "markdown": "body",
        },
    )
    assert resp.status_code in (200, 302)
    with app.app_context():
        step = db.session.get(WizardStep, step_id)
        assert step.title == "New"
        assert step.server_type == "mystery"
