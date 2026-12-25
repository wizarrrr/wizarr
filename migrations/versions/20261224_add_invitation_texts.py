"""Add the label and the texts for the guest to the invitation

invitation.label is a note for the admins (#902). invitation.guest_name and
invitation.guest_message are texts for the wizard steps (#732). NULL, the
value of each existing invitation, means that there is no text.

Revision ID: 20261224_invitation_texts
Revises: 20261224_invitation_places
Create Date: 2026-12-24 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261224_invitation_texts"
down_revision = "20261224_invitation_places"
branch_labels = None
depends_on = None

COLUMNS = {
    "label": sa.String(100),
    "guest_name": sa.String(100),
    "guest_message": sa.String(1000),
}


def _existing() -> set[str]:
    columns = sa.inspect(op.get_bind()).get_columns("invitation")
    return {column["name"] for column in columns}


# A plain ADD COLUMN or DROP COLUMN does not rebuild the table, so the
# ON DELETE CASCADE rows of the invitations stay. The checks let a migration
# that stopped in the middle run again.
def upgrade():
    existing = _existing()
    for name, kind in COLUMNS.items():
        if name not in existing:
            op.add_column("invitation", sa.Column(name, kind, nullable=True))


def downgrade():
    existing = _existing()
    for name in COLUMNS:
        if name in existing:
            op.drop_column("invitation", name)
