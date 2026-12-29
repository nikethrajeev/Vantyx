"""add_render_job_storage_columns

Revision ID: f7c2b91e4a80
Revises: e4a781b2c3d5
Create Date: 2026-12-01 18:35:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f7c2b91e4a80'
down_revision: Union[str, None] = 'e4a781b2c3d5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from sqlalchemy import inspect
    bind = op.get_bind()
    insp = inspect(bind)
    if "render_jobs" not in insp.get_table_names():
        return

    existing_cols = [c["name"] for c in insp.get_columns("render_jobs")]
    cols_to_add = [
        ("storage_key", sa.String(length=512)),
        ("storage_url", sa.String(length=1024)),
        ("thumbnail_storage_key", sa.String(length=512)),
    ]
    for col_name, col_type in cols_to_add:
        if col_name not in existing_cols:
            op.add_column("render_jobs", sa.Column(col_name, col_type, nullable=True))


def downgrade() -> None:
    from sqlalchemy import inspect
    bind = op.get_bind()
    insp = inspect(bind)
    if "render_jobs" not in insp.get_table_names():
        return

    existing_cols = [c["name"] for c in insp.get_columns("render_jobs")]
    for col_name in ("thumbnail_storage_key", "storage_url", "storage_key"):
        if col_name in existing_cols:
            op.drop_column("render_jobs", col_name)
