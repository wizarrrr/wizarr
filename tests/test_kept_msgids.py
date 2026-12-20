"""Texts of the redesign that keep the msgid of main, so that the
translations stay. A new msgid for the same text (only a case change, or a
synonym) would drop the translation in every language.
"""

from pathlib import Path

from babel.messages.pofile import read_po

from app.models import Invitation, User

POT = Path(__file__).resolve().parents[1] / "messages.pot"
HX = {"HX-Request": "true"}
KEPT = ["Remove user", "Delete invite", "Add a new wizard step"]
NOT_ADDED = ["Remove User", "Delete Invitation", "New Wizard Step"]


def test_the_template_keeps_the_old_msgids():
    with POT.open("rb") as f:
        msgids = {m.id for m in read_po(f) if m.id}

    assert set(KEPT) <= msgids
    assert not set(NOT_ADDED) & msgids


def test_person_page_titles_its_delete_dialog_remove_user(admin_client, session):
    user = User(token="t-kept", username="kept", code="None")
    session.add(user)
    session.commit()

    body = admin_client.get(f"/user/{user.id}", headers=HX).get_data(as_text=True)

    assert "Remove user" in body
    assert "Remove User" not in body


def test_invitations_use_delete_invite(admin_client, session):
    session.add(Invitation(code="KEPTMSG1", used=False, unlimited=True))
    session.commit()

    page = admin_client.get("/invites", headers=HX).get_data(as_text=True)
    table = admin_client.post("/invite/table", headers=HX).get_data(as_text=True)

    assert "Delete invite" in page
    assert 'aria-label="Delete invite"' in table
    assert "Delete Invitation" not in page + table


def test_wizard_step_form_says_add_a_new_wizard_step(admin_client):
    body = admin_client.get("/settings/wizard/create", headers=HX).get_data(
        as_text=True
    )

    assert "Add a new wizard step" in body
    assert "New Wizard Step" not in body
