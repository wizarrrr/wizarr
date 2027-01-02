from flask_wtf import FlaskForm
from wtforms import PasswordField, StringField
from wtforms.validators import (
    DataRequired,
    Email,
    EqualTo,
    Length,
    Optional,
    Regexp,
    ValidationError,
)

from app.forms.validators import (
    USERNAME_ALLOWED_CHARS_MESSAGE,
    USERNAME_LENGTH_MESSAGE,
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
    USERNAME_PATTERN,
    strip_filter,
)
from app.services.password_rules import CHARACTERS_PATTERN, is_complete, special_message


class PasswordCharacters(Regexp):
    """The characters of the password, with a special one when a server needs it."""

    def __call__(self, form, field, message=None):
        if form.password_needs_special and not is_complete(field.data or ""):
            raise ValidationError(special_message())
        return super().__call__(form, field, message)


class JoinForm(FlaskForm):
    # app.services.join_email sets it for the servers of the invitation.
    password_needs_special = False

    username = StringField(
        "Username",
        filters=[strip_filter],
        validators=[
            DataRequired(),
            Length(
                min=USERNAME_MIN_LENGTH,
                max=USERNAME_MAX_LENGTH,
                message=USERNAME_LENGTH_MESSAGE,
            ),
            Regexp(USERNAME_PATTERN, message=USERNAME_ALLOWED_CHARS_MESSAGE),
        ],
    )
    email = StringField(
        "Email",
        filters=[strip_filter],
        validators=[DataRequired(), Email()],
    )
    password = PasswordField(
        "Password",
        validators=[
            DataRequired(),
            Length(min=8, message="Password must be at least 8 characters."),
            PasswordCharacters(
                CHARACTERS_PATTERN,
                message="Password must contain at least one uppercase letter, one lowercase letter, and one number.",
            ),
        ],
    )
    confirm_password = PasswordField(
        "Confirm password",
        validators=[
            DataRequired(),
            EqualTo("password", message="Passwords must match."),
        ],
    )
    code = StringField(
        "Invite Code",
        filters=[strip_filter],
        validators=[DataRequired(), Length(min=6, max=10)],
        render_kw={"minlength": 6, "maxlength": 10},
    )


# app.services.join_email picks the form for the setting of the admin.


class JoinFormOptionalEmail(JoinForm):
    email = StringField(
        "Email",
        filters=[strip_filter],
        validators=[Optional(), Email()],
    )


class JoinFormWithoutEmail(JoinForm):
    # No field: a value that the browser sends anyway is not read.
    email = None
