"""Security headers that are safe on every response.

* X-Content-Type-Options: nosniff — the browser uses the Content-Type as
  sent and does not guess a different type (for example HTML or script from
  an uploaded or proxied file).
* Referrer-Policy: strict-origin-when-cross-origin — another site gets only
  the origin, not the full URL. Wizarr URLs can contain invite codes
  (/j/<code>). Same-origin requests keep the full referrer.

A response that already has one of these headers keeps its value. Frame
headers are not set: showing Wizarr in a frame (for example from a dashboard)
is supported, see docs/getting-started/reverse-proxy.md.
"""

DEFAULT_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


def init_headers(app):
    @app.after_request
    def _add_security_headers(response):
        for name, value in DEFAULT_HEADERS.items():
            response.headers.setdefault(name, value)
        return response
