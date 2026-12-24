"""Access rules for the public wizard pages."""

from dataclasses import dataclass

from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models import MediaServer, Settings, WizardBundle, WizardBundleStep, WizardStep

# The order of the steps of a bundle: first the steps before the invitation.
_BUNDLE_PHASES = (("pre_invite", "pre"), ("post_invite", "post"))


@dataclass(frozen=True)
class WizardGuide:
    """A link to the wizard steps of one server type."""

    server_name: str
    server_type: str


def wizard_acl_enabled() -> bool:
    """Return True if the "Protect Wizard Access" setting is on.

    The setting is on by default. Then only admins and invited users can
    open the wizard steps (#611).
    """
    row = Settings.query.filter_by(key="wizard_acl_enabled").first()
    if row is None or row.value is None:
        return True
    return str(row.value).lower() != "false"


def public_wizard_guides() -> list[WizardGuide]:
    """Return one wizard guide for each server type, if the wizard is public.

    When "Protect Wizard Access" is on, the wizard steps are only for
    invited users. Then this function returns no guides.
    """
    if wizard_acl_enabled():
        return []

    guides: dict[str, WizardGuide] = {}
    for server in MediaServer.query.order_by(MediaServer.id).all():
        guides.setdefault(
            server.server_type,
            WizardGuide(server.name or server.server_type, server.server_type),
        )
    return list(guides.values())


# The largest ID that the database can store (a signed 64-bit integer).
_MAX_ID = 2**63 - 1


def get_bundle(bundle_id: int) -> WizardBundle | None:
    """Return the bundle with this ID, or None.

    The ID comes from the URL. An ID that the database cannot store is an
    ID that does not exist: without this check, the query stops with an
    integer overflow (a 500).
    """
    if not 0 < bundle_id <= _MAX_ID:
        return None
    return db.session.get(WizardBundle, bundle_id)


def bundle_steps(bundle_id: int) -> tuple[list[WizardStep], list[str]]:
    """Return the steps of a bundle and the phase ("pre" or "post") of each.

    The steps before the invitation come first. A row without its step and
    a bundle that does not exist give no steps.
    """
    if get_bundle(bundle_id) is None:
        return [], []
    rows = (
        WizardBundleStep.query.filter_by(bundle_id=bundle_id)
        .options(joinedload(WizardBundleStep.step))  # type: ignore[arg-type]
        .order_by(WizardBundleStep.position)
        .all()
    )
    steps: list[WizardStep] = []
    phases: list[str] = []
    for category, phase in _BUNDLE_PHASES:
        found = [row.step for row in rows if row.step and row.step.category == category]
        steps.extend(found)
        phases.extend([phase] * len(found))
    return steps, phases


def public_bundle_steps(
    bundle_id: int, *, for_admin: bool = False
) -> tuple[list[WizardStep], list[str]] | None:
    """Return the steps of a bundle that is a public guide now, or None.

    A bundle is a public guide when its "Public guide" switch is on and
    "Protect Wizard Access" is off: the rule of public_wizard_guides. A
    private bundle, a bundle without steps and an ID that does not exist
    all give None, so that the caller cannot tell them apart (#1579,
    GHSA-q8qw-8jxw-4h7v). ``for_admin`` skips only the check of the setting.
    """
    if not for_admin and wizard_acl_enabled():
        return None
    bundle = get_bundle(bundle_id)
    if bundle is None or not bundle.is_public:
        return None
    steps, phases = bundle_steps(bundle_id)
    return (steps, phases) if steps else None


def public_wizard_bundles() -> list[WizardBundle]:
    """Return the bundles that are public guides now, for the help page.

    These are not in public_wizard_guides: that function also gives the
    server types that step() opens, and "custom" must not be one of them.
    """
    if wizard_acl_enabled():
        return []
    bundles = (
        WizardBundle.query.filter(WizardBundle.is_public.is_(True))
        .order_by(WizardBundle.id)
        .all()
    )
    return [bundle for bundle in bundles if bundle_steps(bundle.id)[0]]
