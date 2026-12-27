"""Add tms_key_ciphertext column to eval_conversations.

Revision ID: 0005_eval_key_ciphertext
Revises: 0004_eval_conversations
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0005_eval_key_ciphertext"
down_revision = "0004_eval_conversations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("eval_conversations", sa.Column("tms_key_ciphertext", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("eval_conversations", "tms_key_ciphertext")
