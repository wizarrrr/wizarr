"""Flask-RESTX API routes with OpenAPI documentation."""

import datetime
import hashlib
import logging
import traceback
from functools import wraps

from flask import Blueprint, request
from flask_login import current_user
from flask_restx import Resource, abort
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import api, db
from app.models import (
    AdminAccount,
    ApiKey,
    Invitation,
    Library,
    MediaServer,
    User,
    WebAuthnCredential,
)
from app.services.expiry import get_server_disable_capabilities
from app.services.invite_texts import invite_texts
from app.services.invites import create_invite, parse_max_people, places_used
from app.services.media.service import (
    delete_user,
    disable_user,
    enable_user,
    sync_users,
)
from app.services.plex_restrictions import form_fields_from_api
from app.services.server_name_resolver import get_display_name_info
from app.services.update_check import get_app_version

from .models import (
    activity_content_list_model,
    activity_stats_model,
    activity_user_list_model,
    admin_list_model,
    api_key_list_model,
    error_model,
    invitation_create_request,
    invitation_create_response,
    invitation_list_model,
    library_list_model,
    server_list_model,
    status_model,
    success_message_model,
    user_extend_request,
    user_extend_response,
    user_list_model,
    user_update_expiry_request,
    user_update_expiry_response,
    version_model,
)

# Create the Blueprint for the API
api_bp = Blueprint("api", __name__, url_prefix="/api")

# Initialize Flask-RESTX with the blueprint
api.init_app(api_bp)

# Set up logging
logger = logging.getLogger("wizarr.api")

# Create namespaces for organizing endpoints
status_ns = api.namespace("status", description="System status operations")
version_ns = api.namespace("version", description="App version information")
users_ns = api.namespace("users", description="User management operations")
invitations_ns = api.namespace(
    "invitations", description="Invitation management operations"
)
libraries_ns = api.namespace("libraries", description="Library information operations")
servers_ns = api.namespace("servers", description="Server information operations")
api_keys_ns = api.namespace("api-keys", description="API key management operations")
admins_ns = api.namespace("admins", description="Admin management operations")
activity_ns = api.namespace("activity", description="Playback activity statistics")


def require_api_key(f):
    """Decorator to require valid API key for endpoint access."""

    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_key = request.headers.get("X-API-Key")
        if not auth_key:
            logger.warning("API request without API key from %s", request.remote_addr)
            abort(401, error="Unauthorized")

        # Type assertion since we've already checked that auth_key exists
        assert isinstance(auth_key, str)

        # Hash the provided key to compare with stored hash
        key_hash = hashlib.sha256(auth_key.encode("utf-8")).hexdigest()
        api_key = ApiKey.query.filter_by(key_hash=key_hash, is_active=True).first()

        if not api_key:
            logger.warning(
                "API request with invalid API key from %s", request.remote_addr
            )
            abort(401, error="Unauthorized")

        # Update last used timestamp
        api_key.last_used_at = datetime.datetime.now(datetime.UTC)
        db.session.commit()

        logger.info(
            "API request authenticated with key '%s' from %s",
            api_key.name,
            request.remote_addr,
        )
        return f(*args, **kwargs)

    return decorated_function


def require_api_key_or_session(f):
    """Decorator to require either valid API key or authenticated session for endpoint access."""

    @wraps(f)
    def decorated_function(*args, **kwargs):
        # Check if user is authenticated via session (Flask-Login)
        if current_user.is_authenticated:
            logger.info(
                "API request authenticated via session from %s",
                request.remote_addr,
            )
            return f(*args, **kwargs)

        # Fall back to API key authentication
        auth_key = request.headers.get("X-API-Key")
        if not auth_key:
            logger.warning(
                "API request without API key or session from %s", request.remote_addr
            )
            abort(401, error="Unauthorized - API key or session required")

        # Type assertion since we've already checked that auth_key exists
        assert isinstance(auth_key, str)

        # Hash the provided key to compare with stored hash
        key_hash = hashlib.sha256(auth_key.encode("utf-8")).hexdigest()
        api_key = ApiKey.query.filter_by(key_hash=key_hash, is_active=True).first()

        if not api_key:
            logger.warning(
                "API request with invalid API key from %s", request.remote_addr
            )
            abort(401, error="Unauthorized")

        # Update last used timestamp
        api_key.last_used_at = datetime.datetime.now(datetime.UTC)
        db.session.commit()

        logger.info(
            "API request authenticated with key '%s' from %s",
            api_key.name,
            request.remote_addr,
        )
        return f(*args, **kwargs)

    return decorated_function


def _generate_invitation_url(code):
    """Generate the stable invitation path for the given code."""
    try:
        from flask import url_for

        return url_for("public.invite", code=code, _external=False)

    except Exception as e:
        logger.warning("Failed to generate invitation URL: %s", str(e))
        # Fallback to basic format
        return f"/j/{code}"


