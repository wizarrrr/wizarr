"""A response must target an element that a page has.

htmx drops a response whose ``HX-Retarget`` or ``hx-target`` finds no element,
and the user sees nothing. That is what happened to the message of a refused
delete: it went to ``#modal-user``, an element that the redesign removed.
"""

import re
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.models import MediaServer, User
from app.services.media import service

APP = Path(__file__).resolve().parents[1] / "app"
HX = {"HX-Request": "true"}

_ID = re.compile(r"""\bid=["']([\w-]+)["']""")
_MODAL = re.compile(r"""\bmodal\(\s*["']([\w-]+)["']""")
# headers["HX-Retarget"] = "#id", hx-target="#id", {"hx-target": "#id"}
_TARGET = re.compile(
    r"""(?:HX-Retarget["']\]|hx-target)["']?\s*[=:]\s*["']#([\w-]+)["']"""
)


def _ids_in_the_templates():
    ids = set()
    for path in APP.rglob("*.html"):
        if "node_modules" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        ids |= set(_ID.findall(text))
        for modal in _MODAL.findall(text):
            ids |= {modal, f"{modal}-body", f"{modal}-title"}
    return ids


def _targets_in_the_code():
    found = {}
    for path in [*APP.rglob("*.html"), *(APP / "blueprints").rglob("*.py")]:
        if "node_modules" in path.parts:
            continue
        for target in _TARGET.findall(path.read_text(encoding="utf-8")):
            found.setdefault(target, str(path.relative_to(APP)))
    return found


def test_each_target_is_in_a_template():
    targets = _targets_in_the_code()
    assert {"content", "delete-user-dialog-body", "user-email-error"} <= set(targets)

    ids = _ids_in_the_templates()
    assert {t: path for t, path in targets.items() if t not in ids} == {}


@pytest.fixture
def kept_user(session, monkeypatch):
    """A user whose media server refuses the delete."""
    server = MediaServer(
        name="ABS", server_type="audiobookshelf", url="http://x.local", api_key="k"
    )
    session.add(server)
    session.flush()
    user = User(token="t", username="sam", code="CODE", server_id=server.id)
    session.add(user)
    session.commit()
    refusing = Mock()
    refusing.delete_user.side_effect = RuntimeError("refused")
    monkeypatch.setattr(service, "get_client_for_media_server", lambda _s: refusing)
    return user


@pytest.mark.parametrize(
    ("page", "action", "field"),
    [
        ("/user/{user}", "/users/process-deletion", "server_accounts"),
        ("/user/{user}", "/users/{user}/remove-from-server/{server}", None),
        ("/users", "/users/bulk-delete", "uids"),
    ],
)
def test_the_message_of_a_refused_delete_has_a_place_on_its_page(
    admin_client, kept_user, page, action, field
):
    ids = {"user": kept_user.id, "server": kept_user.server_id}
    on_the_page = set(
        _ID.findall(admin_client.get(page.format(**ids), headers=HX).text)
    )

    response = admin_client.post(
        action.format(**ids), data={field: kept_user.id} if field else {}, headers=HX
    )

    target = response.headers["HX-Retarget"].removeprefix("#")
    assert target in on_the_page
    # js/ui/dialog.js opens the dialog of a swap into its body.
    assert target.endswith("-dialog-body")
    # The message uses no other target, and no old function of the page.
    assert set(_TARGET.findall(response.text)) <= on_the_page
    assert "onclick" not in response.text
