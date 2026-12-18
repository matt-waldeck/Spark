"""catalog_cards.details_loaded: lightweight index rows vs. rows with full details

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("catalog_cards") as batch:
        batch.add_column(sa.Column("details_loaded", sa.Boolean, nullable=False, server_default=sa.text("0")))
    # Every row stored before this migration came from a full-detail sync
    op.execute("UPDATE catalog_cards SET details_loaded = 1")
    op.create_index("ix_catalog_cards_details_loaded", "catalog_cards", ["details_loaded"])


def downgrade() -> None:
    op.drop_index("ix_catalog_cards_details_loaded", table_name="catalog_cards")
    with op.batch_alter_table("catalog_cards") as batch:
        batch.drop_column("details_loaded")
