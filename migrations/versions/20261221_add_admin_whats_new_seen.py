"""Add the last "What's new" edition that each admin closed

The existing admin accounts keep NULL: on the first admin page after the
upgrade, they see the "Welcome to the new Wizarr" dialog one time. The
model gives new accounts the latest edition (app/services/whats_new.py), so
a new install does not show it.

Revision ID: 20261221_admin_whats_new_seen
Revises: 20261220_scrub_artwork_creds
Create Date: 2026-12-21 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261221_admin_whats_new_seen"
down_revision = "20261220_scrub_artwork_creds"
branch_labels = None
depends_on = None

COLUMN = "whats_new_seen"


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns("admin_account")
    return any(c["name"] == COLUMN for c in columns)


def upgrade():
    # SQLite has no transactional DDL. A failed batch rebuild of this table
    # leaves the temporary table, which blocks the next rebuild.
    op.execute("DROP TABLE IF EXISTS _alembic_tmp_admin_account")

    # A plain ALTER TABLE ADD COLUMN does not rebuild the table, so the rows
    # that reference admin_account stay. No server default: the existing
    # rows must stay NULL.
    if not _has_column():
        op.add_column("admin_account", sa.Column(COLUMN, sa.String(), nullable=True))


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
