"""add_channels

Revision ID: a91d3c5e7b20
Revises: f7c2b91e4a80
"""

import sqlalchemy as sa
from alembic import op

revision = "a91d3c5e7b20"
down_revision = "f7c2b91e4a80"
branch_labels = None
depends_on = None


def _columns(table: str) -> set:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    # Guards match earlier migrations: init_db() may already have created these
    if not _columns("channels"):
        op.create_table(
            "channels",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("platform", sa.String(16), nullable=False, index=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("hashtags", sa.String(512)),
            sa.Column("slots", sa.JSON(), nullable=False),
            sa.Column("auto_approve", sa.Boolean(), nullable=False),
            sa.Column("visibility", sa.String(16), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("external_id", sa.String(128)),
            sa.Column("handle", sa.String(128)),
            sa.Column("youtube_account_id", sa.Integer(), sa.ForeignKey("youtube_accounts.id", ondelete="SET NULL")),
            sa.Column("access_token", sa.Text()),
            sa.Column("token_expiry", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    schedules = _columns("publish_schedules")
    if schedules and "channel_id" not in schedules:
        op.add_column("publish_schedules", sa.Column("channel_id", sa.Integer(), nullable=True))
        op.create_index("ix_publish_schedules_channel_id", "publish_schedules", ["channel_id"])
        if op.get_bind().dialect.name != "sqlite":
            op.create_foreign_key(
                "fk_publish_schedules_channel", "publish_schedules", "channels", ["channel_id"], ["id"], ondelete="SET NULL"
            )
    if schedules and "platform" not in schedules:
        op.add_column(
            "publish_schedules", sa.Column("platform", sa.String(16), server_default="youtube", nullable=False)
        )
    batches = _columns("intake_batches")
    if batches and "channel_ids" not in batches:
        op.add_column("intake_batches", sa.Column("channel_ids", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("intake_batches") as batch:
        batch.drop_column("channel_ids")
    with op.batch_alter_table("publish_schedules") as batch:
        batch.drop_column("platform")
        batch.drop_column("channel_id")
    op.drop_table("channels")
