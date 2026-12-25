"""OpenAPI models for Flask-RESTX API documentation."""

from flask_restx import fields

from app.extensions import api


class NullableInteger(fields.Integer):
    """An integer of a request that can also be null."""

    __schema_type__ = ("integer", "null")


class NullableString(fields.String):
    """A text of a request that can also be null."""

    __schema_type__ = ("string", "null")


# Status Models
status_model = api.model(
    "Status",
    {
        "users": fields.Integer(description="Total number of users"),
        "invites": fields.Integer(description="Total number of invitations"),
        "pending": fields.Integer(description="Number of pending invitations"),
        "expired": fields.Integer(description="Number of expired invitations"),
    },
)

# Version Models
version_model = api.model(
    "Version",
    {
        "version": fields.String(
            description='Installed Wizarr version, or "dev" for a local build',
            example="v2026.10.0",
        ),
    },
)

# Admin Models
admin_model = api.model(
    "Admin",
    {
        "id": fields.Integer(description="Admin ID"),
        "username": fields.String(description="Admin username"),
        "passkeys": fields.Integer(description="Number of passkeys for this admin"),
        "created": fields.DateTime(description="Creation date (ISO format)"),
    },
)

admin_list_model = api.model(
    "AdminList",
    {
        "admins": fields.List(fields.Nested(admin_model)),
        "count": fields.Integer(description="Total number of admins"),
    },
)

# User Models
user_model = api.model(
    "User",
    {
        "id": fields.Integer(description="User ID"),
        "username": fields.String(description="Username"),
        "email": fields.String(description="Email address"),
        "server": fields.String(description="Media server name"),
        "server_type": fields.String(
            description="Type of media server (plex, jellyfin, etc.)"
        ),
        "expires": fields.DateTime(description="Expiration date (ISO format)"),
        "created_at": fields.DateTime(description="Creation date (ISO format)"),
    },
)

user_list_model = api.model(
    "UserList",
    {
        "users": fields.List(fields.Nested(user_model)),
        "count": fields.Integer(description="Total number of users"),
    },
)

user_extend_request = api.model(
    "UserExtendRequest",
    {
        "days": fields.Integer(
            description="Number of days to extend (default: 30)", default=30
        ),
    },
)

user_extend_response = api.model(
    "UserExtendResponse",
    {
        "message": fields.String(description="Success message"),
        "new_expiry": fields.DateTime(description="New expiration date"),
    },
)

user_update_expiry_request = api.model(
    "UserUpdateExpiryRequest",
    {
        "expires": fields.DateTime(
            description="New expiration date (ISO format). Use null for unlimited access.",
            required=False,
            allow_null=True,
        ),
    },
)

user_update_expiry_response = api.model(
    "UserUpdateExpiryResponse",
    {
        "message": fields.String(description="Success message"),
        "new_expiry": fields.DateTime(
            description="New expiration date (null for unlimited)",
            allow_null=True,
        ),
    },
)

# Invitation Models
invitation_model = api.model(
    "Invitation",
    {
        "id": fields.Integer(description="Invitation ID"),
        "code": fields.String(description="Invitation code"),
        "label": fields.String(
            description="Note for the admins. Guests never see it (null without one)"
        ),
        "guest_name": fields.String(
            description="Name of the guest for the wizard steps (null without one)"
        ),
        "guest_message": fields.String(
            description="Message for the guest for the wizard steps (null without one)"
        ),
        "url": fields.String(description="Ready-to-use invitation URL"),
        "status": fields.String(
            description="Invitation status", enum=["pending", "used", "expired"]
        ),
        "created": fields.DateTime(description="Creation date (ISO format)"),
        "expires": fields.DateTime(description="Expiration date (ISO format)"),
        "used_at": fields.DateTime(description="Date when invitation was used"),
        "used_by": fields.String(description="Username who used the invitation"),
        "duration": fields.String(
            description='User access duration in days or "unlimited"'
        ),
        "unlimited": fields.Boolean(description="Whether user access is unlimited"),
        "max_people": fields.Integer(
            description="Number of people that can use the invitation (null for one person or unlimited)"
        ),
        "places_used": fields.Integer(
            description="Number of people that used the invitation (null without max_people)"
        ),
        "specific_libraries": fields.List(
            fields.Integer, description="Specific library IDs if restricted"
        ),
        "display_name": fields.String(description="Display name for the invitation"),
        "server_names": fields.List(fields.String, description="List of server names"),
        "uses_global_setting": fields.Boolean(
            description="Whether display name comes from global setting"
        ),
    },
)

