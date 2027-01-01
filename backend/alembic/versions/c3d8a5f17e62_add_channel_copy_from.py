"""Let a channel repost what another one gets

Revision ID: c3d8a5f17e62
Revises: b7e2f4a96c31
"""

import sqlalchemy as sa
from alembic import op

revision = "c3d8a5f17e62"
down_revision = "b7e2f4a96c31"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = [c["name"] for c in sa.inspect(op.get_bind()).get_columns("channels")]
    if "copy_from" not in columns:
        op.add_column("channels", sa.Column("copy_from", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("channels", "copy_from")
