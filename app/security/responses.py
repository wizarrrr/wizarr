"""The response for a request that Wizarr refuses (bad CSRF token, rate limit)."""

from flask import jsonify, render_template, request
from markupsafe import Markup

# static/js/request-guard.js shows the message of an htmx response that has
# this header. htmx does not swap a 4xx response, so without it the click
# has no visible result.
ERROR_HEADER = "X-Wizarr-Request-Error"


def wants_json() -> bool:
    """Return True when the caller is a fetch() call that reads JSON."""
    if request.is_json:
        return True
    accept = request.accept_mimetypes
    return accept.best == "application/json" or (
        accept["application/json"] > accept["text/html"]
    )


def refused(
    status: int,
    *,
    kind: str,
    message: str,
    template: str,
    headers: dict[str, str] | None = None,
    **context,
):
    """Return *message* in the form that the caller can show.

    * htmx request: a small fragment. request-guard.js shows it in a banner.
    * fetch() that reads JSON: ``{"error": message, "reason": kind}``.
    * other requests: the full error page *template*.
    """
    headers = {**(headers or {}), ERROR_HEADER: kind}

    if request.headers.get("HX-Request"):
        body = Markup('<div data-request-error="{}">{}</div>').format(kind, message)
        return body, status, headers

    if wants_json():
        return jsonify(error=message, reason=kind), status, headers

    return (
        render_template(template, message=message, back_url=back_url(), **context),
        status,
        headers,
    )


def back_url() -> str:
    """The page to go back to: the referrer when it is on this site, else /."""
    referrer = request.referrer or ""
    host_url = request.host_url
    if referrer.startswith(host_url):
        return referrer
    return "/"
