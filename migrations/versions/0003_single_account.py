"""replace users table with a key/value settings table (single-account model)

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    settings = op.create_table(
        "settings",
        sa.Column("key", sa.String(80), primary_key=True),
        sa.Column("value", sa.Text, nullable=False),
    )
    # Carry over an existing account, if any
    conn = op.get_bind()
    row = conn.execute(sa.text("SELECT username, password_hash FROM users ORDER BY id LIMIT 1")).fetchone()
    if row:
        op.bulk_insert(settings, [
            {"key": "account_username", "value": row[0]},
            {"key": "account_password_hash", "value": row[1]},
        ])
    op.drop_table("users")


def downgrade() -> None:
    users = op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("username", sa.String(80), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    conn = op.get_bind()
    u = conn.execute(sa.text("SELECT value FROM settings WHERE key='account_username'")).scalar()
    h = conn.execute(sa.text("SELECT value FROM settings WHERE key='account_password_hash'")).scalar()
    if u and h:
        op.bulk_insert(users, [{"id": 1, "username": u, "password_hash": h, "created_at": sa.func.now()}])
    op.drop_table("settings")
