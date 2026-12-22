from app.forms.join import JoinForm
from app.models import Settings
from app.services.password_policy import (
    DEFAULT_MIN_PASSWORD_LENGTH,
    DEFAULT_PASSWORD_SETTINGS,
    MAX_PASSWORD_LENGTH,
    get_password_policy,
    validate_password,
)


def _set_setting(session, key, value):
    session.add(Settings(key=key, value=value))
    session.commit()


def test_default_policy_is_strong_and_allows_passphrases(session):
    policy = get_password_policy()

    assert DEFAULT_PASSWORD_SETTINGS == {
        "password_min_length": DEFAULT_MIN_PASSWORD_LENGTH,
        "password_require_uppercase": False,
        "password_require_lowercase": False,
        "password_require_digit": False,
        "password_require_symbol": False,
    }
    assert policy.min_length == DEFAULT_MIN_PASSWORD_LENGTH
    assert policy.max_length == MAX_PASSWORD_LENGTH
    assert policy.require_uppercase is False
    assert policy.require_lowercase is False
    assert policy.require_digit is False
    assert policy.require_symbol is False
    assert policy.validate("a long but all lowercase passphrase") == []


def test_policy_settings_apply_immediately(session):
    _set_setting(session, "password_min_length", "12")
    _set_setting(session, "password_require_uppercase", "true")
    _set_setting(session, "password_require_symbol", "true")

    assert validate_password("a sufficiently long password") == [
        "At least one uppercase letter",
        "At least one symbol",
    ]
    assert validate_password("A sufficiently long password!") == []


def test_policy_help_text_lists_each_active_requirement(session):
    _set_setting(session, "password_min_length", "18")
    _set_setting(session, "password_require_uppercase", "true")
    _set_setting(session, "password_require_digit", "true")

    assert get_password_policy().help_text == [
        "At least 18 characters",
        "No more than 128 characters",
        "At least one uppercase letter",
        "At least one number",
    ]


def test_profile_displays_policy_help_as_a_bullet_list(admin_client, session):
    _set_setting(session, "password_min_length", "18")
    _set_setting(session, "password_require_symbol", "true")

    response = admin_client.get("/profile")

    assert b'<ul id="new-password-help"' in response.data
    assert b'id="confirm-password-help"' not in response.data
    assert b"<li>At least 18 characters</li>" in response.data
    assert b"<li>No more than 128 characters</li>" in response.data
    assert b"<li>At least one symbol</li>" in response.data


def test_policy_keeps_the_128_character_hard_limit(session):
    assert validate_password("a" * (MAX_PASSWORD_LENGTH + 1)) == [
        "No more than 128 characters"
    ]


def test_join_form_uses_current_policy_for_validation_and_browser_hints(app, session):
    _set_setting(session, "password_min_length", "25")
    payload = {
        "username": "validuser",
        "email": "user@example.com",
        "password": "a sufficiently long",
        "confirm_password": "a sufficiently long",
        "code": "ABCDEF",
    }

    with app.test_request_context(method="POST", data=payload):
        form = JoinForm()

        assert not form.validate()
        assert form.password.errors == ["At least 25 characters"]
        assert form.password.render_kw["minlength"] == 25
        assert form.confirm_password.render_kw["maxlength"] == MAX_PASSWORD_LENGTH


def test_general_settings_saves_password_policy_atomically(admin_client, session):
    response = admin_client.post(
        "/settings/general",
        headers={"HX-Request": "true"},
        data={
            "server_name": "Test",
            "wizard_acl_enabled": "true",
            "expiry_action": "delete",
            "cinema_posters_source": "",
            "password_min_length": "18",
            "password_require_uppercase": "1",
            "password_require_symbol": "1",
        },
    )

    assert response.status_code == 200
    assert Settings.query.filter_by(key="password_min_length").one().value == "18"
    assert (
        Settings.query.filter_by(key="password_require_uppercase").one().value == "true"
    )
    assert (
        Settings.query.filter_by(key="password_require_lowercase").one().value
        == "false"
    )
    assert Settings.query.filter_by(key="password_require_symbol").one().value == "true"


def test_generated_password_satisfies_every_enabled_requirement(session):
    for key, value in {
        "password_min_length": "24",
        "password_require_uppercase": "true",
        "password_require_lowercase": "true",
        "password_require_digit": "true",
        "password_require_symbol": "true",
    }.items():
        session.add(Settings(key=key, value=value))
    session.commit()

    policy = get_password_policy()
    generated = policy.generate_password()

    assert len(generated) >= 24
    assert policy.validate(generated) == []
