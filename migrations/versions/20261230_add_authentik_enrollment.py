"""Add Authentik accounts for invited guests

authentik_configuration has the settings. authentik_enrollment has one row for
each Authentik invitation that a guest got. invitation.create_authentik_user is
NULL for each existing invitation, which means no.

Revision ID: 20261230_authentik
Revises: 20261224_invitation_texts
Create Date: 2026-12-30 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261230_authentik"
down_revision = "20261224_invitation_texts"
branch_labels = None
depends_on = None

COLUMN = "create_authentik_user"


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns("invitation")
    return any(c["name"] == COLUMN for c in columns)


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade():
    # A plain ALTER TABLE ADD COLUMN does not rebuild the table, so the
    # ON DELETE CASCADE rows of the invitations stay.
    if not _has_column():
        op.add_column("invitation", sa.Column(COLUMN, sa.Boolean(), nullable=True))
    if not _has_table("authentik_configuration"):
        op.create_table(
            "authentik_configuration",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.Column("base_url", sa.String(), nullable=False),
            sa.Column("api_token_encrypted", sa.String(), nullable=True),
            sa.Column("enrollment_flow", sa.String(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if not _has_table("authentik_enrollment"):
        op.create_table(
            "authentik_enrollment",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("invite_id", sa.Integer(), nullable=False),
            sa.Column("browser", sa.String(), nullable=False),
            sa.Column("authentik_id", sa.String(), nullable=True),
            sa.Column("started", sa.DateTime(), nullable=False),
            sa.Column("expires", sa.DateTime(), nullable=True),
            sa.Column("done", sa.Boolean(), nullable=False),
            sa.ForeignKeyConstraint(
                ["invite_id"], ["invitation.id"], ondelete="CASCADE"
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "invite_id", "browser", name="uq_authentik_enrollment_browser"
            ),
        )


def downgrade():
    for table in ("authentik_enrollment", "authentik_configuration"):
        if _has_table(table):
            op.drop_table(table)
    if not _has_column():
        return
    # SQLite batch mode rebuilds the table to drop a column. Disable FK
    # enforcement so that the DROP TABLE does not delete the child rows.
    op.execute("DROP TABLE IF EXISTS _alembic_tmp_invitation")
    conn = op.get_bind()
    is_sqlite = conn.dialect.name == "sqlite"
    if is_sqlite:
        conn.execute(sa.text("PRAGMA foreign_keys=OFF"))
    try:
        with op.batch_alter_table("invitation", schema=None) as batch_op:
            batch_op.drop_column(COLUMN)
    finally:
        if is_sqlite:
            conn.execute(sa.text("PRAGMA foreign_keys=ON"))
