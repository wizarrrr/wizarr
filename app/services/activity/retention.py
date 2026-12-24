"""The setting for how long Wizarr keeps the activity history."""

from __future__ import annotations

from app.extensions import db
from app.models import Settings

ACTIVITY_RETENTION_SETTING = "activity_retention_days"
KEEP_FOREVER = 0
DEFAULT_RETENTION_DAYS = 90
RETENTION_CHOICES = (DEFAULT_RETENTION_DAYS, 365, 730, KEEP_FOREVER)

_DAYS_BY_VALUE = {str(days): days for days in RETENTION_CHOICES}


def parse_retention_days(value: str | None) -> int | None:
    """The period that *value* names, or None when it names no choice."""
    return _DAYS_BY_VALUE.get(str(value).strip())


def get_activity_retention_days() -> int:
    """The number of days to keep, or KEEP_FOREVER.

    A missing or unknown value gives the default. A database error goes to the
    caller: the default could delete history that the admin wants to keep.
    """
    setting = Settings.query.filter_by(key=ACTIVITY_RETENTION_SETTING).first()
    days = parse_retention_days(setting.value) if setting else None
    return DEFAULT_RETENTION_DAYS if days is None else days


def set_activity_retention_days(days: int) -> None:
    """Store one of RETENTION_CHOICES."""
    setting = Settings.query.filter_by(key=ACTIVITY_RETENTION_SETTING).first()
    if setting is None:
        setting = Settings(key=ACTIVITY_RETENTION_SETTING)
        db.session.add(setting)
    setting.value = str(days)
    db.session.commit()
