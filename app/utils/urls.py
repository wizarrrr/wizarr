"""Checks for the URLs that pages link to."""


def http_url(url: str | None) -> str | None:
    """Return *url* without outer spaces if it is an http or https URL.

    Return None for any other value. A link with another scheme
    (javascript:, data:) runs code when someone clicks it, and an admin can
    store any text as a server or connection URL.
    """
    if not url:
        return None
    url = url.strip()
    return url if url.lower().startswith(("http://", "https://")) else None
