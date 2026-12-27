"""Add eval_conversations table.

Revision ID: 0004_eval_conversations
Revises: 0003_update_bewakoof_languages
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0004_eval_conversations"
down_revision = "0003_update_bewakoof_languages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eval_conversations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("conversation_id", sa.String(length=64), nullable=False),
        sa.Column("ndr_case_id", sa.Integer(), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("tms_key_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["ndr_case_id"], ["ndr_cases.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversation_id"),
    )
    op.create_index("ix_eval_conversations_conversation_id", "eval_conversations", ["conversation_id"])
    op.create_index("ix_eval_conversations_ndr_case_id", "eval_conversations", ["ndr_case_id"])
    op.create_index("ix_eval_conversations_awb", "eval_conversations", ["awb"])
    op.create_index("ix_eval_conversations_tms_key_hash", "eval_conversations", ["tms_key_hash"])


def downgrade() -> None:
    op.drop_table("eval_conversations")
