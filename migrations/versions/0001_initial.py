"""initial schema

Revision ID: 0001
Revises:
"""
from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "libraries",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("game", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("dashboard_layout", sa.JSON, nullable=True),
    )
    op.create_table(
        "catalog_cards",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("game", sa.String(40), nullable=False, index=True),
        sa.Column("source_id", sa.String(80), nullable=False),
        sa.Column("name", sa.String(200), nullable=False, index=True),
        sa.Column("set_id", sa.String(40), index=True),
        sa.Column("set_name", sa.String(120)),
        sa.Column("number", sa.String(20)),
        sa.Column("rarity", sa.String(60)),
        sa.Column("data", sa.JSON, nullable=False),
        sa.UniqueConstraint("game", "source_id"),
    )
    op.create_table(
        "entries",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("library_id", sa.Integer, sa.ForeignKey("libraries.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("catalog_card_id", sa.Integer, sa.ForeignKey("catalog_cards.id"), nullable=False, index=True),
        sa.Column("quantity", sa.Integer, nullable=False, server_default="1"),
        sa.Column("condition", sa.String(30)),
        sa.Column("finish", sa.String(40)),
        sa.Column("language", sa.String(30)),
        sa.Column("location", sa.String(120)),
        sa.Column("acquired_on", sa.Date),
        sa.Column("notes", sa.Text),
        sa.Column("extra", sa.JSON),
    )


def downgrade() -> None:
    op.drop_table("entries")
    op.drop_table("catalog_cards")
    op.drop_table("libraries")
