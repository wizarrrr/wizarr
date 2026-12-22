from flask_wtf import FlaskForm
from wtforms import BooleanField, IntegerField, SelectField, StringField
from wtforms.validators import DataRequired, NumberRange, Optional

from app.services.password_policy import (
    DEFAULT_MIN_PASSWORD_LENGTH,
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
)


class GeneralSettingsForm(FlaskForm):
    server_name = StringField("Display Name", validators=[DataRequired()])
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
    password_min_length = IntegerField(
        "Minimum Password Length",
        default=DEFAULT_MIN_PASSWORD_LENGTH,
        validators=[
            DataRequired(),
            NumberRange(
                min=MIN_PASSWORD_LENGTH,
                max=MAX_PASSWORD_LENGTH,
                message=(
                    f"Choose a minimum between {MIN_PASSWORD_LENGTH} "
                    f"and {MAX_PASSWORD_LENGTH} characters."
                ),
            ),
        ],
    )
    password_require_uppercase = BooleanField(
        "Require an uppercase letter", validators=[Optional()]
    )
    password_require_lowercase = BooleanField(
        "Require a lowercase letter", validators=[Optional()]
    )
    password_require_digit = BooleanField("Require a number", validators=[Optional()])
    password_require_symbol = BooleanField("Require a symbol", validators=[Optional()])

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
