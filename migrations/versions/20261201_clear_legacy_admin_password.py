"""Remove the legacy admin password from the settings table

Setup copied the password hash of the first admin into the ``admin_password``
setting. The sign-in no longer reads it, and AdminAccount keeps the password.

An install that still has only the legacy admin (the settings rows and no
admin_account row) gets an AdminAccount from the settings first, so that its
admin can still sign in.

Revision ID: 20261201_clear_legacy_admin_password
Revises: 20261013_plex_invite_restrictions
Create Date: 2026-12-01 00:00:00.000000

"""

import datetime

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261201_clear_legacy_admin_password"
down_revision = "20261013_plex_invite_restrictions"
branch_labels = None
depends_on = None


def _setting(conn, key: str) -> str | None:
    return conn.execute(
        sa.text("SELECT value FROM settings WHERE key = :key"), {"key": key}
    ).scalar()


def upgrade():
    conn = op.get_bind()
    username = _setting(conn, "admin_username")
    password_hash = _setting(conn, "admin_password")
    has_admin = conn.execute(sa.text("SELECT 1 FROM admin_account LIMIT 1")).first()
    if username and password_hash and not has_admin:
        conn.execute(
            sa.text(
                "INSERT INTO admin_account (username, password_hash, created_at) "
                "VALUES (:username, :password_hash, :created_at)"
            ),
            {
                "username": username,
                "password_hash": password_hash,
                "created_at": datetime.datetime.now(datetime.UTC).replace(tzinfo=None),
            },
        )

    op.execute("DELETE FROM settings WHERE key = 'admin_password'")


def downgrade():
    # The password hash cannot come back. Older releases read this row on a
    # failed sign-in, so give them an empty value that matches no password.
    conn = op.get_bind()
    row = conn.execute(
        sa.text("SELECT value FROM settings WHERE key = 'admin_password'")
    ).first()
    if row is None:
        conn.execute(
            sa.text("INSERT INTO settings (key, value) VALUES ('admin_password', '')")
        )
    elif row.value is None:
        conn.execute(
            sa.text("UPDATE settings SET value = '' WHERE key = 'admin_password'")
        )
