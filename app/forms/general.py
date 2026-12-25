from flask_wtf import FlaskForm
from wtforms import BooleanField, Field, SelectField, StringField
from wtforms.validators import DataRequired, Optional, ValidationError

from app.forms.validators import strip_filter
from app.services.invite_defaults import (
    START_MAX_PEOPLE,
    parse_default_max_people,
    parse_duration,
)
from app.services.public_url import parse_public_url


def _valid_public_url(_form: FlaskForm, field: Field) -> None:
    """Reject an address that links can't start with."""
    if not field.data:
        return
    try:
        field.data = parse_public_url(field.data)
    except ValueError as error:
        raise ValidationError(str(error)) from None


def _valid_duration(_form: FlaskForm, field: Field) -> None:
    try:
        field.data = parse_duration(field.data)
    except ValueError as error:
        raise ValidationError(str(error)) from None


def _valid_max_people(form: FlaskForm, field: Field) -> None:
    """The number counts only when the default is a number of people."""
    if form["invite_default_people"].data != "number":
        return
    try:
        field.data = parse_default_max_people(field.data)
    except ValueError as error:
        raise ValidationError(str(error)) from None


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
    # The create-invite sheet starts with these (app/services/invite_defaults.py).
    invite_default_expires = SelectField(
        "Expiration",
        choices=[
            ("day", "1 day"),
            ("week", "1 week"),
            ("month", "1 month"),
            ("never", "Never"),
        ],
        default="day",
        validators=[DataRequired()],
    )
    invite_default_duration = StringField(
        "Duration", default="", validators=[_valid_duration]
    )
    invite_default_people = SelectField(
        "Who can use the link",
        choices=[
            ("one", "One person"),
            ("number", "A number of people"),
            ("unlimited", "Unlimited"),
        ],
        default="one",
        validators=[DataRequired()],
    )
    invite_default_max_people = StringField(
        "Number of people",
        default=START_MAX_PEOPLE,
        validators=[_valid_max_people],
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
