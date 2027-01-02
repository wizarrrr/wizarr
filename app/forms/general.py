import ipaddress
import re

from flask import current_app
from flask_babel import gettext as _
from flask_babel import lazy_gettext as _l
from flask_wtf import FlaskForm
from wtforms import (
    BooleanField,
    Field,
    IntegerField,
    PasswordField,
    SelectField,
    StringField,
)
from wtforms.validators import (
    DataRequired,
    Email,
    NumberRange,
    Optional,
    ValidationError,
)

from app.forms.validators import strip_filter
from app.services import email as guest_email
from app.services import outbound
from app.services.invite_defaults import (
    START_MAX_PEOPLE,
    parse_default_max_people,
    parse_duration,
)
from app.services.invite_page import WELCOME_MAX_LENGTH, parse_welcome_message
from app.services.public_url import parse_public_url


def _valid_public_url(_form: FlaskForm, field: Field) -> None:
    """Reject an address that links can't start with."""
    if not field.data:
        return
    try:
        field.data = parse_public_url(field.data)
    except ValueError as error:
        raise ValidationError(str(error)) from None


def _valid_welcome_message(_form: FlaskForm, field: Field) -> None:
    if len(field.data or "") > WELCOME_MAX_LENGTH:
        raise ValidationError(
            _(
                "%(field)s: use a text of %(max)d characters or fewer.",
                field=_("Welcome message"),
                max=WELCOME_MAX_LENGTH,
            )
        )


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
    welcome_message = StringField(
        "Welcome message",
        filters=[parse_welcome_message],
        validators=[_valid_welcome_message],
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


def _bare_host(value):
    """Remove outer spaces, and the brackets of an IPv6 address."""
    return value.strip().strip("[]") if isinstance(value, str) else value


def _valid_mail_host(form, field):  # noqa: ARG001 - WTForms signature
    host = field.data
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[\w.-]+", host):
            raise ValidationError(
                _("Enter only a host name or an IP address, without a port.")
            ) from None
    if problem := outbound.host_error(host):
        raise ValidationError(problem)


class MailingSettingsForm(FlaskForm):
    smtp_enabled = BooleanField(_l("Send emails to guests"), validators=[Optional()])
    smtp_host = StringField(
        _l("SMTP Host"),
        filters=[_bare_host],
        validators=[Optional(), _valid_mail_host],
    )
    smtp_port = IntegerField(
        _l("SMTP Port"),
        validators=[Optional(), NumberRange(min=1, max=65535)],
        default=587,
    )
    smtp_username = StringField(
        _l("SMTP Username"), filters=[strip_filter], validators=[Optional()]
    )
    smtp_password = PasswordField(_l("SMTP Password"), validators=[Optional()])
    smtp_remove_password = BooleanField(validators=[Optional()])
    smtp_from_address = StringField(
        _l("Sender Email Address"),
        filters=[strip_filter],
        validators=[Optional(), Email(allow_smtputf8=False)],
    )
    smtp_from_name = StringField(_l("Sender Name"), validators=[Optional()])
    smtp_use_tls = BooleanField(
        _l("Use STARTTLS"), default=True, validators=[Optional()]
    )
    smtp_use_ssl = BooleanField(_l("Use SSL/TLS"), validators=[Optional()])
    smtp_verify_cert = BooleanField(default=True, validators=[Optional()])
    smtp_language = SelectField(
        _l("Email Language"),
        choices=[],
        default="en",
        validators=[DataRequired()],
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.smtp_language.choices = list(current_app.config["LANGUAGES"].items())

    def validate(self, extra_validators=None):  # type: ignore[override]
        is_valid = super().validate(extra_validators=extra_validators)
        server_is_valid = not (self.smtp_host.errors or self.smtp_port.errors)
        if server_is_valid and guest_email.needs_password_again(self.data):
            self.smtp_password.errors.append(
                _("The mail server changed. Type the password again.")
            )
            is_valid = False

        if not self.smtp_enabled.data:
            return is_valid

        required_fields = {
            "smtp_host": self.smtp_host,
            "smtp_port": self.smtp_port,
            "smtp_from_address": self.smtp_from_address,
        }
        for field in required_fields.values():
            if not field.data:
                field.errors.append(
                    _("This field is required when SMTP emails are enabled.")
                )
                is_valid = False

        if self.smtp_use_tls.data and self.smtp_use_ssl.data:
            self.smtp_use_ssl.errors.append(
                _("Choose either STARTTLS or SSL/TLS, not both.")
            )
            is_valid = False

        return is_valid
