"""Add brand_configs and voice_calls tables.

Revision ID: 0002_brands_and_voice
Revises: 0001_initial_schema
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_brands_and_voice"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "brand_configs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("brand_name", sa.String(length=120), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("tone", sa.String(length=32), nullable=False, server_default="friendly"),
        sa.Column("allowed_actions_json", sa.JSON(), nullable=False),
        sa.Column("supported_languages_json", sa.JSON(), nullable=False),
        sa.Column("custom_messages_json", sa.JSON(), nullable=False),
        sa.Column("restrictions_json", sa.JSON(), nullable=False),
        sa.Column("voice_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("voice_languages_json", sa.JSON(), nullable=False),
        sa.Column("max_voice_attempts", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("brand_name"),
    )
    op.create_index("ix_brand_configs_brand_name", "brand_configs", ["brand_name"])

    op.create_table(
        "voice_calls",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ndr_case_id", sa.Integer(), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default="twilio"),
        sa.Column("provider_call_sid", sa.String(length=128), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=False, server_default="en"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("customer_response", sa.String(length=128), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("script_preview", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["ndr_case_id"], ["ndr_cases.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index("ix_voice_calls_ndr_case_id", "voice_calls", ["ndr_case_id"])
    op.create_index("ix_voice_calls_awb", "voice_calls", ["awb"])
    op.create_index("ix_voice_calls_status", "voice_calls", ["status"])


def downgrade() -> None:
    op.drop_table("voice_calls")
    op.drop_table("brand_configs")
