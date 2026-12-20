import re

from flask import (
    Blueprint,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import login_required

from app.extensions import db
from app.models import Notification
from app.services.notifications import (  # your existing helpers
    _apprise,
    _discord,
    _notifiarr,
    _ntfy,
    _pushover,
    _telegram,
)
from app.services.outbound import url_error

notify_bp = Blueprint("notify", __name__, url_prefix="/settings/notifications")

# Agent types whose "url" field is an http(s) URL. An Apprise URL has its own
# schemes (discord://, json://, ...), so only its hosts are checked.
_HTTP_URL_TYPES = {"discord", "ntfy", "notifiarr", "telegram"}


def _url_error(form: dict) -> str | None:
    """Return the reason the agent URL is refused, or None if it is allowed."""
    url = form.get("url") or ""
    if form["type"] in _HTTP_URL_TYPES and url:
        return url_error(url)
    if form["type"] == "apprise":
        for apprise_url in re.split(r"[\s,]+", url.strip()):
            if apprise_url and (problem := url_error(apprise_url, check_scheme=False)):
                return problem
    return None


@notify_bp.route("/", methods=["GET"])
@login_required
def list_agents():
    # replace peewee .select() with SQLAlchemy .query.all()
    agents = Notification.query.all()
    return render_template("settings/notifications.html", agents=agents)


@notify_bp.route("/create", methods=["GET", "POST"])
@login_required
def create():
    if request.method == "POST":
        # Collect selected events from checkboxes
        events = []
        if request.form.get("event_user_joined"):
            events.append("user_joined")
        if request.form.get("event_update_available"):
            events.append("update_available")

        form = {
            "name": request.form.get("name"),
            "url": request.form.get("url"),
            "type": request.form.get("notification_service"),
            "username": request.form.get("username") or None,
            "password": request.form.get("password") or None,
            "channel_id": request.form.get("channel_id") or None,
            "telegram_bot_token": request.form.get("telegram_bot_token") or None,
            "telegram_chat_id": request.form.get("telegram_chat_id") or None,
            "pushover_user_key": request.form.get("pushover_user_key") or None,
            "pushover_api_token": request.form.get("pushover_api_token") or None,
            "notification_events": ",".join(events)
            if events
            else "user_joined,update_available",
        }

        if problem := _url_error(form):
            resp = make_response(
                render_template("modals/create-notification-agent.html", error=problem)
            )
            resp.headers["HX-Retarget"] = "#create-agent-body"
            return resp

        # test the connection
        ok = False
        if form["type"] == "discord":
            url = form.get("url")
            if url:
                ok = _discord("Wizarr test message", url, "Test Notification")
        elif form["type"] == "ntfy":
            url = form.get("url")
            if url:
                ok = _ntfy(
                    "Wizarr test message",
                    "Wizarr",
                    "tada",
                    url,
                    form["username"],
                    form["password"],
                )
        elif form["type"] == "apprise":
            url = form.get("url")
            if url:
                ok = _apprise("Wizarr test message", "Wizarr", "tada", url)
        elif form["type"] == "notifiarr":
            url = form.get("url")
            channel_id_raw = form.get("channel_id")

            if url and channel_id_raw:
                channel_id = int(channel_id_raw)
                ok = _notifiarr(
                    "Connection established. You will now receive notifications in this channel.",
                    "Test successful!",
                    url,
                    channel_id,
                )
        elif form["type"] == "telegram":
            url = form.get("url")
            telegram_bot_token = form.get("telegram_bot_token")
            telegram_chat_id = form.get("telegram_chat_id")

            if url and telegram_bot_token and telegram_chat_id:
                ok = _telegram(
                    "Wizarr test message",
                    "Wizarr",
                    url,
                    telegram_bot_token,
                    telegram_chat_id,
                )
        elif form["type"] == "pushover":
            pushover_user_key = form.get("pushover_user_key")
            pushover_api_token = form.get("pushover_api_token")

            if pushover_user_key and pushover_api_token:
                ok = _pushover(
                    "Wizarr test message",
                    "Test Notification",
                    pushover_user_key,
                    pushover_api_token,
                )

        if ok:
            # from Notification.create(**form) to SQLAlchemy ORM
            agent = Notification(**form)
            db.session.add(agent)
            db.session.commit()
            return redirect(url_for(".list_agents"))

        # on failure, re-render the HTMX modal with an error
        resp = make_response(
            render_template(
                "modals/create-notification-agent.html",
                error="Could not connect – check URL / credentials.",
            )
        )
        resp.headers["HX-Retarget"] = "#create-agent-body"
        return resp

    # GET → just render the modal
    return render_template("modals/create-notification-agent.html")


@notify_bp.route("/edit/<int:agent_id>", methods=["GET", "POST"])
@login_required
def edit(agent_id):
    agent = db.get_or_404(Notification, agent_id)

    if request.method == "POST":
        # Collect selected events from checkboxes
        events = []
        if request.form.get("event_user_joined"):
            events.append("user_joined")
        if request.form.get("event_update_available"):
            events.append("update_available")

        form = {
            "name": request.form.get("name"),
            "url": request.form.get("url"),
            "type": request.form.get("notification_service"),
            "username": request.form.get("username") or None,
            "password": request.form.get("password") or None,
            "channel_id": request.form.get("channel_id") or None,
            "telegram_bot_token": request.form.get("telegram_bot_token") or None,
            "telegram_chat_id": request.form.get("telegram_chat_id") or None,
            "pushover_user_key": request.form.get("pushover_user_key") or None,
            "pushover_api_token": request.form.get("pushover_api_token") or None,
            "notification_events": ",".join(events)
            if events
            else "user_joined,update_available",
        }

        if problem := _url_error(form):
            resp = make_response(
                render_template(
                    "modals/edit-notification-agent.html", agent=agent, error=problem
                )
            )
            resp.headers["HX-Retarget"] = "#edit-agent-body"
            return resp

        # test the connection
        ok = False
        if form["type"] == "discord":
            url = form.get("url")
            if url:
                ok = _discord("Wizarr test message", url, "Test Notification")
        elif form["type"] == "ntfy":
            url = form.get("url")
            if url:
                ok = _ntfy(
                    "Wizarr test message",
                    "Wizarr",
                    "tada",
                    url,
                    form["username"],
                    form["password"],
                )
        elif form["type"] == "apprise":
            url = form.get("url")
            if url:
                ok = _apprise("Wizarr test message", "Wizarr", "tada", url)
        elif form["type"] == "notifiarr":
            url = form.get("url")
            channel_id_raw = form.get("channel_id")

            if url and channel_id_raw:
                channel_id = int(channel_id_raw)
                ok = _notifiarr(
                    "Connection established. You will now receive notifications in this channel.",
                    "Test successful!",
                    url,
                    channel_id,
                )
        elif form["type"] == "telegram":
            url = form.get("url")
            telegram_bot_token = form.get("telegram_bot_token")
            telegram_chat_id = form.get("telegram_chat_id")

            if url and telegram_bot_token and telegram_chat_id:
                ok = _telegram(
                    "Wizarr test message",
                    "Wizarr",
                    url,
                    telegram_bot_token,
                    telegram_chat_id,
                )
        elif form["type"] == "pushover":
            pushover_user_key = form.get("pushover_user_key")
            pushover_api_token = form.get("pushover_api_token")

            if pushover_user_key and pushover_api_token:
                ok = _pushover(
                    "Wizarr test message",
                    "Test Notification",
                    pushover_user_key,
                    pushover_api_token,
                )

        if ok:
            # Update the agent with new values
            agent.name = form["name"]
            agent.url = form["url"]
            agent.type = form["type"]
            agent.username = form["username"]
            agent.password = form["password"]
            agent.channel_id = form["channel_id"]
            agent.telegram_bot_token = form["telegram_bot_token"]
            agent.telegram_chat_id = form["telegram_chat_id"]
            agent.pushover_user_key = form["pushover_user_key"]
            agent.pushover_api_token = form["pushover_api_token"]
            agent.notification_events = form["notification_events"]
            db.session.commit()
            return redirect(url_for(".list_agents"))

        # on failure, re-render the HTMX modal with an error
        resp = make_response(
            render_template(
                "modals/edit-notification-agent.html",
                agent=agent,
                error="Could not connect – check URL / credentials.",
            )
        )
        resp.headers["HX-Retarget"] = "#edit-agent-body"
        return resp

    # GET → just render the modal
    return render_template("modals/edit-notification-agent.html", agent=agent)


@notify_bp.route("/", methods=["DELETE"])
@login_required
def delete_agent():
    agent_id = request.args.get("delete")
    if agent_id:
        # replace peewee delete().where(...).execute()
        (Notification.query.filter_by(id=agent_id).delete(synchronize_session=False))
        db.session.commit()
    # The page swaps the list in again (htmx does not swap a 204 response).
    return list_agents()
