"""Update Bewakoof supported_languages_json to include hi and ta.

Revision ID: 0003_update_bewakoof_languages
Revises: 0002_brands_and_voice
Create Date: 2026-12-26
"""
from __future__ import annotations

import json
from alembic import op
import sqlalchemy as sa

revision = "0003_update_bewakoof_languages"
down_revision = "0002_brands_and_voice"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    row = conn.execute(
        sa.text("SELECT id, supported_languages_json FROM brand_configs WHERE brand_name = :name"),
        {"name": "Bewakoof"},
    ).fetchone()
    if row is not None:
        langs = row[1]
        if isinstance(langs, str):
            try:
                langs = json.loads(langs)
            except Exception:
                langs = []
        if list(langs or []) == ["en", "hinglish"]:
            conn.execute(
                sa.text(
                    "UPDATE brand_configs SET supported_languages_json = :langs WHERE id = :id"
                ),
                {"langs": json.dumps(["en", "hinglish", "hi", "ta"]), "id": row[0]},
            )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE brand_configs SET supported_languages_json = :langs WHERE brand_name = :name"
        ),
        {"langs": json.dumps(["en", "hinglish"]), "name": "Bewakoof"},
    )
