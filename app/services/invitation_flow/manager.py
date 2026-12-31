"""
Simple invitation flow manager that integrates with existing routes.
"""

import logging
from typing import Any

from flask import session, url_for
from flask_babel import gettext as _
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from app.models import Invitation, MediaServer, WizardBundleStep
from app.services import browser_id
from app.services.invite_code_manager import InviteCodeManager
from app.services.invites import (
    Guest,
    claim_invitation,
    is_invite_valid,
    name_taken_message,
    needs_plex_sign_in,
    release_invitation,
    unused_servers,
)
from app.services.server_name_resolver import resolve_invitation_server_name

from .results import InvitationResult, ProcessingStatus
from .workflows import FormBasedWorkflow, WorkflowFactory


class InvitationFlowManager:
    """
    Simple manager that can be used as a drop-in replacement for existing invitation processing.

    Usage:
        manager = InvitationFlowManager()
        result = manager.process_invitation_display(code)
        return result.to_flask_response()
    """

    def __init__(self):
        self.logger = logging.getLogger(__name__)

    def process_invitation_display(self, code: str) -> InvitationResult:
        """
        Process invitation display (GET /j/<code>).

        Drop-in replacement for existing invitation display logic.

        This method implements join page access control (Requirements 7.1-7.6):
        - Stores invite code in session
        - Checks for pre-invite wizard steps
        - Redirects to /pre-wizard if pre-invite steps exist and not completed
        - Allows access to join page if pre-wizard complete or no pre-invite steps
        """
        try:
            # Store invite code in session (Requirement 7.1)
            # Only store if we're in a request context
            import contextlib

            with contextlib.suppress(RuntimeError):
                # Not in request context (e.g., during testing without app context)
                InviteCodeManager.store_invite_code(code)

            # Validate invitation (reuse existing logic)
            valid, message = is_invite_valid(code)
            if not valid:
                return InvitationResult(
                    status=ProcessingStatus.INVALID_INVITATION,
                    message=message,
                    successful_servers=[],
                    failed_servers=[],
                    template_data={
                        "template_name": "invalid-invite.html",
                        "error": message,
                    },
                )

            # Get invitation and servers
            invitation = Invitation.query.filter(
                func.lower(Invitation.code) == code.lower()
            ).first()

            if not invitation:
                return InvitationResult(
                    status=ProcessingStatus.INVALID_INVITATION,
                    message="Invitation not found",
                    successful_servers=[],
                    failed_servers=[],
                    template_data={
                        "template_name": "invalid-invite.html",
                        "error": "Invitation not found",
                    },
                )

            if invitation.max_people:
                # Before the join: the place belongs to this browser.
                browser_id.keep()

            # Track bundle selection in session for downstream routes
            bundle_id = getattr(invitation, "wizard_bundle_id", None)
            if bundle_id:
                session["wizard_bundle_id"] = bundle_id
            else:
                session.pop("wizard_bundle_id", None)

            servers = self._get_invitation_servers(invitation)

            # Check for pre-invite wizard steps (Requirements 7.2-7.6)
            pre_steps_exist, bundle_redirect = self._check_pre_invite_steps_exist(
                invitation, servers
            )

            # Check if pre-wizard is complete (only if in request context)
            try:
                pre_wizard_complete = InviteCodeManager.is_pre_wizard_complete()
            except RuntimeError:
                # Not in request context - assume not complete
                pre_wizard_complete = False

            # If pre-invite steps exist and not completed, redirect to pre-wizard
            if pre_steps_exist and not pre_wizard_complete:
                redirect_url = (
                    bundle_redirect
                    if bundle_redirect is not None
                    else url_for("wizard.pre_wizard")
                )
                return InvitationResult(
                    status=ProcessingStatus.REDIRECT_REQUIRED,
                    message="Pre-wizard steps required",
                    successful_servers=[],
                    failed_servers=[],
                    redirect_url=redirect_url,
                    session_data={
                        "invitation_in_progress": True,
                        "wizard_bundle_id": bundle_id if bundle_id else None,
                    },
                )

            authentik_result = self._authentik_step(invitation, servers)
            if authentik_result is not None:
                return authentik_result

            # Create appropriate workflow and show initial template
            # (Requirements 7.4, 7.5: Allow access if pre-wizard complete or no pre-invite steps)
            workflow = WorkflowFactory.create_workflow(servers)
            result = workflow.show_initial_form(invitation, servers)
            if bundle_id:
                session_data = result.session_data or {}
                session_data["wizard_bundle_id"] = bundle_id
                result.session_data = session_data
            else:
                session_data = result.session_data or {}
                session_data["wizard_bundle_id"] = None
                result.session_data = session_data
            return result

        except Exception as e:
            self.logger.error(f"Error displaying invitation {code}: {e}")
            return self._create_error_result(str(e))

    def name_before_steps(self, code: str) -> str | None:
        """The name on the invite page, when /j/<code> redirects to the steps.

        None for a refused code, and when the invite page itself opens. This
        only reads: no session, no cookie, no place of the invitation.
        """
        steps_done = (
            InviteCodeManager.get_invite_code() == code
            and InviteCodeManager.is_pre_wizard_complete()
        )
        if steps_done or not is_invite_valid(code)[0]:
            return None
        invitation = InviteCodeManager.validate_invite_code(code)[1]
        if invitation is None:
            return None
        servers = self._get_invitation_servers(invitation)
        if not self._check_pre_invite_steps_exist(invitation, servers)[0]:
            return None
        return resolve_invitation_server_name(servers)

    def process_invitation_submission(
        self, form_data: dict[str, Any]
    ) -> InvitationResult:
        """
        Process invitation form submission (POST).

        Drop-in replacement for existing invitation processing logic.
        """
        try:
            code = form_data.get("code")
            if not code:
                return self._create_error_result("Missing invitation code")

            # Validate invitation
            valid, message = is_invite_valid(code)
            if not valid:
                return self._create_error_result(
                    message, ProcessingStatus.INVALID_INVITATION
                )

            # Get invitation and servers
            invitation = Invitation.query.filter(
                func.lower(Invitation.code) == code.lower()
            ).first()

            if not invitation:
                return self._create_error_result(
                    "Invitation not found", ProcessingStatus.INVALID_INVITATION
                )

            servers = self._get_invitation_servers(invitation)
            server_ids = [server.id for server in servers]

            authentik_result = self._authentik_step(invitation, servers)
            if authentik_result is not None:
                return authentik_result

            if needs_plex_sign_in(invitation):
                return WorkflowFactory.create_workflow(servers).show_initial_form(
                    invitation, servers
                )

            # Only one redemption of a limited invitation may make accounts.
            guest = Guest.of(form_data.get("username"), form_data.get("email"))
            claim = claim_invitation(invitation, server_ids, guest)
            if claim is None:
                name_taken = name_taken_message(invitation, guest)
                workflow = WorkflowFactory.create_workflow(servers)
                if name_taken and isinstance(workflow, FormBasedWorkflow):
                    # The guest can correct the name in the form.
                    return workflow._create_auth_error_result(
                        invitation, servers, name_taken
                    )
                return self._create_error_result(
                    name_taken
                    or _("This invitation is being used right now. Try again later.")
                )
            try:
                # The workflow follows all servers of the invitation. Accounts
                # are made only on the servers that no redemption used yet.
                workflow = WorkflowFactory.create_workflow(servers)
                remaining = unused_servers(invitation, servers)
                if not remaining:
                    return self._create_error_result(
                        _("This invitation has already been used.")
                    )
                return workflow.process_submission(invitation, remaining, form_data)
            finally:
                release_invitation(invitation, server_ids, claim)

        except Exception as e:
            self.logger.error(f"Error processing invitation submission: {e}")
            return self._create_error_result(str(e))

    def _authentik_step(
        self,
        invitation: Invitation,
        servers: list[MediaServer],
        error: str | None = None,
    ) -> InvitationResult | None:
        """The page before the invite page, or None when the guest is past it."""
        from app.services.authentik import enrollment
        from app.services.authentik.client import AuthentikError

        if not enrollment.is_required(invitation):
            return None
        try:
            if enrollment.is_done(invitation):
                return None
        except AuthentikError as e:
            # The guest gets a general text, the admin the reason in the log.
            self.logger.error("Authentik step of invitation: %s", e)
            error = _("The sign-in service does not answer. Try again later.")
        return InvitationResult(
            status=ProcessingStatus.AUTHENTICATION_REQUIRED,
            message="Authentik account required",
            successful_servers=[],
            failed_servers=[],
            template_data={
                "template_name": "invite-authentik.html",
                "code": invitation.code,
                "server_name": resolve_invitation_server_name(servers),
                "error": error,
            },
            session_data={"invitation_in_progress": True},
        )

    def needs_authentik(self, invitation: Invitation) -> bool:
        servers = self._get_invitation_servers(invitation)
        return self._authentik_step(invitation, servers) is not None

    def start_authentik(self, code: str) -> InvitationResult:
        """Send the guest to Authentik with a single-use invitation."""
        from app.services.authentik import enrollment
        from app.services.authentik.client import AuthentikError

        valid, message = is_invite_valid(code)
        if not valid:
            return self._create_error_result(
                message, ProcessingStatus.INVALID_INVITATION
            )
        invitation = Invitation.query.filter(
            func.lower(Invitation.code) == code.lower()
        ).first()
        servers = self._get_invitation_servers(invitation)
        back = InvitationResult(
            status=ProcessingStatus.REDIRECT_REQUIRED,
            message="Back to the invitation",
            successful_servers=[],
            failed_servers=[],
            redirect_url=url_for("public.invite", code=code),
        )
        # The steps before the invite page come first, also without the button.
        if (
            self._check_pre_invite_steps_exist(invitation, servers)[0]
            and not InviteCodeManager.is_pre_wizard_complete()
        ):
            return back
        if self._authentik_step(invitation, servers) is None:
            return back
        # A late request of a page that was open before can put the code of
        # another invitation back in the session. This is the one to return to.
        InviteCodeManager.store_invite_code(code)
        try:
            back.redirect_url = enrollment.start(invitation)
        except enrollment.NoPlaceLeft:
            return self._create_error_result(
                _("This invitation has already been used.")
            )
        except enrollment.InProgress:
            error = _("This invitation is being used right now. Try again later.")
        except AuthentikError as e:
            self.logger.error("Cannot make an Authentik invitation: %s", e)
            error = _("The sign-in service does not answer. Try again later.")
        else:
            return back
        return self._authentik_step(invitation, servers, error) or back

    def _get_invitation_servers(self, invitation: Invitation) -> list[MediaServer]:
        """Get servers associated with invitation (same logic as existing system)."""
        servers = []

        # Check new many-to-many relationship first
        if hasattr(invitation, "servers") and invitation.servers:
            try:
                # Cast to Any to work around type checking issues with SQLAlchemy relationships
                from typing import Any, cast

                servers_iter = cast(Any, invitation.servers)
                servers = list(servers_iter)
            except (TypeError, AttributeError):
                # Fallback if servers is not iterable
                servers = []

        # Fallback to legacy single server relationship
        if not servers and hasattr(invitation, "server") and invitation.server:
            servers = [invitation.server]

        # Final fallback to first available server
        if not servers:
            default_server = MediaServer.query.first()
            if default_server:
                servers = [default_server]

        # Ensure Plex servers are first for mixed workflows
        plex_servers = [s for s in servers if s.server_type == "plex"]
        other_servers = [s for s in servers if s.server_type != "plex"]

        return plex_servers + other_servers  # type: ignore

    def _check_pre_invite_steps_exist(
        self, invitation: Invitation, servers: list[MediaServer]
    ) -> tuple[bool, str | None]:
        """Check if any pre-invite wizard steps exist for the given servers.

        Args:
            invitation: Invitation object (used for bundle override)
            servers: List of media servers associated with the invitation

        Returns:
            Tuple:
                - bool indicating if pre-invite steps exist
                - optional redirect URL (used for bundle overrides)
        """
        bundle_id = getattr(invitation, "wizard_bundle_id", None)
        if bundle_id:
            bundle_steps = (
                WizardBundleStep.query.options(joinedload(WizardBundleStep.step))  # type: ignore
                .filter(WizardBundleStep.bundle_id == bundle_id)
                .order_by(WizardBundleStep.position)
                .all()
            )
            has_pre_phase = any(
                assoc.step and assoc.step.category == "pre_invite"
                for assoc in bundle_steps
            )
            if has_pre_phase:
                return True, url_for("wizard.bundle_view", idx=0)
            return False, None

        if not servers:
            return False, None

        # Import here to avoid circular dependency
        from app.blueprints.wizard.routes import _settings, _steps

        # Check each server for pre-invite steps
        for server in servers:
            try:
                cfg = _settings()
                pre_steps = _steps(server.server_type, cfg, category="pre_invite")
                if pre_steps:
                    return True, None
            except Exception as e:
                self.logger.error(
                    f"Error checking pre-invite steps for {server.server_type}: {e}"
                )
                continue

        return False, None

    def _create_error_result(
        self, message: str, status: ProcessingStatus = ProcessingStatus.FAILURE
    ) -> InvitationResult:
        """Create generic error result."""
        return InvitationResult(
            status=status,
            message=message,
            successful_servers=[],
            failed_servers=[],
            template_data={"template_name": "invalid-invite.html", "error": message},
            session_data={"invitation_in_progress": True},
        )
