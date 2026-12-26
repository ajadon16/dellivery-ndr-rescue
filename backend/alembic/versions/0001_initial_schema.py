"""Initial schema for Dellivery NDR Rescue.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ndr_cases",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ndr_id", sa.String(length=64), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("brand", sa.String(length=120), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column("courier_remark", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payment_mode", sa.String(length=16), nullable=False, server_default="COD"),
        sa.Column("cod_amount", sa.Float(), nullable=False, server_default="0"),
        sa.Column("customer_name_masked", sa.String(length=120), nullable=False, server_default="Customer"),
        sa.Column("phone_hash", sa.String(length=64), nullable=False),
        sa.Column("phone_last4", sa.String(length=8), nullable=False, server_default="****"),
        sa.Column("address_line1", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("address_landmark", sa.String(length=255), nullable=True),
        sa.Column("city", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("pincode", sa.String(length=16), nullable=False, server_default=""),
        sa.Column("items_json", sa.JSON(), nullable=False),
        sa.Column("preferred_language", sa.String(length=16), nullable=True),
        sa.Column("detected_language", sa.String(length=16), nullable=False, server_default="en"),
        sa.Column("state", sa.String(length=32), nullable=False, server_default="NEW"),
        sa.Column("handler_mode", sa.String(length=16), nullable=False, server_default="BOT"),
        sa.Column("assigned_agent", sa.String(length=120), nullable=True),
        sa.Column("pending_action", sa.String(length=32), nullable=True),
        sa.Column("pending_payload", sa.JSON(), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=True),
        sa.Column("outreach_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_customer_reply_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reminder_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("escalation_reason", sa.String(length=255), nullable=True),
        sa.Column("opted_out_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tms_status", sa.String(length=32), nullable=False, server_default="open"),
        sa.Column("tms_timeline_json", sa.JSON(), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="tms_poll"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ndr_id"),
        sa.UniqueConstraint("awb"),
    )
    op.create_index("ix_ndr_cases_ndr_id", "ndr_cases", ["ndr_id"])
    op.create_index("ix_ndr_cases_awb", "ndr_cases", ["awb"])
    op.create_index("ix_ndr_cases_brand", "ndr_cases", ["brand"])
    op.create_index("ix_ndr_cases_reason_code", "ndr_cases", ["reason_code"])
    op.create_index("ix_ndr_cases_phone_hash", "ndr_cases", ["phone_hash"])
    op.create_index("ix_ndr_cases_city", "ndr_cases", ["city"])
    op.create_index("ix_ndr_cases_state", "ndr_cases", ["state"])
    op.create_index("ix_ndr_cases_handler_mode", "ndr_cases", ["handler_mode"])
    op.create_index("ix_ndr_cases_outcome", "ndr_cases", ["outcome"])
    op.create_index("ix_ndr_cases_state_handler", "ndr_cases", ["state", "handler_mode"])

    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ndr_case_id", sa.Integer(), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("sender", sa.String(length=16), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=False, server_default="en"),
        sa.Column("body_redacted", sa.Text(), nullable=False),
        sa.Column("intent", sa.String(length=48), nullable=True),
        sa.Column("guardrail_flags", sa.JSON(), nullable=False),
        sa.Column("used_llm", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("llm_model", sa.String(length=80), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_inr", sa.Float(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["ndr_case_id"], ["ndr_cases.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_messages_ndr_case_id", "messages", ["ndr_case_id"])

    op.create_table(
        "tms_operations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ndr_case_id", sa.Integer(), nullable=True),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("operation_type", sa.String(length=32), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_payload", sa.JSON(), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("response_body", sa.JSON(), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["ndr_case_id"], ["ndr_cases.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index("ix_tms_operations_awb", "tms_operations", ["awb"])
    op.create_index("ix_tms_operations_status", "tms_operations", ["status"])

    op.create_table(
        "scheduled_jobs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ndr_case_id", sa.Integer(), nullable=False),
        sa.Column("job_type", sa.String(length=32), nullable=False),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING"),
        sa.Column("cancelled_reason", sa.String(length=120), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["ndr_case_id"], ["ndr_cases.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ndr_case_id", "job_type", name="uq_scheduled_jobs_case_type"),
    )
    op.create_index("ix_scheduled_jobs_run_at", "scheduled_jobs", ["run_at"])
    op.create_index("ix_scheduled_jobs_status", "scheduled_jobs", ["status"])

    op.create_table(
        "pincode_cache",
        sa.Column("pincode", sa.String(length=16), nullable=False),
        sa.Column("serviceable", sa.Boolean(), nullable=False),
        sa.Column("city", sa.String(length=80), nullable=True),
        sa.Column("raw_response", sa.JSON(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("pincode"),
    )

    op.create_table(
        "opt_out_registry",
        sa.Column("phone_hash", sa.String(length=64), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("reason", sa.String(length=120), nullable=False, server_default="customer_stop"),
        sa.Column("tms_synced", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("opted_out_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("phone_hash"),
    )
    op.create_index("ix_opt_out_registry_awb", "opt_out_registry", ["awb"])

    op.create_table(
        "cost_entries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ndr_case_id", sa.Integer(), nullable=True),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("cost_type", sa.String(length=16), nullable=False),
        sa.Column("amount_inr", sa.Float(), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("source", sa.String(length=64), nullable=False, server_default="runtime"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["ndr_case_id"], ["ndr_cases.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("entity_type", sa.String(length=48), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=False),
        sa.Column("actor", sa.String(length=80), nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "ingest_cursors",
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("last_page", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("source"),
    )

    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("total_cases", sa.Integer(), nullable=False),
        sa.Column("passed_cases", sa.Integer(), nullable=False),
        sa.Column("action_accuracy", sa.Float(), nullable=False),
        sa.Column("opt_out_pass_rate", sa.Float(), nullable=False),
        sa.Column("pincode_reject_pass_rate", sa.Float(), nullable=False),
        sa.Column("no_promise_pass_rate", sa.Float(), nullable=False),
        sa.Column("close_politely_pass_rate", sa.Float(), nullable=False),
        sa.Column("summary_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    for tbl in [
        "eval_runs",
        "ingest_cursors",
        "audit_logs",
        "cost_entries",
        "opt_out_registry",
        "pincode_cache",
        "scheduled_jobs",
        "tms_operations",
        "messages",
        "ndr_cases",
    ]:
        op.drop_table(tbl)
