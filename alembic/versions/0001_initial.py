"""İlk şema: inbox ve captured_request tabloları.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """İlk tabloları ve indeksleri oluşturur."""
    op.create_table(
        "inbox",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("slug", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_inbox_slug", "inbox", ["slug"], unique=True)

    op.create_table(
        "captured_request",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "inbox_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("inbox.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("method", sa.String(length=16), nullable=False),
        sa.Column("headers", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("body_size", sa.Integer(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=True),
        sa.Column("source_ip", sa.String(length=64), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_captured_request_inbox_id", "captured_request", ["inbox_id"])
    op.create_index("ix_captured_request_received_at", "captured_request", ["received_at"])


def downgrade() -> None:
    """İlk tabloları siler."""
    op.drop_index("ix_captured_request_received_at", table_name="captured_request")
    op.drop_index("ix_captured_request_inbox_id", table_name="captured_request")
    op.drop_table("captured_request")
    op.drop_index("ix_inbox_slug", table_name="inbox")
    op.drop_table("inbox")
