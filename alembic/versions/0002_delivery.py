"""İletim katmanı: inbox hedef/secret alanları, delivery ve delivery_attempt tabloları.

Revision ID: 0002_delivery
Revises: 0001_initial
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_delivery"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """İletim alanlarını ve kuyruk tablolarını ekler."""
    op.add_column("inbox", sa.Column("destination_url", sa.Text(), nullable=True))
    op.add_column("inbox", sa.Column("secret", sa.String(length=128), nullable=True))

    op.create_table(
        "delivery",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "request_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("captured_request.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "inbox_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("inbox.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("destination_url", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
    )
    op.create_index("ix_delivery_request_id", "delivery", ["request_id"])
    op.create_index("ix_delivery_inbox_id", "delivery", ["inbox_id"])
    op.create_index("ix_delivery_status", "delivery", ["status"])
    op.create_index("ix_delivery_queue", "delivery", ["status", "next_attempt_at"])

    op.create_table(
        "delivery_attempt",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "delivery_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("delivery.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("correlation_id", sa.String(length=36), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("success", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "attempted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_delivery_attempt_delivery_id", "delivery_attempt", ["delivery_id"])


def downgrade() -> None:
    """İletim tablolarını ve inbox alanlarını kaldırır."""
    op.drop_index("ix_delivery_attempt_delivery_id", table_name="delivery_attempt")
    op.drop_table("delivery_attempt")
    op.drop_index("ix_delivery_queue", table_name="delivery")
    op.drop_index("ix_delivery_status", table_name="delivery")
    op.drop_index("ix_delivery_inbox_id", table_name="delivery")
    op.drop_index("ix_delivery_request_id", table_name="delivery")
    op.drop_table("delivery")
    op.drop_column("inbox", "secret")
    op.drop_column("inbox", "destination_url")
