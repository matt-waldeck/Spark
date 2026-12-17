"""users table and per-library guest visibility

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("username", sa.String(80), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    with op.batch_alter_table("libraries") as batch:
        batch.add_column(sa.Column("guest_visible", sa.Boolean, nullable=False, server_default=sa.text("0")))


def downgrade() -> None:
    with op.batch_alter_table("libraries") as batch:
        batch.drop_column("guest_visible")
    op.drop_table("users")
