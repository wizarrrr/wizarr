from flask_wtf import FlaskForm
from flask_wtf.file import FileAllowed, FileField, FileRequired
from wtforms import BooleanField, HiddenField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Optional

from app.services.media.service import server_type_choices


class WizardStepForm(FlaskForm):
    server_type = SelectField(
        "Server Type",
        choices=[],  # filled in __init__
        validators=[DataRequired()],
    )

    category = SelectField(
        "Category",
        choices=[
            ("pre_invite", "Before Invite Acceptance"),
            ("post_invite", "After Invite Acceptance"),
        ],
        default="post_invite",
        validators=[DataRequired()],
    )

    position = HiddenField("Position", default="0")

    title = StringField("Title", validators=[Optional()])

    markdown = TextAreaField("Markdown", validators=[DataRequired()])

    # Require explicit user interaction before enabling Next
    require_interaction = BooleanField(
        "Require User Interaction",
        default=False,
        description="Block the user continuing, until they click a button or link in this step.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # From the client registry, so every server type gets wizard steps.
        # When editing, keep the step's stored type even if it has no client.
        current = getattr(kwargs.get("obj"), "server_type", None)
        self.server_type.choices = server_type_choices(current)


class WizardPresetForm(FlaskForm):
    """Form for creating wizard steps from presets."""

    server_type = SelectField(
        "Server Type",
        choices=[],  # filled in __init__
        validators=[DataRequired()],
    )

    category = SelectField(
        "Category",
        choices=[
            ("pre_invite", "Before Invite Acceptance"),
            ("post_invite", "After Invite Acceptance"),
        ],
        default="post_invite",
        validators=[DataRequired()],
    )

    preset_id = SelectField(
        "Preset",
        choices=[],  # Will be populated dynamically
        validators=[DataRequired()],
    )

    # Variables for preset templates
    discord_id = StringField("Discord Server ID", validators=[Optional()])
    overseerr_url = StringField("Seerr/Ombi URL", validators=[Optional()])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.server_type.choices = server_type_choices()


class WizardBundleForm(FlaskForm):
    """Simple form to create / edit a WizardBundle."""

    name = StringField("Name", validators=[DataRequired()])
    description = StringField("Description", validators=[Optional()])
    # "Public guide": the switch sends "1" when it is on and nothing when off.
    is_public = BooleanField("Public guide", default=False)
    # optional: Steps selection handled in separate UI; keep form minimal


class SimpleWizardStepForm(FlaskForm):
    """Minimal form for bundle-only steps (no server_type, no requires)."""

    category = SelectField(
        "Category",
        choices=[
            ("pre_invite", "Before Invite Acceptance"),
            ("post_invite", "After Invite Acceptance"),
        ],
        default="post_invite",
        validators=[DataRequired()],
    )

    title = StringField("Title", validators=[Optional()])
    markdown = TextAreaField("Markdown", validators=[DataRequired()])

    # Allow interaction requirement for custom/bundle steps as well
    require_interaction = BooleanField(
        "Require User Interaction",
        default=False,
        description="Block the user continuing, until they click a button or link in this step.",
    )


class WizardImportForm(FlaskForm):
    """Form for importing wizard steps or bundles from JSON files."""

    file = FileField(
        "JSON File",
        validators=[
            FileRequired("Please select a JSON file to import."),
            FileAllowed(["json"], "Only JSON files are allowed."),
        ],
    )

    replace_existing = BooleanField(
        "Replace Existing",
        default=False,
        description="Check to replace existing data, leave unchecked to merge with existing.",
    )
