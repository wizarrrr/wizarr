import logging

from flask import (
    Blueprint,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import login_required
from sqlalchemy import delete, select, update

from app.extensions import db
from app.models import (
    ActivitySession,
    ActivitySnapshot,
    Connection,
    ExpiredUser,
    HistoricalImportJob,
    Invitation,
    Library,
    MediaServer,
    User,
    invitation_servers,
    invitation_users,
)
from app.services import (
    cwng_unseen,
    left_out_accounts,
    server_address,
    server_form,
)
from app.services.media.service import (
    HEALTH_TIMEOUT,
    check_server_connection,
    get_all_server_health,
    invalidate_server_caches,
    scan_libraries_for_server,
    server_type_choices,
    sync_users,
    upsert_scanned_libraries,
)
from app.utils.urls import http_url

media_servers_bp = Blueprint("media_servers", __name__, url_prefix="/settings/servers")


@media_servers_bp.route("", methods=["GET"])  # list all
@login_required
def list_servers():
    servers = MediaServer.query.order_by(MediaServer.name).all()
    return render_template(
        "settings/servers.html",
        servers=servers,
        left_out_counts=left_out_accounts.counts(),
    )


@media_servers_bp.post("/<int:server_id>/add-left-out")
@login_required
def add_left_out_accounts(server_id):
    """Add the accounts again that an admin removed from Wizarr only."""
    server = MediaServer.query.get_or_404(server_id)
    left_out_accounts.add_again(server.id)
    db.session.commit()
    sync_users(server, force=True)
    return redirect(url_for("media_servers.list_servers"))


@media_servers_bp.route("/create", methods=["GET", "POST"])
@login_required
def create_server():
    if request.method == "POST":
        data = request.form.to_dict()
        ok, error_msg = server_form.check_connection(data)
        if not ok:
            # Re-render modal with error
            resp = make_response(
                render_template(
                    "modals/create-server.html",
                    error=error_msg,
                    values=server_form.typed_values(request.form),
                    server_types=server_type_choices(),
                )
            )
            resp.headers["HX-Retarget"] = "#create-server-modal"
            return resp
        server_form.create_server(data, request.form.getlist("libraries"))
        return redirect(url_for("media_servers.list_servers"))
    # GET
    return render_template(
        "modals/create-server.html", error="", server_types=server_type_choices()
    )


@media_servers_bp.post("/<int:server_id>/scan-libraries")
@login_required
def scan_server_libraries(server_id):
    server = MediaServer.query.get_or_404(server_id)
    try:
        items, authoritative = scan_libraries_for_server(server)
    except Exception as exc:
        # The error text can contain text from the upstream reply, so it goes
        # to the log only.
        logging.warning("Library scan failed for server %s: %s", server.id, exc)
        error_message = "Library scan failed. Check the server URL and API key."
        flash(error_message, "error")
        return (
            f"<div class='text-red-500 p-3 border border-red-300 rounded-lg bg-red-50 dark:bg-red-900 dark:border-red-700'><strong>Error:</strong> {error_message}</div>",
            500,
        )

    # Upsert scanned libraries, preserving each row's enabled flag and invite
    # associations. `enabled` is the admin's saved selection and this scan runs
    # when the edit form OPENS, so resetting it would wipe the checkboxes being
    # rendered.
    upsert_scanned_libraries(server, items, authoritative=authoritative)
    db.session.commit()

    # Render checkboxes partial (reuse existing partials)
    all_libs = Library.query.filter_by(server_id=server.id).order_by(Library.name).all()
    return render_template("partials/library_checkboxes.html", libs=all_libs)


@media_servers_bp.route("/<int:server_id>/edit", methods=["GET", "POST"])
@login_required
def edit_server(server_id):
    server = MediaServer.query.get_or_404(server_id)
    if request.method == "POST":
        data = request.form.to_dict()
        # A save that does not change the connection needs no connection
        # check: the admin can rename a server that is offline.
        unchanged = server_form.connection_unchanged(server, data)
        ok, error_msg = server_form.check_connection(data, connect=not unchanged)
        if not ok:
            resp = make_response(
                render_template(
                    "modals/edit-server.html",
                    server=server,
                    external_urls_by_address=server_address.as_lines(server.id),
                    error=error_msg,
                    values=server_form.typed_values(request.form),
                    server_types=server_type_choices(server.server_type),
                )
            )
            resp.headers["HX-Retarget"] = "#create-server-modal"
            return resp
        server.name = data["server_name"]
        server.server_type = data["server_type"]
        server.url = data["server_url"]
        server.api_key = data.get("api_key")
        server.external_url = http_url(data.get("external_url"))
        # A script that posts this form without the field changes nothing.
        if "external_urls_by_address" in data:
            server_address.store(
                server.id,
                server_address.parse_lines(data["external_urls_by_address"]),
            )
        # Universal options (work for all server types)
        server.allow_downloads = bool(data.get("allow_downloads"))
        server.allow_live_tv = bool(data.get("allow_live_tv"))
        server.allow_mobile_uploads = bool(data.get("allow_mobile_uploads"))
        server.hide_users_from_login = bool(data.get("hide_users_from_login"))
        # update libraries
        chosen = request.form.getlist("libraries")
        if chosen:
            for lib in Library.query.filter_by(server_id=server.id):
                lib.enabled = lib.external_id in chosen
        db.session.commit()
        # The URL or key can have changed: the next sync and health check
        # must use the new values.
        invalidate_server_caches(server.id)
        return redirect(url_for("media_servers.list_servers"))
    # GET → modal
    return render_template(
        "modals/edit-server.html",
        server=server,
        external_urls_by_address=server_address.as_lines(server.id),
        error="",
        server_types=server_type_choices(server.server_type),
    )


@media_servers_bp.route("/", methods=["DELETE"])
@login_required
def delete_server():
    """Delete a media server and all its dependent records.

    Cascade deletes (via foreign key constraints) will automatically remove:
    - Users (User.server_id)
    - Libraries (Library.server_id)
    - ExpiredUsers (ExpiredUser.server_id)
    - ActivitySessions (ActivitySession.server_id)
    - HistoricalImportJobs (HistoricalImportJob.server_id)

    SET NULL (via foreign key constraints) will preserve:
    - Invitations (Invitation.server_id will be set to NULL)
    """
    server_id = request.args.get("delete", type=int)
    if server_id is not None:
        server = MediaServer.query.get(server_id)
        if server:
            left_out_accounts.clear(server.id)
            server_address.store(server.id, {})
            # Manually clear dependent rows to avoid legacy FK RESTRICT schemas on SQLite
            session_ids = select(ActivitySession.id).where(
                ActivitySession.server_id == server.id
            )
            db.session.execute(
                delete(ActivitySnapshot).where(
                    ActivitySnapshot.session_id.in_(session_ids)
                )
            )
            db.session.execute(
                delete(ActivitySession).where(ActivitySession.server_id == server.id)
            )
            db.session.execute(
                delete(HistoricalImportJob).where(
                    HistoricalImportJob.server_id == server.id
                )
            )
            db.session.execute(
                delete(Connection).where(Connection.media_server_id == server.id)
            )
            db.session.execute(delete(Library).where(Library.server_id == server.id))
            db.session.execute(
                delete(ExpiredUser).where(ExpiredUser.server_id == server.id)
            )
            db.session.execute(delete(User).where(User.server_id == server.id))
            cwng_unseen.forget_server(server.id)
            # Clear invitation association rows pointing to this server
            db.session.execute(
                update(invitation_users)
                .where(invitation_users.c.server_id == server.id)
                .values(server_id=None)
            )
            db.session.execute(
                delete(invitation_servers).where(
                    invitation_servers.c.server_id == server.id
                )
            )
            # Remove invitations tied to this server (primary or multi-server)
            invitations = Invitation.query.filter(
                db.or_(
                    Invitation.server_id == server.id,
                    Invitation.servers.any(id=server.id),
                )
            ).all()
            for invite in invitations:
                # Ensure association rows are cleared in case legacy FKs don't cascade
                invite.servers = []
                invite.libraries = []
                invite.users = []
                db.session.delete(invite)
            # Database CASCADE constraints handle all dependent records automatically
            db.session.delete(server)
            db.session.commit()
            invalidate_server_caches(server_id)
    if request.headers.get("HX-Request"):
        servers = MediaServer.query.order_by(MediaServer.name).all()
        return render_template("settings/servers.html", servers=servers)
    return redirect(url_for("media_servers.list_servers"))


# -------------------------- NEW ENDPOINT ---------------------------
# Quick connectivity check for a given server. Returns {connected: bool, error: str}
# This is used by the settings UI to display real-time connection status on page load.


@media_servers_bp.get("/<int:server_id>/ping")
@login_required
def ping_server(server_id):
    """Return JSON reflecting whether a media server is currently reachable."""
    server = MediaServer.query.get_or_404(server_id)

    # The stored key as it is: the media clients use it without a change.
    ok, error_msg = check_server_connection(
        server.server_type, server.url, server.api_key or ""
    )

    # If HTMX request, return a badge HTML snippet so it can replace itself.
    if request.headers.get("HX-Request"):
        return render_template("servers/_ping_badge.html", ok=ok, error_msg=error_msg)

    # Non-HTMX fallback (e.g., API call)
    return jsonify({"connected": ok, "error": error_msg if not ok else None})


# -------------------------- STATISTICS ENDPOINTS ---------------------------


@media_servers_bp.get("/<int:server_id>/statistics")
@login_required
def get_server_statistics(server_id):
    """Return comprehensive statistics for a specific media server."""
    server = MediaServer.query.get_or_404(server_id)

    try:
        # Import the service to get the appropriate client
        from app.services.media.service import get_media_client

        client = get_media_client(server.server_type, media_server=server)
        if not client:
            return jsonify(
                {"error": f"No client available for server type: {server.server_type}"}
            ), 400

        stats = client.statistics()
        stats["server_name"] = server.name
        stats["server_type"] = server.server_type
        stats["server_id"] = server.id

        return jsonify(stats)

    except Exception as e:
        return jsonify(
            {
                "error": f"Failed to get statistics: {e!s}",
                "server_name": server.name,
                "server_type": server.server_type,
                "server_id": server.id,
            }
        ), 500


@media_servers_bp.get("/<int:server_id>/health")
@login_required
def get_server_health(server_id):
    """Return lightweight health statistics without triggering user sync."""
    server = MediaServer.query.get_or_404(server_id)

    try:
        # Import the service to get the appropriate client
        from app.services.media.service import get_media_client

        client = get_media_client(server.server_type, media_server=server)
        if not client:
            return jsonify(
                {"error": f"No client available for server type: {server.server_type}"}
            ), 400

        # Use the new lightweight readonly statistics method, with short
        # timeouts so that an offline server fails fast.
        client.timeout = HEALTH_TIMEOUT
        stats = client.get_readonly_statistics()
        stats["server_name"] = server.name
        stats["server_type"] = server.server_type
        stats["server_id"] = server.id

        return jsonify(stats)

    except Exception as e:
        return jsonify(
            {
                "error": f"Failed to get health statistics: {e!s}",
                "server_name": server.name,
                "server_type": server.server_type,
                "server_id": server.id,
                "user_stats": {"total_users": 0, "active_sessions": 0},
                "server_stats": {"version": "Unknown", "transcoding_sessions": 0},
                "library_stats": {},
                "content_stats": {},
            }
        ), 500


@media_servers_bp.get("/statistics/all")
@login_required
def get_all_statistics():
    """Return statistics for all configured media servers."""
    servers = MediaServer.query.all()
    all_stats = {}

    for server in servers:
        # Extract server data before making client calls to avoid session corruption
        server_data = {
            "id": server.id,
            "name": server.name,
            "server_type": server.server_type,
        }

        try:
            from app.services.media.service import get_media_client

            client = get_media_client(server_data["server_type"], media_server=server)
            if client:
                stats = client.statistics()
                stats["server_name"] = server_data["name"]
                stats["server_type"] = server_data["server_type"]
                stats["server_id"] = server_data["id"]
                all_stats[server_data["id"]] = stats
            else:
                all_stats[server_data["id"]] = {
                    "error": f"No client available for server type: {server_data['server_type']}",
                    "server_name": server_data["name"],
                    "server_type": server_data["server_type"],
                    "server_id": server_data["id"],
                }
        except Exception as e:
            all_stats[server_data["id"]] = {
                "error": f"Failed to get statistics: {e!s}",
                "server_name": server_data["name"],
                "server_type": server_data["server_type"],
                "server_id": server_data["id"],
            }

    return jsonify(all_stats)


@media_servers_bp.get("/statistics/<server_type>")
@login_required
def get_statistics_by_type(server_type):
    """Return statistics for all servers of a specific type."""
    servers = MediaServer.query.filter_by(server_type=server_type).all()

    if not servers:
        return jsonify({"error": f"No servers found of type: {server_type}"}), 404

    type_stats = {}

    for server in servers:
        # Extract server data before making client calls to avoid session corruption
        server_data = {
            "id": server.id,
            "name": server.name,
            "server_type": server.server_type,
        }

        try:
            from app.services.media.service import get_media_client

            client = get_media_client(server_data["server_type"], media_server=server)
            if client:
                stats = client.statistics()
                stats["server_name"] = server_data["name"]
                stats["server_type"] = server_data["server_type"]
                stats["server_id"] = server_data["id"]
                type_stats[server_data["id"]] = stats
            else:
                type_stats[server_data["id"]] = {
                    "error": f"No client available for server type: {server_data['server_type']}",
                    "server_name": server_data["name"],
                    "server_type": server_data["server_type"],
                    "server_id": server_data["id"],
                }
        except Exception as e:
            type_stats[server_data["id"]] = {
                "error": f"Failed to get statistics: {e!s}",
                "server_name": server_data["name"],
                "server_type": server_data["server_type"],
                "server_id": server_data["id"],
            }

    return jsonify(type_stats)


@media_servers_bp.get("/health/all")
@login_required
def get_all_health():
    """Return lightweight health statistics for all servers without triggering user sync.

    The servers are checked in parallel, and the results are cached for a
    short time (see ``get_all_server_health``).
    """
    return jsonify(get_all_server_health())