invitation_list_model = api.model(
    "InvitationList",
    {
        "invitations": fields.List(fields.Nested(invitation_model)),
        "count": fields.Integer(description="Total number of invitations"),
    },
)

_label_restrictions = {
    "allow_labels": fields.List(
        fields.String, description="Show only the items that have one of these labels"
    ),
    "exclude_labels": fields.List(
        fields.String, description="Hide the items that have one of these labels"
    ),
}

plex_library_restrictions_model = api.model(
    "PlexLibraryRestrictions",
    {
        **_label_restrictions,
        "allow_ratings": fields.List(
            fields.String,
            description="Show only the items that have one of these content ratings",
        ),
        "exclude_ratings": fields.List(
            fields.String,
            description="Hide the items that have one of these content ratings",
        ),
    },
)

plex_music_restrictions_model = api.model("PlexMusicRestrictions", _label_restrictions)

plex_restrictions_model = api.model(
    "PlexRestrictions",
    {
        "movies": fields.Nested(plex_library_restrictions_model),
        "television": fields.Nested(plex_library_restrictions_model),
        "music": fields.Nested(plex_music_restrictions_model),
    },
)

invitation_create_request = api.model(
    "InvitationCreateRequest",
    {
        "server_ids": fields.List(
            fields.Integer,
            required=False,
            description="Array of server IDs (required, but validated by API for better error messages)",
        ),
        "expires_in_days": fields.Integer(
            description="Days until invitation expires (1, 7, 30, or null)",
            enum=[1, 7, 30],
        ),
        "duration": fields.String(
            description='User access duration in days or "unlimited"',
            default="unlimited",
        ),
        "unlimited": fields.Boolean(
            description="Whether user access is unlimited (default: true, or false with max_people)",
            default=True,
        ),
        "max_people": NullableInteger(
            required=False,
            description="Number of people that can use the invitation, from 2 to 1000. Not together with unlimited: true. null is the same as no value.",
        ),
        "label": NullableString(
            required=False,
            description="Note for the admins, 100 characters or fewer. Guests never see it.",
        ),
        "guest_name": NullableString(
            required=False,
            description="Name of the guest for the wizard steps, 100 characters or fewer. Everybody who has the link can read it.",
        ),
        "guest_message": NullableString(
            required=False,
            description="Message for the guest for the wizard steps, 1000 characters or fewer. Everybody who has the link can read it.",
        ),
        "library_ids": fields.List(
            fields.Integer, description="Array of library IDs to grant access to"
        ),
        "allow_downloads": fields.Boolean(
            description="Allow user downloads", default=False
        ),
        "allow_live_tv": fields.Boolean(
            description="Allow live TV access", default=False
        ),
        "allow_mobile_uploads": fields.Boolean(
            description="Allow mobile uploads", default=False
        ),
        "wizard_bundle_id": fields.Integer(
            required=False,
            description="Wizard bundle ID to use for this invitation (omit for automatic selection)",
        ),
        "plex_restrictions": fields.Nested(
            plex_restrictions_model,
            required=False,
            description="Plex label and rating filters for the share (Plex servers only, requires Plex Pass)",
        ),
    },
)

invitation_create_response = api.model(
    "InvitationCreateResponse",
    {
        "message": fields.String(description="Success message"),
        "invitation": fields.Nested(invitation_model),
    },
)

# Library Models
library_model = api.model(
    "Library",
    {
        "id": fields.Integer(description="Library ID"),
        "name": fields.String(description="Library name"),
        "external_id": fields.String(
            description="External library ID from media server"
        ),
        "server_id": fields.Integer(description="Server ID this library belongs to"),
        "server_name": fields.String(description="Server name this library belongs to"),
        "enabled": fields.Boolean(description="Whether this library is enabled"),
    },
)

