"""Shared password policy for passwords managed by Wizarr."""

from __future__ import annotations

import secrets
import string
from dataclasses import dataclass
from typing import Final, Literal, TypedDict

from flask_babel import gettext as _

from app.models import Settings

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
DEFAULT_MIN_PASSWORD_LENGTH = 15


class PasswordSettings(TypedDict):
    password_min_length: int
    password_require_uppercase: bool
    password_require_lowercase: bool
    password_require_digit: bool
    password_require_symbol: bool


DEFAULT_PASSWORD_SETTINGS: Final[PasswordSettings] = {
    "password_min_length": DEFAULT_MIN_PASSWORD_LENGTH,
    "password_require_uppercase": False,
    "password_require_lowercase": False,
    "password_require_digit": False,
    "password_require_symbol": False,
}

_SYMBOLS = "!@#$%^&*()-_=+[]{}:,.?"
_BooleanPasswordSetting = Literal[
    "password_require_uppercase",
    "password_require_lowercase",
    "password_require_digit",
    "password_require_symbol",
]


@dataclass(frozen=True)
class PasswordPolicy:
    min_length: int = DEFAULT_MIN_PASSWORD_LENGTH
    max_length: int = MAX_PASSWORD_LENGTH
    require_uppercase: bool = False
    require_lowercase: bool = False
    require_digit: bool = False
    require_symbol: bool = False

    def validate(self, password: str) -> list[str]:
        """Return policy violations for a password, without normalizing it."""
        errors = []
        if len(password) < self.min_length:
            errors.append(_("At least %(min)d characters", min=self.min_length))
        if len(password) > self.max_length:
            errors.append(_("No more than %(max)d characters", max=self.max_length))
        if self.require_uppercase and not any(char.isupper() for char in password):
            errors.append(_("At least one uppercase letter"))
        if self.require_lowercase and not any(char.islower() for char in password):
            errors.append(_("At least one lowercase letter"))
        if self.require_digit and not any(char.isdigit() for char in password):
            errors.append(_("At least one number"))
        if self.require_symbol and not any(char in _SYMBOLS for char in password):
            errors.append(_("At least one symbol"))
        return errors

    @property
    def help_text(self) -> list[str]:
        requirements = [
            _("At least %(min)d characters", min=self.min_length),
            _("No more than %(max)d characters", max=self.max_length),
        ]
        if self.require_uppercase:
            requirements.append(_("At least one uppercase letter"))
        if self.require_lowercase:
            requirements.append(_("At least one lowercase letter"))
        if self.require_digit:
            requirements.append(_("At least one number"))
        if self.require_symbol:
            requirements.append(_("At least one symbol"))
        return requirements

    def generate_password(self) -> str:
        """Generate a password satisfying this policy using cryptographic randomness."""
        length = max(16, self.min_length)
        if length > self.max_length:
            raise ValueError(
                "Password policy cannot generate a password within its limits."
            )

        required_sets = []
        if self.require_uppercase:
            required_sets.append(string.ascii_uppercase)
        if self.require_lowercase:
            required_sets.append(string.ascii_lowercase)
        if self.require_digit:
            required_sets.append(string.digits)
        if self.require_symbol:
            required_sets.append(_SYMBOLS)

        alphabet = string.ascii_letters + string.digits + _SYMBOLS
        password = [secrets.choice(characters) for characters in required_sets]
        password.extend(secrets.choice(alphabet) for _ in range(length - len(password)))
        secrets.SystemRandom().shuffle(password)
        return "".join(password)


def _read_boolean(value: str | None, key: _BooleanPasswordSetting) -> bool:
    if value is None:
        return DEFAULT_PASSWORD_SETTINGS[key]
    normalized = value.strip().lower()
    if normalized not in {"true", "false"}:
        raise ValueError(f"Invalid boolean value for password policy setting {key}.")
    return normalized == "true"


def get_password_policy() -> PasswordPolicy:
    """Load the current policy directly from Settings so changes apply immediately."""
    settings = {
        setting.key: setting.value
        for setting in Settings.query.filter(
            Settings.key.in_(DEFAULT_PASSWORD_SETTINGS)
        ).all()
    }

    try:
        min_length = int(
            settings.get("password_min_length")
            or DEFAULT_PASSWORD_SETTINGS["password_min_length"]
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid minimum password length setting.") from exc

    if not MIN_PASSWORD_LENGTH <= min_length <= MAX_PASSWORD_LENGTH:
        raise ValueError(
            "Minimum password length setting is outside the allowed range."
        )

    return PasswordPolicy(
        min_length=min_length,
        require_uppercase=_read_boolean(
            settings.get("password_require_uppercase"), "password_require_uppercase"
        ),
        require_lowercase=_read_boolean(
            settings.get("password_require_lowercase"), "password_require_lowercase"
        ),
        require_digit=_read_boolean(
            settings.get("password_require_digit"), "password_require_digit"
        ),
        require_symbol=_read_boolean(
            settings.get("password_require_symbol"), "password_require_symbol"
        ),
    )


def validate_password(password: str) -> list[str]:
    """Validate a password against the currently configured policy."""
    return get_password_policy().validate(password)


class PasswordPolicyValidator:
    """WTForms validator backed by the policy currently stored in Settings."""

    def __call__(self, _form, field) -> None:
        del _form
        password = field.data or ""
        errors = validate_password(password)
        if errors:
            field.errors.extend(errors)


def configure_password_field(field) -> None:
    """Set browser hints from the policy; server-side validation remains required."""
    policy = get_password_policy()
    render_kw = dict(field.render_kw or {})
    render_kw.update({"minlength": policy.min_length, "maxlength": policy.max_length})
    field.render_kw = render_kw
