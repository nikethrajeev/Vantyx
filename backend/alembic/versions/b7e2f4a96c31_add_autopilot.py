"""add_autopilot

Revision ID: b7e2f4a96c31
Revises: a91d3c5e7b20
"""

import sqlalchemy as sa
from alembic import op

revision = "b7e2f4a96c31"
down_revision = "a91d3c5e7b20"
branch_labels = None
depends_on = None

COLUMNS = [
    sa.Column("content_mode", sa.String(16), server_default="manual", nullable=False),
    sa.Column("topic", sa.String(300), nullable=True),
    sa.Column("story_types", sa.JSON(), nullable=True),
    sa.Column("voice", sa.String(32), nullable=True),
]


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "automation_runs" not in inspector.get_table_names():
        op.create_table(
            "automation_runs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("videos_made", sa.Integer(), nullable=False),
            sa.Column("problems", sa.JSON(), nullable=False),
            sa.Column("finished_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    existing = {c["name"] for c in inspector.get_columns("channels")}
    for column in COLUMNS:
        if column.name not in existing:
            op.add_column("channels", column.copy())


def downgrade() -> None:
    with op.batch_alter_table("channels") as batch:
        for column in COLUMNS:
            batch.drop_column(column.name)
    op.drop_table("automation_runs")