library_list_model = api.model(
    "LibraryList",
    {
        "libraries": fields.List(fields.Nested(library_model)),
        "count": fields.Integer(description="Total number of libraries"),
    },
)

# Server Models
server_model = api.model(
    "Server",
    {
        "id": fields.Integer(description="Server ID"),
        "name": fields.String(description="Server name"),
        "server_type": fields.String(
            description="Server type (plex, jellyfin, emby, etc.)"
        ),
        "server_url": fields.String(description="Internal server URL"),
        "external_url": fields.String(description="External server URL"),
        "verified": fields.Boolean(description="Whether server connection is verified"),
        "allow_downloads": fields.Boolean(description="Whether downloads are allowed"),
        "allow_live_tv": fields.Boolean(description="Whether live TV is allowed"),
        "allow_mobile_uploads": fields.Boolean(
            description="Whether mobile uploads are allowed"
        ),
        "created_at": fields.DateTime(description="Server creation date"),
    },
)

server_list_model = api.model(
    "ServerList",
    {
        "servers": fields.List(fields.Nested(server_model)),
        "count": fields.Integer(description="Total number of servers"),
    },
)

# API Key Models
api_key_model = api.model(
    "ApiKey",
    {
        "id": fields.Integer(description="API key ID"),
        "name": fields.String(description="API key name"),
        "created_at": fields.DateTime(description="Creation date"),
        "last_used_at": fields.DateTime(description="Last used date"),
        "created_by": fields.String(description="Username who created the key"),
    },
)

api_key_list_model = api.model(
    "ApiKeyList",
    {
        "api_keys": fields.List(fields.Nested(api_key_model)),
        "count": fields.Integer(description="Total number of API keys"),
    },
)

# Activity Models
_activity_period_fields = {
    "start": fields.DateTime(
        description="Start of the period (inclusive, UTC), or null for no limit"
    ),
    "end": fields.DateTime(
        description="End of the period (exclusive, UTC), or null for no limit"
    ),
}

activity_stats_model = api.model(
    "ActivityStats",
    {
        **_activity_period_fields,
        "total_sessions": fields.Integer(
            description="Playback sessions that started in the period"
        ),
        "unique_users": fields.Integer(
            description="Users with at least one session in the period"
        ),
        "total_watch_time_seconds": fields.Integer(
            description="Watch time of the finished sessions, in seconds"
        ),
        "avg_session_length_seconds": fields.Integer(
            description="Average watch time of a finished session, in seconds"
        ),
    },
)

activity_user_model = api.model(
    "ActivityUser",
    {
        "username": fields.String(description="Username on the media server"),
        "session_count": fields.Integer(description="Playback sessions"),
        "total_watch_time_seconds": fields.Integer(
            description="Watch time of the finished sessions, in seconds"
        ),
    },
)

activity_user_list_model = api.model(
    "ActivityUserList",
    {
        **_activity_period_fields,
        "users": fields.List(fields.Nested(activity_user_model)),
        "count": fields.Integer(description="Number of users returned"),
    },
)

activity_content_model = api.model(
    "ActivityContent",
    {
        "title": fields.String(
            description="Movie title, or series name for episodes and seasons"
        ),
        "media_type": fields.String(
            description="Movie, Series, or the media type that the server reports"
        ),
        "play_count": fields.Integer(description="Playback sessions"),
        "total_watch_time_seconds": fields.Integer(
            description="Watch time of the finished sessions, in seconds"
        ),
    },
)

activity_content_list_model = api.model(
    "ActivityContentList",
    {
        **_activity_period_fields,
        "content": fields.List(fields.Nested(activity_content_model)),
        "count": fields.Integer(description="Number of titles returned"),
    },
)

# Error Models
error_model = api.model(
    "Error",
    {
        "error": fields.String(description="Error message"),
    },
)

success_message_model = api.model(
    "SuccessMessage",
    {
        "message": fields.String(description="Success message"),
    },
)
