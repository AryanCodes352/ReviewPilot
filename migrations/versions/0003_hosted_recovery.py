"""Durable hosted quota and webhook retry reservations."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "calls",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("started", sa.Double, nullable=False),
        sa.Column("lease", sa.Double, nullable=False),
        sa.Column("input", sa.Integer, nullable=False),
        sa.Column("output", sa.Integer, nullable=False),
    )
    op.create_table(
        "remote_quota",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("remaining", sa.Integer, nullable=False),
        sa.Column("reset", sa.Double, nullable=False),
    )
    op.create_table(
        "webhook_retries",
        sa.Column("delivery_id", sa.String(128), primary_key=True),
        sa.Column("reserved_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
    )


def downgrade():
    op.drop_table("webhook_retries")
    op.drop_table("remote_quota")
    op.drop_table("calls")
