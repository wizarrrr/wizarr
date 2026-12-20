"""The "What's new" dialog of the admin shell (app/services/whats_new.py).

admin.html has the empty dialog. The shell loads its content with htmx on a
full page load when the admin has not closed the latest edition, and the
"What's new" link of the account menu loads it at any time. A close of the
dialog posts the edition to /whats-new/seen.
"""

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.services import whats_new
from app.services.update_check import get_app_version

whats_new_bp = Blueprint("whats_new", __name__, url_prefix="/whats-new")


@whats_new_bp.route("")
@login_required
def dialog():
    """The content of the dialog: the cards of the latest edition."""
    edition = whats_new.latest()
    if not request.headers.get("HX-Request") or edition is None:
        return redirect(url_for("admin.dashboard"))
    return render_template(
        "whats_new/dialog.html",
        edition=edition,
        pending=whats_new.pending_for(current_user) is not None,
        release_notes_url=whats_new.release_notes_url(get_app_version()),
    )


@whats_new_bp.route("/seen", methods=["POST"])
@login_required
def seen():
    """Keep that the admin closed the edition, for each browser."""
    if not whats_new.mark_seen(current_user, request.form.get("edition", "")):
        abort(400)
    return "", 204
