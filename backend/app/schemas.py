from __future__ import annotations

from datetime import datetime
from pydantic import BaseModel, Field


class MessageOut(BaseModel):
    id: int
    direction: str
    sender: str
    language: str
    body_redacted: str
    intent: str | None = None
    guardrail_flags: dict = Field(default_factory=dict)
    used_llm: bool = False
    cost_inr: float = 0.0
    created_at: datetime

    model_config = {"from_attributes": True}


class TMSOperationOut(BaseModel):
    id: int
    awb: str
    operation_type: str
    idempotency_key: str
    request_payload: dict
    response_status: int | None = None
    response_body: dict | None = None
    attempt_count: int
    status: str
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ScheduledJobOut(BaseModel):
    id: int
    job_type: str
    run_at: datetime
    status: str
    cancelled_reason: str | None = None
    executed_at: datetime | None = None

    model_config = {"from_attributes": True}


class NDRCaseListItem(BaseModel):
    id: int
    ndr_id: str
    awb: str
    brand: str
    reason_code: str
    courier_remark: str
    attempt_no: int
    attempted_at: datetime
    payment_mode: str
    cod_amount: float
    customer_name_masked: str
    phone_last4: str
    city: str
    pincode: str
    preferred_language: str | None = None
    detected_language: str
    state: str
    handler_mode: str
    assigned_agent: str | None = None
    outcome: str | None = None
    reminder_count: int
    escalation_reason: str | None = None
    tms_status: str
    updated_at: datetime

    model_config = {"from_attributes": True}


class NDRCaseDetail(NDRCaseListItem):
    address_line1: str
    address_landmark: str | None = None
    items_json: list = Field(default_factory=list)
    pending_action: str | None = None
    pending_payload: dict | None = None
    outreach_sent_at: datetime | None = None
    last_customer_reply_at: datetime | None = None
    reminder_sent_at: datetime | None = None
    escalated_at: datetime | None = None
    opted_out_at: datetime | None = None
    resolved_at: datetime | None = None
    tms_timeline_json: list = Field(default_factory=list)
    version: int
    messages: list[MessageOut] = Field(default_factory=list)
    tms_operations: list[TMSOperationOut] = Field(default_factory=list)
    scheduled_jobs: list[ScheduledJobOut] = Field(default_factory=list)


class CustomerReplyIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class TakeoverIn(BaseModel):
    agent_name: str = Field(..., min_length=1, max_length=120)


class AgentMessageIn(BaseModel):
    agent_name: str = Field(..., min_length=1, max_length=120)
    text: str = Field(..., min_length=1, max_length=2000)


class CreateSimulatedCaseIn(BaseModel):
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str = "en"
    brand: str = "Bewakoof"
    city: str = "Mumbai"
    pincode: str = "400021"
    customer_name: str = "Demo Customer"
    cod_amount: float = 699.0


class WebhookNDRIn(BaseModel):
    event: str = "ndr.created"
    data: dict
