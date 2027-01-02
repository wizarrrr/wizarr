"""Wizarr Cloud: an idea for an optional paid service. Nothing is built or sold.

Wizarr only links to a page about the idea: in the setup wizard
(/setup/cloud) and in "What's new". The admin opens the link in a new tab.
Wizarr sends nothing to that site and loads nothing from it, and the link
has no data of the admin: ``from`` only names the place of the link.

Give each link ``target="_blank" rel="noopener noreferrer"``: the address of
the admin's own server must not reach the other site.
"""

from typing import Literal

CLOUD_URL = "https://wizarr.dev/cloud"


def cloud_link(source: Literal["setup", "whats-new"]) -> str:
    return f"{CLOUD_URL}?from={source}"
