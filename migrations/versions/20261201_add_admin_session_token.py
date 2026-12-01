"""Add a session token to admin accounts

The session identity of an admin is "<id>:<session token>". A new token ends
the other sessions and remember cookies of the account. Each existing account
gets its own random token.

Revision ID: 20261201_admin_session_token
Revises: 20261201_clear_legacy_admin_password
Create Date: 2026-12-01 00:00:01.000000

"""

import secrets

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261201_admin_session_token"
down_revision = "20261201_clear_legacy_admin_password"
branch_labels = None
depends_on = None

COLUMN = "session_token"


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns("admin_account")
    return any(c["name"] == COLUMN for c in columns)


def upgrade():
    # SQLite has no transactional DDL. A failed batch rebuild of this table
    # leaves the temporary table, which blocks the next rebuild.
    op.execute("DROP TABLE IF EXISTS _alembic_tmp_admin_account")

    # A plain ALTER TABLE ADD COLUMN does not rebuild the table, so the rows
    # that reference admin_account stay.
    if not _has_column():
        op.add_column("admin_account", sa.Column(COLUMN, sa.String(), nullable=True))

    conn = op.get_bind()
    ids = conn.execute(
        sa.text("SELECT id FROM admin_account WHERE session_token IS NULL")
    ).scalars()
    for account_id in list(ids):
        conn.execute(
            sa.text("UPDATE admin_account SET session_token = :token WHERE id = :id"),
            {"token": secrets.token_hex(16), "id": account_id},
        )


def downgrade():
    op.execute("DROP TABLE IF EXISTS _alembic_tmp_admin_account")
    if not _has_column():
        return

    # SQLite batch mode rebuilds the table to drop a column. Disable FK
    # enforcement so that the DROP TABLE does not delete the child rows.
    conn = op.get_bind()
    is_sqlite = conn.dialect.name == "sqlite"
    if is_sqlite:
        conn.execute(sa.text("PRAGMA foreign_keys=OFF"))
    try:
        with op.batch_alter_table("admin_account", schema=None) as batch_op:
            batch_op.drop_column(COLUMN)
    finally:
        if is_sqlite:
            conn.execute(sa.text("PRAGMA foreign_keys=ON"))