def _calculate_invitation_status(invitation):
    """Calculate the current status of an invitation based on its fields."""
    from datetime import UTC, datetime

    if invitation.used:
        return "used"

    # Check if invitation has expired
    if invitation.expires:
        # Handle timezone-aware/naive datetime comparison
        now = datetime.now(UTC)
        expires = invitation.expires

        # If expires is naive, assume it's UTC
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)

        if expires <= now:
            return "expired"

    # Otherwise it's pending
    return "pending"


@status_ns.route("")
class StatusResource(Resource):
    @api.doc("get_status", security="apikey")
    @api.marshal_with(status_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def get(self):
        """Get overall statistics about your Wizarr instance."""
        try:
            logger.info("API: Getting system status")

            # Get statistics
            from datetime import UTC, datetime

            total_users = User.query.count()
            total_invitations = Invitation.query.count()

            # Calculate pending invitations: not used and (no expiry or not expired yet)
            now = datetime.now(UTC)

            # Get all unused invitations to check their status properly
            all_invitations = Invitation.query.filter(Invitation.used.is_(False)).all()
            pending_invitations = 0
            expired_invitations = 0

            for invitation in all_invitations:
                if invitation.expires is None:
                    pending_invitations += 1
                else:
                    expires = invitation.expires
                    # Handle timezone-naive datetime
                    if expires.tzinfo is None:
                        expires = expires.replace(tzinfo=UTC)

                    if expires > now:
                        pending_invitations += 1
                    else:
                        expired_invitations += 1

            return {
                "users": total_users,
                "invites": total_invitations,
                "pending": pending_invitations,
                "expired": expired_invitations,
            }
        except Exception as e:
            logger.error("Error getting system status: %s", str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@version_ns.route("")
class VersionResource(Resource):
    @api.doc("get_version", security="apikey")
    @api.marshal_with(version_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @require_api_key
    def get(self):
        """Get the installed Wizarr version."""
        return {"version": get_app_version()}


@admins_ns.route("")
class AdminListResource(Resource):
    @api.doc(
        "list_admins",
        security="apikey",
        params={
            "username": "Filter by username (exact match)",
        },
    )
    @api.marshal_with(admin_list_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def get(self):
        """List all Wizarr admins. Supports filtering by username."""
        try:
            # Get query parameters
            username_filter = request.args.get("username")
            logger.info("API: Listing all admins (username=%s)", username_filter)

            # Optimized query: JOIN admins with passkey counts in single query
            query = (
                db.session.query(
                    AdminAccount.id,
                    AdminAccount.username,
                    AdminAccount.created_at,
                    func.count(WebAuthnCredential.id).label("passkey_count"),
                )
                .outerjoin(
                    WebAuthnCredential,
                    AdminAccount.id == WebAuthnCredential.admin_account_id,
                )
                .group_by(
                    AdminAccount.id, AdminAccount.username, AdminAccount.created_at
                )
                .order_by(AdminAccount.username)
            )

            # Apply username filter at database level if specified
            if username_filter:
                query = query.filter(AdminAccount.username == username_filter)

            results = query.all()

            # Format response
            admins_list = [
                {
                    "id": result.id,
                    "username": result.username,
                    "passkeys": result.passkey_count,
                    "created": result.created_at.isoformat()
                    if result.created_at
                    else None,
                }
                for result in results
            ]

            return {"admins": admins_list, "count": len(admins_list)}

        except Exception as e:
            logger.error("Error listing admins: %s", str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@users_ns.route("")
class UsersListResource(Resource):
    @api.doc(
        "list_users",
        security="apikey",
        params={
            "username": "Filter by username (exact match)",
            "email": "Filter by email address (exact match)",
        },
    )
    @api.marshal_with(user_list_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def get(self):
        """List all users across all media servers. Supports filtering by username or email."""
        try:
            # Get query parameters
            username_filter = request.args.get("username")
            email_filter = request.args.get("email")

            logger.info(
                "API: Listing all users (username=%s, email=%s)",
                username_filter,
                email_filter,
            )
            # Sync from the media servers only when the last sync is old. A
            # full live sync on each call made this endpoint slow and loaded
            # the media servers and the DB.
            try:
                sync_users()
            except Exception as exc:
                logger.warning("API: user sync failed, using stored users: %s", exc)
                db.session.rollback()

            servers = {server.id: server for server in MediaServer.query.all()}
            query = User.query.filter(User.server_id.in_(list(servers)))
            # Apply filters if specified (exact match)
            if username_filter:
                query = query.filter(User.username == username_filter)
            if email_filter:
                query = query.filter(User.email == email_filter)

            # Format response
            users_list = []
            for user in query.order_by(User.server_id, User.id).all():
                server = servers[user.server_id]
                users_list.append(
                    {
                        "id": user.id,
                        "username": user.username,
                        "email": user.email,
                        "server": server.name,
                        "server_type": server.server_type,
                        "expires": user.expires.isoformat() if user.expires else None,
                        "created_at": user.created_at.isoformat()
                        if hasattr(user, "created_at") and user.created_at
                        else None,
                    }
                )

            return {"users": users_list, "count": len(users_list)}

        except Exception as e:
            logger.error("Error listing users: %s", str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


def _not_confirmed(action: str, username: str) -> tuple[dict[str, str], int]:
    """The answer when the media server did not do *action* ("delete")."""
    return {
        "error": f"The media server did not confirm the {action}. "
        f"User {username} was not {action}d and stays in Wizarr."
    }, 502


def _delete_confirmed(user: User) -> bool:
    """Delete the user, or return False and keep it.

    A database error is raised: that is not the fault of the media server.
    """
    user_id = user.id
    try:
        delete_user(user_id, require_remote=True)
    except SQLAlchemyError:
        db.session.rollback()
        raise
    except Exception as exc:
        db.session.rollback()
        logger.warning(
            "API: kept user %s, the media server did not delete it: %s", user_id, exc
        )
        return False
    return True


@users_ns.route("/<int:user_id>")
class UserResource(Resource):
    @api.doc("delete_user", security="apikey")
    @api.response(200, "User deleted successfully", success_message_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(404, "User not found", error_model)
    @api.response(500, "Internal server error", error_model)
    @api.response(
        502,
        "The media server did not confirm the delete. The user was not deleted",
        error_model,
    )
    @require_api_key
    def delete(self, user_id):
        """Delete a specific user by ID.

        This deletes the account on the media server first. When the server refuses the delete or does not answer, the user stays in Wizarr and the answer is 502. An account that the server no longer has counts as deleted.
        """
        # Find user first, outside try block
        user = db.session.get(User, user_id)
        if not user:
            abort(404, error="User not found")
            return None  # Type narrowing: unreachable but helps type checker

        # Get server info for the user
        server = db.session.get(MediaServer, user.server_id)
        if not server:
            abort(404, error="Server not found for user")

        try:
            logger.info("API: Deleting user %s", user_id)

            username = user.username
            if not _delete_confirmed(user):
                return _not_confirmed("delete", username)
            return {"message": f"User {username} deleted successfully"}

        except Exception as e:
            logger.error("Error deleting user %s: %s", user_id, str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@users_ns.route("/<int:user_id>/enable")
class UserEnableResource(Resource):
    @api.doc("enable_user", security="apikey")
    @api.response(200, "User enabled successfully", success_message_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(404, "User not found", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def post(self, user_id):
        """Enable a specific user by ID.

        This will enable the user account on the media server if the server supports it.
        """
        # Find user first, outside try block
        user = db.session.get(User, user_id)
        if not user:
            abort(404, error="User not found")
            return None  # Type narrowing: unreachable but helps type checker

        # Get server info for the user
        server = db.session.get(MediaServer, user.server_id)
        if not server:
            abort(404, error="Server not found for user")

        try:
            logger.info("API: Attempting to enable user %s", user_id)

            # Try to enable user
            result = enable_user(user.id)

            if result:
                return {"message": f"User {user.username} enabled successfully"}
            # If enable failed or not supported,
            logger.info(
                "Enable failed or not supported for user %s",
                user_id,
            )
            return {
                "message": f"Enable failed or not supported for user {user.username}"
            }

        except Exception as e:
            logger.error("Error enabling user %s: %s", user_id, str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@users_ns.route("/<int:user_id>/disable")
class UserDisableResource(Resource):
    @api.doc("disable_user", security="apikey")
    @api.response(200, "User disabled successfully", success_message_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(404, "User not found", error_model)
    @api.response(500, "Internal server error", error_model)
    @api.response(
        502,
        "The media server did not confirm the disable or the delete. The user was not changed",
        error_model,
    )
    @require_api_key
    def post(self, user_id):
        """Disable a specific user by ID.

        This disables the account on the media server. A server type that cannot disable accounts (Plex, Navidrome, Drop, Calibre-Web NextGen) deletes the user instead. A disable that fails never deletes the user: the user stays as it is and the answer is 502.
        """
        # Find user first, outside try block
        user = db.session.get(User, user_id)
        if not user:
            abort(404, error="User not found")
            return None  # Type narrowing: unreachable but helps type checker

        # Get server info for the user
        server = db.session.get(MediaServer, user.server_id)
        if not server:
            abort(404, error="Server not found for user")
            return None  # Type narrowing: unreachable but helps type checker

        try:
            logger.info("API: Attempting to disable user %s", user_id)

            username = user.username
            # The server type decides, as in the expiry job. A failed disable
            # does not: the server can be offline for a moment only.
            if get_server_disable_capabilities().get(server.server_type, False):
                if not disable_user(user.id):
                    return _not_confirmed("disable", username)
                return {"message": f"User {username} disabled successfully"}

            logger.info(
                "Disable not supported, falling back to delete for user %s", user_id
            )
            if not _delete_confirmed(user):
                return _not_confirmed("delete", username)
            return {
                "message": f"User {username} deleted (disable not supported by server)"
            }

        except Exception as e:
            logger.error("Error disabling user %s: %s", user_id, str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@users_ns.route("/<int:user_id>/extend")
class UserExtendResource(Resource):
    @api.doc("extend_user_expiry", security="apikey")
    @api.expect(user_extend_request)
    @api.marshal_with(user_extend_response)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(404, "User not found", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def post(self, user_id):
        """Extend a user's expiry date."""
        # Find user first, outside try block to allow abort to work properly
        user = db.session.get(User, user_id)
        if not user:
            abort(404, error="User not found")
            return None  # Type narrowing: unreachable but helps type checker

        try:
            logger.info("API: Extending expiry for user %s", user_id)

            # Get request data
            data = api.payload or {}
            days = data.get("days", 30)

            # Extend expiry
            if user.expires:
                new_expiry = user.expires + datetime.timedelta(days=days)
            else:
                new_expiry = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
                    days=days
                )

            user.expires = new_expiry
            db.session.commit()

            return {
                "message": f"User {user.username} expiry extended by {days} days",
                "new_expiry": new_expiry.isoformat(),
            }

        except Exception as e:
            logger.error("Error extending user %s expiry: %s", user_id, str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@users_ns.route("/<int:user_id>/update-expiry")
class UserUpdateExpiryResource(Resource):
    @api.doc("update_user_expiry", security="apikey")
    @api.expect(user_update_expiry_request)
    @api.marshal_with(user_update_expiry_response)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(404, "User not found", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def put(self, user_id):
        """Update a user's expiry date to a specific date or unlimited."""
        # Find user first, outside try block to allow abort to work properly
        user = db.session.get(User, user_id)
        if not user:
            abort(404, error="User not found")
            return None  # Type narrowing: unreachable but helps type checker

        try:
            logger.info("API: Updating expiry for user %s", user_id)

            # Get request data
            data = api.payload or {}
            new_expiry = data.get("expires")

            # Parse the datetime if provided
            if new_expiry is not None and isinstance(new_expiry, str):
                try:
                    # Parse ISO format datetime string
                    new_expiry = datetime.datetime.fromisoformat(
                        new_expiry.replace("Z", "+00:00")
                    )
                    # Ensure it's UTC timezone aware
                    if new_expiry.tzinfo is None:
                        new_expiry = new_expiry.replace(tzinfo=datetime.UTC)
                except ValueError as e:
                    return {
                        "error": f"Invalid datetime format. Expected ISO format: {e!s}"
                    }, 400

            # Update the user's expiry
            user.expires = new_expiry
            db.session.commit()

            # Prepare response message
            if new_expiry is None:
                message = f"User {user.username} expiry updated to unlimited"
                response_expiry = None
            else:
                message = (
                    f"User {user.username} expiry updated to {new_expiry.isoformat()}"
                )
                response_expiry = new_expiry.isoformat()

            return {
                "message": message,
                "new_expiry": response_expiry,
            }

        except Exception as e:
            logger.error("Error updating user %s expiry: %s", user_id, str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@invitations_ns.route("")
class InvitationsListResource(Resource):
    @api.doc("list_invitations", security="apikey")
    @api.marshal_with(invitation_list_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def get(self):
        """List all invitations with their current status and server information."""
        try:
            logger.info("API: Listing all invitations")

            invitations = Invitation.query.all()
            used_places = places_used(invitations)
            invitations_list = []

            for invitation in invitations:
                # Get servers associated with the invitation
                servers = []

                # Check new multi-server relationship first
                if invitation.servers:
                    servers = invitation.servers
                # Fall back to legacy single server field
                elif invitation.server_id:
                    server = db.session.get(MediaServer, invitation.server_id)
                    if server:
                        servers = [server]

                # Use server name resolver for display name logic
                display_info = get_display_name_info(servers)

                # Convert specific_libraries from string to list of integers
                specific_libraries = []
                if invitation.specific_libraries:
                    try:
                        # Parse comma-separated string to list of integers
                        specific_libraries = [
                            int(lib_id.strip())
                            for lib_id in invitation.specific_libraries.split(",")
                            if lib_id.strip().isdigit()
                        ]
                    except (ValueError, AttributeError):
                        # If parsing fails, use empty list
                        specific_libraries = []

                invitations_list.append(
                    {
                        "id": invitation.id,
                        "code": invitation.code,
                        "label": invitation.label,
                        "guest_name": invitation.guest_name,
                        "guest_message": invitation.guest_message,
                        "url": _generate_invitation_url(invitation.code),
                        "status": _calculate_invitation_status(invitation),
                        "created": invitation.created.isoformat()
                        if invitation.created
                        else None,
                        "expires": invitation.expires.isoformat()
                        if invitation.expires
                        else None,
                        "used_at": invitation.used_at.isoformat()
                        if invitation.used_at
                        else None,
                        "used_by": invitation.used_by,
                        "duration": str(invitation.duration)
                        if invitation.duration
                        else "unlimited",
                        "unlimited": invitation.unlimited,
                        "max_people": invitation.max_people,
                        "places_used": used_places.get(invitation.id),
                        "specific_libraries": specific_libraries,
                        "display_name": display_info["display_name"],
                        "server_names": display_info["server_names"],
                        "uses_global_setting": display_info["uses_global_setting"],
                    }
                )

            return {"invitations": invitations_list, "count": len(invitations_list)}

        except Exception as e:
            logger.error("Error listing invitations: %s", str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500

    @api.doc("create_invitation", security="apikey")
    @api.expect(invitation_create_request)
    @api.response(201, "Invitation created successfully", invitation_create_response)
    @api.response(400, "Bad request - missing required fields", error_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def post(self):
        """Create a new invitation."""
        try:
            logger.info("API: Creating new invitation")

            data = api.payload or {}
            server_ids = data.get("server_ids")

            if not server_ids:
                # Return available servers for selection
                servers = MediaServer.query.filter_by(verified=True).all()
                available_servers = [
                    {"id": s.id, "name": s.name, "server_type": s.server_type}
                    for s in servers
                ]
                # Return error response without marshalling
                response_data = {
                    "error": "Server selection is required. Please specify server_ids in request.",
                    "available_servers": available_servers,
                }
                from flask import jsonify, make_response

                return make_response(jsonify(response_data), 400)

            # Validate that all server IDs exist and are verified
            servers = MediaServer.query.filter(
                MediaServer.id.in_(server_ids), MediaServer.verified
            ).all()

            found_server_ids = {s.id for s in servers}
            invalid_ids = [sid for sid in server_ids if sid not in found_server_ids]

            if invalid_ids:
                from flask import jsonify, make_response

                response_data = {
                    "error": f"Server IDs {invalid_ids} not found or not verified"
                }
                return make_response(jsonify(response_data), 400)

            # Create a form-like object that create_invite expects
            class FormLike:
                def __init__(self, data):
                    self.data = data

                def get(self, key, default=None):
                    return self.data.get(key, default)

                def getlist(self, key):
                    val = self.data.get(key, [])
                    return (
                        val
                        if isinstance(val, list)
                        else [val]
                        if val is not None
                        else []
                    )

            try:
                restriction_fields = form_fields_from_api(data.get("plex_restrictions"))
                texts = invite_texts(data)
                max_people = parse_max_people(data.get("max_people"))
                if max_people and data.get("unlimited"):
                    raise ValueError(
                        "Use max_people or unlimited, not the two together"
                    )
            except ValueError as e:
                from flask import jsonify, make_response

                return make_response(jsonify({"error": str(e)}), 400)

            # Map expires_in_days to the format expected by create_invite
            expires_mapping = {1: "day", 7: "week", 30: "month"}
            expires_key = expires_mapping.get(data.get("expires_in_days"), "never")  # type: ignore

            form_data = FormLike(
                {
                    "server_ids": server_ids,
                    "expires": expires_key,
                    "duration": data.get("duration", "unlimited"),
                    "unlimited": data.get("unlimited", max_people is None),
                    "max_people": max_people,
                    "libraries": [
                        str(lid) for lid in data.get("library_ids", [])
                    ],  # Convert to strings
                    "allow_downloads": data.get("allow_downloads", False),
                    "allow_live_tv": data.get("allow_live_tv", False),
                    "allow_mobile_uploads": data.get("allow_mobile_uploads", False),
                    "wizard_bundle_id": data.get("wizard_bundle_id"),
                    **restriction_fields,
                    **texts,
                }
            )

            invitation = create_invite(form_data)

            if invitation:
                server = db.session.get(MediaServer, server_ids[0])
                return {
                    "message": "Invitation created successfully",
                    "invitation": {
                        "id": invitation.id,
                        "code": invitation.code,
                        "label": invitation.label,
                        "guest_name": invitation.guest_name,
                        "guest_message": invitation.guest_message,
                        "url": _generate_invitation_url(invitation.code),
                        "expires": invitation.expires.isoformat()
                        if invitation.expires
                        else None,
                        "duration": str(invitation.duration)
                        if invitation.duration
                        else "unlimited",
                        "unlimited": invitation.unlimited,
                        "max_people": invitation.max_people,
                        "places_used": 0 if invitation.max_people else None,
                        "display_name": server.name if server else "Unknown",
                        "server_names": [server.name] if server else [],
                        "uses_global_setting": False,
                    },
                }, 201
            from flask import jsonify, make_response

            return make_response(jsonify({"error": "Failed to create invitation"}), 500)

        except Exception as e:
            logger.error("Error creating invitation: %s", str(e))
            logger.error(traceback.format_exc())
            from flask import jsonify, make_response

            return make_response(jsonify({"error": "Internal server error"}), 500)


@invitations_ns.route("/<int:invitation_id>")
class InvitationResource(Resource):
    @api.doc("delete_invitation", security="apikey")
    @api.response(200, "Invitation deleted successfully", success_message_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(404, "Invitation not found", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def delete(self, invitation_id):
        """Delete a specific invitation."""
        # Find invitation first, outside try block
        invitation = db.session.get(Invitation, invitation_id)
        if not invitation:
            abort(404, error="Invitation not found")
            return None  # Type narrowing: unreachable but helps type checker

        try:
            logger.info("API: Deleting invitation %s", invitation_id)

            code = invitation.code
            db.session.delete(invitation)
            db.session.commit()

            return {"message": f"Invitation {code} deleted successfully"}

        except Exception as e:
            logger.error("Error deleting invitation %s: %s", invitation_id, str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@libraries_ns.route("")
class LibrariesResource(Resource):
    @api.doc("list_libraries", security="apikey")
    @api.marshal_with(library_list_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def get(self):
        """List all available libraries across all servers."""
        try:
            logger.info("API: Listing all libraries")

            libraries = Library.query.all()

            # If no libraries exist, scan all servers to populate them
            if not libraries:
                logger.info("No libraries found, scanning all verified servers")
                servers = MediaServer.query.filter_by(verified=True).all()
                for server in servers:
                    try:
                        logger.info(f"Scanning libraries for server {server.name}")
                        from app.services.media.service import scan_libraries_for_server

                        library_data, _ = scan_libraries_for_server(server)

                        # Create Library records for each scanned library
                        for external_id, name in library_data.items():
                            # Check if library already exists to avoid duplicates
                            existing = Library.query.filter_by(
                                external_id=external_id, server_id=server.id
                            ).first()

                            if not existing:
                                library = Library(
                                    external_id=external_id,
                                    name=name,
                                    server_id=server.id,
                                    enabled=True,
                                )
                                db.session.add(library)

                        db.session.commit()
                        logger.info(
                            f"Added {len(library_data)} libraries for server {server.name}"
                        )

                    except Exception as e:
                        logger.error(
                            f"Failed to scan libraries for server {server.name}: {e!s}"
                        )
                        # Continue with other servers even if one fails
                        continue

                # Re-query libraries after scanning
                libraries = Library.query.all()

            libraries_list = []

            for lib in libraries:
                # Get server name
                server = (
                    db.session.get(MediaServer, lib.server_id)
                    if lib.server_id
                    else None
                )
                server_name = server.name if server else "Unknown"

                libraries_list.append(
                    {
                        "id": lib.id,
                        "name": lib.name,
                        "external_id": lib.external_id,
                        "server_id": lib.server_id,
                        "server_name": server_name,
                        "enabled": lib.enabled,
                    }
                )

            return {"libraries": libraries_list, "count": len(libraries_list)}

        except Exception as e:
            logger.error("Error listing libraries: %s", str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@servers_ns.route("")
class ServersResource(Resource):
    @api.doc("list_servers", security="apikey")
    @api.marshal_with(server_list_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def get(self):
        """List all configured media servers."""
        try:
            logger.info("API: Listing all servers")

            servers = MediaServer.query.all()
            servers_list = [
                {
                    "id": server.id,
                    "name": server.name,
                    "server_type": server.server_type,
                    "server_url": server.url,
                    "external_url": getattr(server, "external_url", None),
                    "verified": server.verified,
                    "allow_downloads": getattr(server, "allow_downloads", False),
                    "allow_live_tv": getattr(server, "allow_live_tv", False),
                    "allow_mobile_uploads": getattr(
                        server, "allow_mobile_uploads", False
                    ),
                    "created_at": server.created_at.isoformat()
                    if hasattr(server, "created_at") and server.created_at
                    else None,
                }
                for server in servers
            ]

            return {"servers": servers_list, "count": len(servers_list)}

        except Exception as e:
            logger.error("Error listing servers: %s", str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@api_keys_ns.route("")
class ApiKeysResource(Resource):
    @api.doc("list_api_keys", security="apikey")
    @api.marshal_with(api_key_list_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def get(self):
        """List all active API keys (excluding the actual key values for security)."""
        try:
            logger.info("API: Listing all API keys")

            api_keys = ApiKey.query.filter_by(is_active=True).all()
            keys_list = [
                {
                    "id": key.id,
                    "name": key.name,
                    "created_at": key.created_at.isoformat()
                    if key.created_at
                    else None,
                    "last_used_at": key.last_used_at.isoformat()
                    if key.last_used_at
                    else None,
                    "created_by": getattr(key, "created_by", "admin"),
                }
                for key in api_keys
            ]

            return {"api_keys": keys_list, "count": len(keys_list)}

        except Exception as e:
            logger.error("Error listing API keys: %s", str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@api_keys_ns.route("/<int:key_id>")
class ApiKeyResource(Resource):
    @api.doc("delete_api_key", security="apikey")
    @api.response(200, "API key deleted successfully", success_message_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(404, "API key not found", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def delete(self, key_id):
        """Delete a specific API key (soft delete - marks as inactive)."""
        # Find API key first, outside try block
        api_key = db.session.get(ApiKey, key_id)
        if not api_key:
            abort(404, error="API key not found")
            return None  # Type narrowing: unreachable but helps type checker

        try:
            logger.info("API: Deleting API key %s", key_id)

            # Check if trying to delete the currently used key
            auth_key = request.headers.get("X-API-Key")
            if auth_key:
                current_key_hash = hashlib.sha256(auth_key.encode()).hexdigest()
                if api_key.key_hash == current_key_hash:
                    return {
                        "error": "Cannot delete the API key currently being used"
                    }, 400

            key_name = api_key.name
            api_key.is_active = False
            db.session.commit()

            return {"message": f"API key '{key_name}' deleted successfully"}

        except Exception as e:
            logger.error("Error deleting API key %s: %s", key_id, str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@users_ns.route("/<int:user_id>/reset-password")
class UserResetPasswordResource(Resource):
    @api.doc("create_password_reset_token", security="apikey")
    @api.response(
        200, "Password reset link created successfully", success_message_model
    )
    @api.response(401, "Invalid or missing API key or session", error_model)
    @api.response(404, "User not found", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key_or_session
    def post(self, user_id):
        """Create a password reset token and link for a specific user.

        Returns a secure link that the user can use to reset their password.
        The link expires after 24 hours.
        Can be authenticated via API key (X-API-Key header) or admin session.
        """
        from app.services.password_reset import create_reset_token

        user = db.session.get(User, user_id)
        if not user:
            abort(404, error="User not found")
            return None  # Type narrowing: unreachable but helps type checker

        try:
            token = create_reset_token(user.id)
            if not token:
                return {"error": "Failed to create password reset token"}, 500

            # Generate the reset URL - always return just the path
            # The frontend will construct the full URL if needed
            reset_path = f"/reset/{token.code}"

            return {
                "message": f"Password reset link created for {user.username}",
                "code": token.code,
                "url": reset_path,
                "expires_at": token.expires_at.isoformat(),
            }

        except Exception as e:
            logger.error("Error creating reset token for user %s: %s", user_id, str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


_ACTIVITY_PERIOD_PARAMS = {
    "days": (
        "Days back from now (default 30, 0 for all time). "
        "Do not combine with start or end."
    ),
    "start": (
        "Start of the period, as an ISO 8601 date or date-time "
        "(for example 2026-09-01). A value without a time zone is UTC."
    ),
    "end": (
        "End of the period, as an ISO 8601 date or date-time. "
        "A date includes the whole day."
    ),
    "server_id": "Only count sessions on this media server",
    "username": "Only count sessions of this user (exact match)",
}

_ACTIVITY_LIST_PARAMS = {
    **_ACTIVITY_PERIOD_PARAMS,
    "limit": "Maximum number of rows (1 to 1000, default 100)",
}


def _int_query_arg(
    name: str, default: int | None, minimum: int, maximum: int
) -> int | None:
    """Read an integer query parameter.

    Raises:
        ValueError: The value is not an integer in [minimum, maximum]
    """
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"'{name}' must be an integer") from None
    if not minimum <= value <= maximum:
        raise ValueError(f"'{name}' must be between {minimum} and {maximum}")
    return value


def _parse_activity_time(name: str, raw: str, is_end: bool) -> datetime.datetime:
    """Parse an ISO 8601 date or date-time query parameter as UTC.

    A date without a time starts at midnight UTC. As an end, it moves to the
    next midnight, so that the period includes the whole day.

    Raises:
        ValueError: The value is not an ISO 8601 date or date-time
    """
    try:
        day = datetime.date.fromisoformat(raw)
    except ValueError:
        pass
    else:
        midnight = datetime.datetime.combine(
            day, datetime.time.min, tzinfo=datetime.UTC
        )
        return midnight + datetime.timedelta(days=1) if is_end else midnight

    try:
        value = datetime.datetime.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"'{name}' must be an ISO 8601 date or date-time") from None
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.UTC)
    return value.astimezone(datetime.UTC)


def _activity_period_args() -> dict:
    """Read the period and the filters of an activity request.

    Returns:
        Keyword arguments for the ActivityAnalyticsService period methods

    Raises:
        ValueError: A query parameter is not valid. The message is for the client.
    """
    start_raw = request.args.get("start")
    end_raw = request.args.get("end")

    start = end = None
    if start_raw or end_raw:
        if request.args.get("days"):
            raise ValueError("Use 'days' or 'start'/'end', not both")
        if start_raw:
            start = _parse_activity_time("start", start_raw, is_end=False)
        if end_raw:
            end = _parse_activity_time("end", end_raw, is_end=True)
        if start and end and start >= end:
            raise ValueError("'start' must be before 'end'")
    else:
        days = _int_query_arg("days", 30, minimum=0, maximum=36500)
        if days:
            start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=days)

    return {
        "start": start,
        "end": end,
        "server_id": _int_query_arg("server_id", None, minimum=1, maximum=2**31 - 1),
        "username": request.args.get("username") or None,
    }


def _activity_period_echo(period: dict) -> dict:
    """Return the period bounds of a request as ISO 8601 strings."""
    return {
        "start": period["start"].isoformat() if period["start"] else None,
        "end": period["end"].isoformat() if period["end"] else None,
    }


@activity_ns.route("/stats")
class ActivityStatsResource(Resource):
    @api.doc("get_activity_stats", security="apikey", params=_ACTIVITY_PERIOD_PARAMS)
    @api.response(200, "Success", activity_stats_model)
    @api.response(400, "Invalid query parameter", error_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def get(self):
        """Get the playback totals for a period, as on the Activity dashboard.

        Sessions with an Unknown user, title or device are not counted. Watch
        time counts only finished sessions.
        """
        try:
            period = _activity_period_args()
        except ValueError as e:
            abort(400, error=str(e))
            return None  # Type narrowing: unreachable but helps type checker

        try:
            from app.services.activity.analytics import ActivityAnalyticsService

            logger.info("API: Getting activity stats")
            stats = ActivityAnalyticsService().get_period_summary(**period)
            return {**_activity_period_echo(period), **stats}

        except Exception as e:
            logger.error("Error getting activity stats: %s", str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@activity_ns.route("/users")
class ActivityUsersResource(Resource):
    @api.doc("list_activity_users", security="apikey", params=_ACTIVITY_LIST_PARAMS)
    @api.response(200, "Success", activity_user_list_model)
    @api.response(400, "Invalid query parameter", error_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def get(self):
        """List the sessions and the watch time of each user in a period.

        Users with the most watch time come first.
        """
        try:
            period = _activity_period_args()
            limit = _int_query_arg("limit", 100, minimum=1, maximum=1000)
        except ValueError as e:
            abort(400, error=str(e))
            return None  # Type narrowing: unreachable but helps type checker

        try:
            from app.services.activity.analytics import ActivityAnalyticsService

            logger.info("API: Listing activity per user")
            users = ActivityAnalyticsService().get_user_breakdown(**period, limit=limit)
            return {
                **_activity_period_echo(period),
                "users": users,
                "count": len(users),
            }

        except Exception as e:
            logger.error("Error listing activity per user: %s", str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500


@activity_ns.route("/content")
class ActivityContentResource(Resource):
    @api.doc("list_activity_content", security="apikey", params=_ACTIVITY_LIST_PARAMS)
    @api.response(200, "Success", activity_content_list_model)
    @api.response(400, "Invalid query parameter", error_model)
    @api.response(401, "Invalid or missing API key", error_model)
    @api.response(500, "Internal server error", error_model)
    @require_api_key
    def get(self):
        """List the plays and the watch time of each movie or series in a period.

        Episodes and seasons count toward their series. The titles with the
        most plays come first.
        """
        try:
            period = _activity_period_args()
            limit = _int_query_arg("limit", 100, minimum=1, maximum=1000)
        except ValueError as e:
            abort(400, error=str(e))
            return None  # Type narrowing: unreachable but helps type checker

        try:
            from app.services.activity.analytics import ActivityAnalyticsService

            logger.info("API: Listing activity per title")
            content = ActivityAnalyticsService().get_content_breakdown(
                **period, limit=limit
            )
            return {
                **_activity_period_echo(period),
                "content": content,
                "count": len(content),
            }

        except Exception as e:
            logger.error("Error listing activity per title: %s", str(e))
            logger.error(traceback.format_exc())
            return {"error": "Internal server error"}, 500
