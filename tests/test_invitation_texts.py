"""The label (#902), the guest name and the guest message (#732) of an invitation."""

import hashlib

import pytest

from app.models import ApiKey, Invitation, MediaServer

RAW_KEY = "test_api_key_12345"
HTMX = {"HX-Request": "true"}
LABEL = "Zoé's <b>cousin</b> & co"


@pytest.fixture
def server(session):
    server = MediaServer(
        name="Films",
        server_type="jellyfin",
        url="http://films.local",
        api_key="key",
        verified=True,
    )
    session.add(server)
    session.commit()
    return server


@pytest.fixture
def api(client, session, admin_user):
    session.add(
        ApiKey(
            name="Test",
            key_hash=hashlib.sha256(RAW_KEY.encode()).hexdigest(),
            created_by_id=admin_user.id,
            is_active=True,
        )
    )
    session.commit()

    def call(method, path, **json):
        kwargs = {"json": json} if method == "post" else {}
        return getattr(client, method)(
            f"/api{path}", headers={"X-API-Key": RAW_KEY}, **kwargs
        )

    return call


def _create(client, server, **form):
    return client.post(
        "/invite",
        data={"server_ids": str(server.id), "expires": "never", **form},
        headers=HTMX,
    )


# ─── The create-invite sheet ────────────────────────────────────────────────


def test_the_sheet_stores_the_texts(admin_client, server):
    response = _create(
        admin_client,
        server,
        label=f"  {LABEL} ",
        guest_name=" Zoé ",
        guest_message="Hello\r\n\r\nSee you soon \r\n",
    )

    assert response.status_code == 200
    invitation = Invitation.query.one()
    assert invitation.label == LABEL
    assert invitation.guest_name == "Zoé"
    assert invitation.guest_message == "Hello\n\nSee you soon"


@pytest.mark.parametrize(
    "form", [{}, {"label": "  ", "guest_name": "", "guest_message": "\r\n "}]
)
def test_empty_texts_are_null(admin_client, server, form):
    assert _create(admin_client, server, **form).status_code == 200

    invitation = Invitation.query.one()
    assert invitation.label is None
    assert invitation.guest_name is None
    assert invitation.guest_message is None


@pytest.mark.parametrize(
    ("name", "field", "maximum"),
    [
        ("label", "Label", 100),
        ("guest_name", "Name of the guest", 100),
        ("guest_message", "Message for the guest", 1000),
    ],
)
def test_a_text_has_a_maximum_length(admin_client, server, name, field, maximum):
    response = _create(admin_client, server, **{name: "é" * (maximum + 1)})

    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert f"{field}: use a text of {maximum} characters or fewer." in body
    assert Invitation.query.count() == 0

    # A line end is one character, as the browser counts it.
    longest = "é" * maximum
    if name == "guest_message":
        longest = "é\r\n" * (maximum // 2 - 1) + "éé"
    assert _create(admin_client, server, **{name: longest}).status_code == 200


# ─── The API ────────────────────────────────────────────────────────────────


def test_the_api_takes_and_returns_the_texts(api, server):
    texts = {"label": LABEL, "guest_name": "Zoé", "guest_message": "One\nTwo"}

    created = api("post", "/invitations", server_ids=[server.id], **texts)

    assert created.status_code == 201
    assert texts.items() <= created.get_json()["invitation"].items()
    listed = api("get", "/invitations").get_json()["invitations"]
    assert texts.items() <= listed[0].items()


@pytest.mark.parametrize(
    "texts", [{}, {"label": None, "guest_name": " ", "guest_message": None}]
)
def test_the_api_gives_null_without_a_text(api, server, texts):
    created = api("post", "/invitations", server_ids=[server.id], **texts)

    assert created.status_code == 201
    invitation = created.get_json()["invitation"]
    assert invitation["label"] is None
    assert invitation["guest_name"] is None
    assert invitation["guest_message"] is None


def test_the_api_refuses_a_long_text(api, server):
    response = api("post", "/invitations", server_ids=[server.id], label="x" * 101)

    assert response.status_code == 400
    error = response.get_json()["error"]
    assert error == "Label: use a text of 100 characters or fewer."
    assert Invitation.query.count() == 0


@pytest.mark.parametrize("name", ["label", "guest_name", "guest_message"])
@pytest.mark.parametrize("value", [5, ["a"], {"a": 1}])
def test_the_api_refuses_a_value_that_is_not_a_text(api, server, name, value):
    response = api("post", "/invitations", server_ids=[server.id], **{name: value})

    assert response.status_code == 400
    assert Invitation.query.count() == 0
