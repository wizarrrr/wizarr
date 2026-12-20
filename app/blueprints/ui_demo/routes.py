"""Components demo page for admins (docs/ui-conventions.md).

The page shows each macro of app/templates/components/ in the light and the
dark theme. It is not in the navigation, it only reads, and it needs an admin
session, so it is harmless in production.
"""

from flask import Blueprint, render_template
from flask_login import login_required

ui_demo_bp = Blueprint("ui_demo", __name__)


@ui_demo_bp.route("/admin/_components")
@login_required
def components() -> str:
    return render_template("admin/components_demo.html")


@ui_demo_bp.route("/admin/_components/dialog")
@login_required
def dialog() -> str:
    """The fragment that the htmx dialog example loads."""
    return render_template("admin/components_demo_dialog.html")
