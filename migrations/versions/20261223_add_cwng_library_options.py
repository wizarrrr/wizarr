"""Store Calibre-Web NextGen library mode and auto-add on each user

GET /user/<id> reads only the database, so the person page cannot ask
CWNG. Other per-user server options (allow_downloads, allow_live_tv,
allow_camera_upload) already live on dedicated columns. The JSON library
fields are a library-access cache and the user sync overwrites them.
Existing rows stay NULL until the next user sync.

Revision ID: 20261223_cwng_library_options
Revises: 20261221_admin_whats_new_seen
Create Date: 2026-12-23 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261223_cwng_library_options"
down_revision = "20261221_admin_whats_new_seen"
branch_labels = None
depends_on = None

COLUMNS = (
    ("cwng_library_mode", sa.String()),
    ("cwng_auto_add_new_books", sa.Boolean()),
)


def _column_names() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("user")}


def upgrade():
    # SQLite has no transactional DDL. A failed batch rebuild of this table
    # leaves the temporary table, which blocks the next rebuild.
    op.execute("DROP TABLE IF EXISTS _alembic_tmp_user")

    # A plain ALTER TABLE ADD COLUMN does not rebuild the table, so the rows
    # that reference user stay. No server default: the existing rows stay NULL.
    existing = _column_names()
    for name, column_type in COLUMNS:
        if name not in existing:
            op.add_column("user", sa.Column(name, column_type, nullable=True))


def downgrade():
    op.execute("DROP TABLE IF EXISTS _alembic_tmp_user")
    existing = _column_names()
    to_drop = [name for name, _type in COLUMNS if name in existing]
    if not to_drop:
        return

    # SQLite batch mode rebuilds the table to drop a column. Disable FK
    # enforcement so that the DROP TABLE does not delete the child rows.
    conn = op.get_bind()
    is_sqlite = conn.dialect.name == "sqlite"
    if is_sqlite:
        conn.execute(sa.text("PRAGMA foreign_keys=OFF"))
    try:
        with op.batch_alter_table("user", schema=None) as batch_op:
            for name in to_drop:
                batch_op.drop_column(name)
    finally:
        if is_sqlite:
            conn.execute(sa.text("PRAGMA foreign_keys=ON"))
