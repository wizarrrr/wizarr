"""Add the "Public guide" switch of a wizard bundle

A public bundle is a setup guide that everyone can read when "Protect Wizard
Access" is off (#1579). The server default is false, so each existing bundle
stays private after the upgrade: the admin must turn the switch on.

Revision ID: 20261223_bundle_is_public
Revises: 20261221_admin_whats_new_seen
Create Date: 2026-12-23 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261223_bundle_is_public"
down_revision = "20261221_admin_whats_new_seen"
branch_labels = None
depends_on = None

TABLE = "wizard_bundle"
COLUMN = "is_public"


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns(TABLE)
    return any(c["name"] == COLUMN for c in columns)


def upgrade():
    # SQLite has no transactional DDL. A failed batch rebuild of this table
    # leaves the temporary table, which blocks the next rebuild.
    op.execute(f"DROP TABLE IF EXISTS _alembic_tmp_{TABLE}")

    # A plain ALTER TABLE ADD COLUMN does not rebuild the table, so the rows
    # of wizard_bundle_step and the bundle of each invitation stay. The
    # constant default lets SQLite and PostgreSQL add a NOT NULL column.
    if not _has_column():
        op.add_column(
            TABLE,
            sa.Column(COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade():
    op.execute(f"DROP TABLE IF EXISTS _alembic_tmp_{TABLE}")
    if not _has_column():
        return

    # SQLite batch mode rebuilds the table to drop a column. Disable FK
    # enforcement so that the DROP TABLE does not delete the bundle steps.
    conn = op.get_bind()
    is_sqlite = conn.dialect.name == "sqlite"
    if is_sqlite:
        conn.execute(sa.text("PRAGMA foreign_keys=OFF"))
    try:
        with op.batch_alter_table(TABLE, schema=None) as batch_op:
            batch_op.drop_column(COLUMN)
    finally:
        if is_sqlite:
            conn.execute(sa.text("PRAGMA foreign_keys=ON"))
