from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class NDRCase(Base):
    __tablename__ = "ndr_cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ndr_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    awb: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    brand: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    courier_remark: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payment_mode: Mapped[str] = mapped_column(String(16), default="COD", nullable=False)
    cod_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    customer_name_masked: Mapped[str] = mapped_column(String(120), default="Customer", nullable=False)
    phone_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    phone_last4: Mapped[str] = mapped_column(String(8), default="****", nullable=False)
    address_line1: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    address_landmark: Mapped[str | None] = mapped_column(String(255), nullable=True)
    city: Mapped[str] = mapped_column(String(80), default="", nullable=False, index=True)
    pincode: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    items_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)

    preferred_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    detected_language: Mapped[str] = mapped_column(String(16), default="en", nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="NEW", nullable=False, index=True)
    handler_mode: Mapped[str] = mapped_column(String(16), default="BOT", nullable=False, index=True)
    assigned_agent: Mapped[str | None] = mapped_column(String(120), nullable=True)

    pending_action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pending_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)

    outreach_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_customer_reply_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reminder_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    escalation_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    opted_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    tms_status: Mapped[str] = mapped_column(String(32), default="open", nullable=False)
    tms_timeline_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="tms_poll", nullable=False)

    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    messages: Mapped[list[Message]] = relationship(
        back_populates="ndr_case", cascade="all, delete-orphan", order_by="Message.id"
    )
    tms_operations: Mapped[list[TMSOperation]] = relationship(
        back_populates="ndr_case", cascade="all, delete-orphan", order_by="TMSOperation.id"
    )
    scheduled_jobs: Mapped[list[ScheduledJob]] = relationship(
        back_populates="ndr_case", cascade="all, delete-orphan", order_by="ScheduledJob.id"
    )

    __table_args__ = (
        Index("ix_ndr_cases_state_handler", "state", "handler_mode"),
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ndr_case_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ndr_cases.id", ondelete="CASCADE"), nullable=False, index=True
    )
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    sender: Mapped[str] = mapped_column(String(16), nullable=False)
    language: Mapped[str] = mapped_column(String(16), default="en", nullable=False)
    body_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    intent: Mapped[str | None] = mapped_column(String(48), nullable=True)
    guardrail_flags: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    used_llm: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    llm_model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_inr: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    ndr_case: Mapped[NDRCase] = relationship(back_populates="messages")


class TMSOperation(Base):
    __tablename__ = "tms_operations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ndr_case_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("ndr_cases.id", ondelete="SET NULL"), nullable=True, index=True
    )
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    operation_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    request_payload: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_body: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="PENDING", nullable=False, index=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    ndr_case: Mapped[NDRCase | None] = relationship(back_populates="tms_operations")


class ScheduledJob(Base):
    __tablename__ = "scheduled_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ndr_case_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ndr_cases.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(24), default="PENDING", nullable=False, index=True)
    cancelled_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    ndr_case: Mapped[NDRCase] = relationship(back_populates="scheduled_jobs")

    __table_args__ = (
        UniqueConstraint("ndr_case_id", "job_type", name="uq_scheduled_jobs_case_type"),
    )


class PincodeCache(Base):
    __tablename__ = "pincode_cache"

    pincode: Mapped[str] = mapped_column(String(16), primary_key=True)
    serviceable: Mapped[bool] = mapped_column(Boolean, nullable=False)
    city: Mapped[str | None] = mapped_column(String(80), nullable=True)
    raw_response: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class OptOutRegistry(Base):
    __tablename__ = "opt_out_registry"

    phone_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(String(120), default="customer_stop", nullable=False)
    tms_synced: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    opted_out_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CostEntry(Base):
    __tablename__ = "cost_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ndr_case_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("ndr_cases.id", ondelete="SET NULL"), nullable=True, index=True
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    cost_type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    amount_inr: Mapped[float] = mapped_column(Float, nullable=False)
    description: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    source: Mapped[str] = mapped_column(String(64), default="runtime", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(80), nullable=False)
    action: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class IngestCursor(Base):
    __tablename__ = "ingest_cursors"

    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_page: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    total_cases: Mapped[int] = mapped_column(Integer, nullable=False)
    passed_cases: Mapped[int] = mapped_column(Integer, nullable=False)
    action_accuracy: Mapped[float] = mapped_column(Float, nullable=False)
    opt_out_pass_rate: Mapped[float] = mapped_column(Float, nullable=False)
    pincode_reject_pass_rate: Mapped[float] = mapped_column(Float, nullable=False)
    no_promise_pass_rate: Mapped[float] = mapped_column(Float, nullable=False)
    close_politely_pass_rate: Mapped[float] = mapped_column(Float, nullable=False)
    summary_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class BrandConfig(Base):
    """Isolated per-brand configuration (G2) — no cross-brand inheritance."""

    __tablename__ = "brand_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    brand_name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    tone: Mapped[str] = mapped_column(String(32), default="friendly", nullable=False)
    allowed_actions_json: Mapped[list] = mapped_column(
        JSON, default=lambda: ["reattempt", "address_update", "prepaid", "rto"], nullable=False
    )
    supported_languages_json: Mapped[list] = mapped_column(
        JSON, default=lambda: ["en", "hinglish", "hi", "ta"], nullable=False
    )
    custom_messages_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    restrictions_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    voice_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    voice_languages_json: Mapped[list] = mapped_column(JSON, default=lambda: ["en", "hi", "ta"], nullable=False)
    max_voice_attempts: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class VoiceCall(Base):
    """Tracks outbound voice recovery calls with idempotency and outcome history."""

    __tablename__ = "voice_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ndr_case_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ndr_cases.id", ondelete="CASCADE"), nullable=False, index=True
    )
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(32), default="twilio", nullable=False)
    provider_call_sid: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    language: Mapped[str] = mapped_column(String(16), default="en", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False, index=True)
    customer_response: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    script_preview: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class EvalConversation(Base):
    """Maps stable evaluation conversation_id to an NDRCase without storing plaintext TMS keys."""

    __tablename__ = "eval_conversations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    ndr_case_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ndr_cases.id", ondelete="CASCADE"), nullable=False, index=True
    )
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    tms_key_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    tms_key_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
