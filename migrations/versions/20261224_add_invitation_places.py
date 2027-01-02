"""Add invitations for a number of people

invitation.max_people is the number of people that can join (#487). NULL, the
value of each existing invitation, keeps the meaning of today: "unlimited"
decides. invitation_place has one row for each person who took a place.

Revision ID: 20261224_invitation_places
Revises: 20261223_bundle_is_public
Create Date: 2026-12-24 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261224_invitation_places"
down_revision = "20261223_bundle_is_public"
branch_labels = None
depends_on = None

TABLE = "invitation_place"
COLUMN = "max_people"


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns("invitation")
    return any(c["name"] == COLUMN for c in columns)


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table(TABLE)


def upgrade():
    # SQLite has no transactional DDL. A failed batch rebuild of this table
    # leaves the temporary table, which blocks the next rebuild.
    op.execute("DROP TABLE IF EXISTS _alembic_tmp_invitation")

    # A plain ALTER TABLE ADD COLUMN does not rebuild the table, so the
    # ON DELETE CASCADE rows of the invitations stay.
    if not _has_column():
        op.add_column("invitation", sa.Column(COLUMN, sa.Integer(), nullable=True))

    if not _has_table():
        op.create_table(
            TABLE,
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("invite_id", sa.Integer(), nullable=False),
            sa.Column("username", sa.String(), nullable=False),
            sa.Column("email", sa.String(), nullable=True),
            sa.Column("browser", sa.String(), nullable=False),
            sa.Column("claimed_at", sa.DateTime(), nullable=True),
            sa.Column("used_at", sa.DateTime(), nullable=True),
            sa.Column("servers_done", sa.JSON(), nullable=False),
            sa.ForeignKeyConstraint(
                ["invite_id"], ["invitation.id"], ondelete="CASCADE"
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "invite_id", "username", name="uq_invitation_place_username"
            ),
            sa.UniqueConstraint("invite_id", "email", name="uq_invitation_place_email"),
        )


def downgrade():
    if _has_table():
        # Without the number, this is an invitation for one person. When a
        # person has joined, it is used: the old version lets nobody join.
        op.get_bind().execute(
            sa.text(
                "UPDATE invitation SET used = :used, used_at = ("
                "SELECT max(used_at) FROM invitation_place"
                " WHERE invite_id = invitation.id) "
                "WHERE id IN (SELECT invite_id FROM invitation_place"
                " WHERE used_at IS NOT NULL)"
            ),
            {"used": True},
        )
        op.drop_table(TABLE)
    # A plain DROP COLUMN does not rebuild the table. A batch rebuild deletes
    # the ON DELETE CASCADE rows here: the UPDATE above opened a transaction,
    # and SQLite ignores PRAGMA foreign_keys in a transaction.
    if _has_column():
        op.drop_column("invitation", COLUMN)
