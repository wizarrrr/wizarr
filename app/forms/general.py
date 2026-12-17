from flask_babel import gettext as _
from flask_wtf import FlaskForm
from wtforms import BooleanField, Field, SelectField, StringField
from wtforms.validators import DataRequired, Optional, ValidationError

from app.forms.validators import strip_filter
from app.services.public_url import parse_public_url


def _valid_public_url(_form: FlaskForm, field: Field) -> None:
    """Reject an address that links can't start with."""
    if not field.data:
        return
    try:
        field.data = parse_public_url(field.data)
    except ValueError:
        raise ValidationError(
            _("Use an address like %(example)s.", example="https://join.example.com")
        ) from None


class GeneralSettingsForm(FlaskForm):
    server_name = StringField("Display Name", validators=[DataRequired()])
    public_url = StringField(
        "Public Address",
        filters=[strip_filter],
        validators=[_valid_public_url],
    )
    wizard_acl_enabled = BooleanField(
        "Protect Wizard Access", default=True, validators=[Optional()]
    )
    expiry_action = SelectField(
        "Expiry Action",
        choices=[
            ("delete", "Delete User"),
            ("disable", "Disable User (if supported)"),
        ],
        default="delete",
        validators=[DataRequired()],
    )
    cinema_posters_source = SelectField(
        "Join Page Posters",
        choices=[],
        default="",
        validators=[Optional()],
    )
    join_email = SelectField(
        "Email on the join form",
        choices=[
            ("required", "Required"),
            ("optional", "Optional"),
            ("hidden", "Hidden"),
        ],
        default="required",
        validators=[DataRequired()],
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from app.models import MediaServer

        self.cinema_posters_source.choices = [
            ("", "First server (default)"),
            ("invite", "The server the invite is for"),
        ] + [
            (str(server.id), server.name)
            for server in MediaServer.query.order_by(MediaServer.name).all()
        ]
