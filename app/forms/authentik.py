from urllib.parse import urlsplit

from flask_babel import gettext as _
from flask_wtf import FlaskForm
from wtforms import BooleanField, Field, PasswordField, StringField
from wtforms.validators import DataRequired, Optional, Regexp, ValidationError

from app.forms.validators import strip_filter


def _web_address(_form: FlaskForm, field: Field) -> None:
    parts = urlsplit(field.data or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValidationError(_("Enter an address that starts with https://."))
    if parts.query or parts.fragment or parts.username:
        raise ValidationError(_("Enter only the address, without other parts."))


class AuthentikSettingsForm(FlaskForm):
    """Settings > Authentik."""

    enabled = BooleanField(default=False, validators=[Optional()])
    base_url = StringField(
        filters=[strip_filter],
        validators=[DataRequired(), _web_address],
        render_kw={"placeholder": "https://auth.example.com"},
    )
    api_token = PasswordField(validators=[Optional()])
    enrollment_flow = StringField(
        filters=[strip_filter],
        validators=[DataRequired(), Regexp(r"^[-a-zA-Z0-9_]+$")],
        render_kw={"placeholder": "wizarr-enrollment"},
    )
