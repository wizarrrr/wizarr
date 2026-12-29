"""The official apps of the media servers: one table for all of Wizarr.

The "Get the app" block of the guide (wizard_widgets.py), the done page and
the emails to guests use it.

Each address comes from the download page or the documentation of the
project. Before you add or change one, find it there and open it. A device
without an official app has no address here: never guess a store address.
Apple addresses have no country, so that the store of the guest opens.
"""

from __future__ import annotations

from dataclasses import dataclass

from flask_babel import lazy_gettext as _l
from flask_babel.speaklater import LazyString

_PLEX_APPLE = "https://apps.apple.com/app/plex/id383457673"
_PLEX_ANDROID = "https://play.google.com/store/apps/details?id=com.plexapp.android"
# The page selects the computer with "cat" and "plat". It ignores the
# "platform" of the links on its own site.
_PLEX_COMPUTER = (
    "https://www.plex.tv/media-server-downloads/?cat=plex+desktop&plat={}#plex-app"
)
_PLEX_SMART_TV = (
    "https://support.plex.tv/articles/204080173-which-smart-tv-models-are-supported/"
)
_JELLYFIN_APPLE = "https://apps.apple.com/app/jellyfin-mobile/id1480192618"
_JELLYFIN_COMPUTER = "https://github.com/jellyfin/jellyfin-desktop/releases"
_EMBY_APPLE = "https://apps.apple.com/app/emby/id992180193"
_EMBY_WINDOWS = "https://apps.microsoft.com/detail/9NBLGGH4T70L"

# Server type -> device -> address. "all" is the page with all the apps.
APP_LINKS: dict[str, dict[str, str]] = {
    "plex": {
        "all": "https://www.plex.tv/apps-devices/",
        "iphone": _PLEX_APPLE,
        "ipad": _PLEX_APPLE,
        "android": _PLEX_ANDROID,
        "apple_tv": _PLEX_APPLE,
        "android_tv": _PLEX_ANDROID,
        "fire_tv": "https://www.amazon.com/Plex-Inc-for-Android/dp/B004Y1WCDE",
        "roku": "https://channelstore.roku.com/details/13535/plex",
        "samsung": _PLEX_SMART_TV,
        "lg": _PLEX_SMART_TV,
        "xbox": "https://apps.microsoft.com/detail/9NBLGGH3ZZVF",
        "playstation": "https://support.plex.tv/articles/categories/playstation/",
        "windows": _PLEX_COMPUTER.format("windows"),
        "mac": _PLEX_COMPUTER.format("macos"),
        "linux": _PLEX_COMPUTER.format("linux"),
    },
    "jellyfin": {
        "all": "https://jellyfin.org/downloads/clients/",
        "iphone": _JELLYFIN_APPLE,
        "ipad": _JELLYFIN_APPLE,
        "android": "https://play.google.com/store/apps/details?id=org.jellyfin.mobile",
        "apple_tv": "https://apps.apple.com/app/swiftfin/id1604098728",
        "android_tv": "https://play.google.com/store/apps/details?id=org.jellyfin.androidtv",
        "fire_tv": "https://www.amazon.com/gp/aw/d/B07TX7Z725",
        "roku": "https://channelstore.roku.com/details/592369/jellyfin",
        "samsung": "https://www.samsung.com/us/tvs/smart-tv/samsung-tv-apps-detail/?appId=3202007021208",
        "lg": "https://us.lgappstv.com/main/tvapp/detail?appId=1030579",
        "xbox": "https://apps.microsoft.com/detail/9P2DRTG62QF8",
        "windows": _JELLYFIN_COMPUTER,
        "mac": _JELLYFIN_COMPUTER,
        "linux": _JELLYFIN_COMPUTER,
    },
    "emby": {
        "all": "https://emby.media/download.html",
        "iphone": _EMBY_APPLE,
        "ipad": _EMBY_APPLE,
        "android": "https://play.google.com/store/apps/details?id=com.mb.android",
        "apple_tv": "https://emby.media/emby-for-appletv.html",
        "android_tv": "https://play.google.com/store/apps/details?id=tv.emby.embyatv",
        "fire_tv": "https://www.amazon.com/Emby-for-Fire-TV/dp/B00VVJKTW8",
        "roku": "https://channelstore.roku.com/details/904d20cb3bd4aa340a35aa9c83c9a128/emby",
        "samsung": "https://emby.media/emby-for-samsung-smart-tv.html",
        "lg": "https://emby.media/emby-for-lg-smart-tv.html",
        "xbox": _EMBY_WINDOWS,
        "windows": _EMBY_WINDOWS,
        "mac": _EMBY_APPLE,
        "linux": "https://emby.media/emby-theater-linux.html",
    },
    "audiobookshelf": {"all": "https://www.audiobookshelf.org/"},
}

# The devices in the order of the page. Product names are not translated.
_GROUPS: tuple[tuple[str, LazyString, dict[str, str | LazyString]], ...] = (
    (
        "phone",
        _l("Phone and tablet"),
        {"iphone": "iPhone", "ipad": "iPad", "android": _l("Android phone or tablet")},
    ),
    (
        "tv",
        _l("TV"),
        {
            "samsung": _l("Samsung TV"),
            "lg": _l("LG TV"),
            "android_tv": _l("Google TV or Android TV"),
            "apple_tv": "Apple TV",
            "fire_tv": "Fire TV",
            "roku": "Roku",
            "xbox": "Xbox",
            "playstation": "PlayStation",
        },
    ),
    (
        "computer",
        _l("Computer"),
        {
            "windows": _l("Windows computer"),
            "mac": "Mac",
            "linux": _l("Linux computer"),
        },
    ),
)
# An app that has another name than its server.
_APP_NAMES = {("jellyfin", "apple_tv"): "Swiftfin"}


@dataclass(frozen=True)
class Device:
    key: str
    label: str | LazyString
    url: str
    app_name: str | None = None


@dataclass(frozen=True)
class DeviceGroup:
    key: str
    label: LazyString
    devices: tuple[Device, ...]


def device_groups(server_type: str) -> list[DeviceGroup]:
    """The devices that have an official app for this server type."""
    links = APP_LINKS.get(server_type, {})
    groups = []
    for group, group_label, labels in _GROUPS:
        devices = tuple(
            Device(key, label, links[key], _APP_NAMES.get((server_type, key)))
            for key, label in labels.items()
            if key in links
        )
        if devices:
            groups.append(DeviceGroup(group, group_label, devices))
    return groups


def all_apps_url(server_type: str | None) -> str | None:
    """The page of the project with all its apps, or None."""
    return APP_LINKS.get(server_type or "", {}).get("all")
