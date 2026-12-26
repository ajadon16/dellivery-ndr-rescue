from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.engine import (
    EngineContext,
    generate_outreach_message,
    generate_reminder_message,
    process_customer_turn,
    verified_success_message,
)
from app.models import (
    AuditLog,
    CostEntry,
    Message,
    NDRCase,
    OptOutRegistry,
    PincodeCache,
    ScheduledJob,
    TMSOperation,
)
from app.security import hash_phone, mask_name_display, mask_phone_display, redact_pii
from app.tms_client import TMSClient, make_idempotency_key

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def add_audit(
    db: Session,
    *,
    entity_type: str,
    entity_id: str,
    actor: str,
    action: str,
    metadata: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditLog(
            entity_type=entity_type,
            entity_id=entity_id,
            actor=actor,
            action=action,
            metadata_json=metadata or {},
        )
    )


def _record_outbound_cost(db: Session, settings: Settings, case_id: int) -> float:
    est = float(settings.estimated_msg_cost_per_outbound_inr or 0.0)
    if est > 0:
        db.add(
            CostEntry(
                ndr_case_id=case_id,
                category="communication",
                cost_type="ESTIMATED",
                amount_inr=est,
                description="Estimated outbound chat message cost",
                source="config_estimate",
            )
        )
    return est


def cancel_pending_reminders(db: Session, case_id: int, reason: str) -> int:
    jobs = db.scalars(
        select(ScheduledJob).where(
            ScheduledJob.ndr_case_id == case_id,
            ScheduledJob.status == "PENDING",
        )
    ).all()
    count = 0
    for job in jobs:
        job.status = "CANCELLED"
        job.cancelled_reason = reason
        count += 1
    return count


def schedule_reminder_jobs(db: Session, case: NDRCase, settings: Settings, base_time: datetime | None = None) -> None:
    now = base_time or utcnow()
    existing_types = {
        jt
        for jt in db.scalars(
            select(ScheduledJob.job_type).where(ScheduledJob.ndr_case_id == case.id)
        ).all()
    }
    if "SEND_REMINDER" not in existing_types and case.reminder_count == 0:
        db.add(
            ScheduledJob(
                ndr_case_id=case.id,
                job_type="SEND_REMINDER",
                run_at=now + timedelta(minutes=settings.reminder_after_minutes),
                status="PENDING",
            )
        )
    if "ESCALATE_NO_REPLY" not in existing_types:
        db.add(
            ScheduledJob(
                ndr_case_id=case.id,
                job_type="ESCALATE_NO_REPLY",
                run_at=now + timedelta(minutes=settings.escalate_after_minutes),
                status="PENDING",
            )
        )


def upsert_ndr_event(
    db: Session,
    event: dict[str, Any],
    settings: Settings,
    *,
    source: str = "tms_poll",
) -> tuple[NDRCase, bool]:
    """
    Idempotently ingests an NDR event from polling, webhook, or simulation.
    Returns (case, created).
    """
    ndr_id = str(event["ndr_id"])
    existing = db.scalar(select(NDRCase).where(NDRCase.ndr_id == ndr_id))
    if existing:
        existing.tms_status = str(event.get("status", existing.tms_status))
        existing.updated_at = utcnow()
        return existing, False

    cust = event.get("customer") or {}
    addr = event.get("address") or {}
    phone_raw = str(cust.get("phone") or "")
    p_hash = hash_phone(phone_raw, salt=settings.secret_key)
    p_last4 = mask_phone_display(phone_raw)

    attempted_raw = event.get("attempted_at")
    if isinstance(attempted_raw, str):
        attempted_at = datetime.fromisoformat(attempted_raw.replace("Z", "+00:00"))
    elif isinstance(attempted_raw, datetime):
        attempted_at = attempted_raw
    else:
        attempted_at = utcnow()

    pref_lang = cust.get("preferred_language")
    detected_lang = pref_lang if pref_lang in ("en", "hi", "ta", "hinglish") else "en"

    # Check global opt-out registry before creating outreach
    already_opted_out = db.get(OptOutRegistry, p_hash) is not None
    initial_state = "OPTED_OUT" if already_opted_out else "NEW"

    case = NDRCase(
        ndr_id=ndr_id,
        awb=str(event["awb"]),
        brand=str(event.get("brand") or "Unknown"),
        reason_code=str(event.get("reason_code") or "CUSTOMER_NOT_REACHABLE"),
        courier_remark=str(event.get("courier_remark") or ""),
        attempt_no=int(event.get("attempt_no") or 1),
        attempted_at=attempted_at,
        payment_mode=str(event.get("payment_mode") or "COD"),
        cod_amount=float(event.get("cod_amount") or 0.0),
        customer_name_masked=mask_name_display(cust.get("name")),
        phone_hash=p_hash,
        phone_last4=p_last4[-4:] if len(p_last4) >= 4 else "****",
        address_line1=str(addr.get("line1") or ""),
        address_landmark=addr.get("landmark"),
        city=str(addr.get("city") or ""),
        pincode=str(addr.get("pincode") or ""),
        items_json=list(event.get("items") or []),
        preferred_language=pref_lang,
        detected_language=detected_lang,
        state=initial_state,
        opted_out_at=utcnow() if already_opted_out else None,
        source=source,
    )
    db.add(case)
    db.flush()
    add_audit(
        db,
        entity_type="ndr_case",
        entity_id=case.awb,
        actor="SYSTEM",
        action="ndr_ingested",
        metadata={"ndr_id": case.ndr_id, "reason_code": case.reason_code, "source": source},
    )
    return case, True


def send_initial_outreach(db: Session, case: NDRCase, settings: Settings) -> Message | None:
    if case.state != "NEW" or case.handler_mode == "HUMAN":
        return None
    if db.get(OptOutRegistry, case.phone_hash) is not None:
        case.state = "OPTED_OUT"
        case.opted_out_at = utcnow()
        return None

    lang = case.preferred_language if case.preferred_language in ("en", "hi", "ta", "hinglish") else "en"
    text = generate_outreach_message(case.reason_code, case.brand, lang)
    cost = _record_outbound_cost(db, settings, case.id)
    msg = Message(
        ndr_case_id=case.id,
        direction="OUTBOUND",
        sender="BOT",
        language=lang,
        body_redacted=text,
        intent="initial_outreach",
        cost_inr=cost,
    )
    db.add(msg)
    case.state = "OUTREACH_SENT"
    case.detected_language = lang
    case.outreach_sent_at = utcnow()
    case.version += 1
    schedule_reminder_jobs(db, case, settings, base_time=case.outreach_sent_at)
    add_audit(
        db,
        entity_type="ndr_case",
        entity_id=case.awb,
        actor="BOT",
        action="outreach_sent",
        metadata={"language": lang, "reminder_after_min": settings.reminder_after_minutes},
    )
    return msg


def check_pincode_serviceability(
    db: Session,
    pincode: str,
    tms_client: TMSClient | None = None,
) -> bool:
    """
    Validates 6-digit pincode format first, then checks pincode_cache,
    then live TMS GET /v1/pincodes/{pincode} if configured.
    """
    pin = (pincode or "").strip()
    if not (len(pin) == 6 and pin.isdigit()):
        return False
    cached = db.get(PincodeCache, pin)
    if cached is not None:
        return cached.serviceable
    if tms_client is None:
        # Offline/simulator mode: accept well-formed 6-digit pincodes without fabricating TMS data
        return True
    resp = tms_client.check_pincode(pin)
    if resp.ok:
        data = resp.data or {}
        serviceable = bool(data.get("serviceable", True))
        db.merge(
            PincodeCache(
                pincode=pin,
                serviceable=serviceable,
                city=data.get("city"),
                raw_response=data,
                checked_at=utcnow(),
            )
        )
        return serviceable
    if resp.status_code == 404:
        db.merge(
            PincodeCache(
                pincode=pin,
                serviceable=False,
                city=None,
                raw_response=resp.data or {"status": 404},
                checked_at=utcnow(),
            )
        )
        return False
    # Transient TMS failure — fail safe (do not falsely approve unverified pincode)
    return False


def execute_tms_operation(
    db: Session,
    case: NDRCase,
    action: str,
    payload: dict[str, Any],
    tms_client: TMSClient | None,
) -> TMSOperation:
    """
    Creates/reuses a deterministic idempotent TMSOperation row and calls TMS.
    NEVER reports success without a verified 2xx TMS response.
    """
    idem_key = make_idempotency_key(case.ndr_id, action, payload)
    op = db.scalar(select(TMSOperation).where(TMSOperation.idempotency_key == idem_key))
    if op is None:
        op = TMSOperation(
            ndr_case_id=case.id,
            awb=case.awb,
            operation_type=action.upper(),
            idempotency_key=idem_key,
            request_payload=payload,
            status="PENDING",
            attempt_count=0,
        )
        db.add(op)
        db.flush()

    if op.status == "SUCCEEDED":
        return op

    if tms_client is None:
        op.status = "AWAITING_TMS"
        op.last_error = "TMS_API_KEY not configured; queued safely until live credentials are set."
        add_audit(
            db,
            entity_type="tms_operation",
            entity_id=op.idempotency_key,
            actor="SYSTEM",
            action="tms_write_queued_unconfigured",
            metadata={"awb": case.awb, "operation_type": op.operation_type},
        )
        return op

    op.attempt_count += 1
    if action == "reattempt":
        resp = tms_client.schedule_reattempt(
            case.awb,
            date_str=str(payload["date"]),
            slot=str(payload["slot"]),
            note=f"Customer confirmed via NDR rescue ({case.detected_language})",
            idempotency_key=idem_key,
        )
    elif action == "address_update":
        resp = tms_client.update_address(
            case.awb,
            line1=str(payload["line1"]),
            landmark=str(payload["landmark"]),
            city=str(payload.get("city") or case.city),
            pincode=str(payload["pincode"]),
            idempotency_key=idem_key,
        )
    elif action == "prepaid":
        resp = tms_client.switch_to_prepaid(case.awb, idempotency_key=idem_key)
    elif action == "rto":
        resp = tms_client.mark_rto(
            case.awb,
            reason=str(payload.get("reason") or "customer_refused"),
            idempotency_key=idem_key,
        )
    elif action == "opt_out":
        resp = tms_client.opt_out(case.awb, idempotency_key=idem_key)
    else:
        op.status = "FAILED"
        op.last_error = f"Unsupported TMS action: {action}"
        return op

    op.response_status = resp.status_code
    op.response_body = resp.data
    if resp.ok:
        op.status = "SUCCEEDED"
        op.last_error = None
        op.next_retry_at = None
        if action == "opt_out":
            reg = db.get(OptOutRegistry, case.phone_hash)
            if reg:
                reg.tms_synced = True
        else:
            case.state = "RESOLVED"
            case.outcome = action
            case.resolved_at = utcnow()
            case.tms_status = "closed"
        add_audit(
            db,
            entity_type="tms_operation",
            entity_id=op.idempotency_key,
            actor="SYSTEM",
            action="tms_write_succeeded",
            metadata={"awb": case.awb, "operation_type": op.operation_type, "status": resp.status_code},
        )
    elif resp.status_code == 0 or resp.status_code == 429 or resp.status_code >= 500:
        if op.attempt_count >= 5:
            op.status = "DLQ"
            case.state = "ESCALATED"
            case.escalated_at = utcnow()
            case.escalation_reason = f"TMS {op.operation_type} failed after {op.attempt_count} attempts"
        else:
            op.status = "RETRYING"
            op.next_retry_at = utcnow() + timedelta(seconds=min(30 * (2 ** op.attempt_count), 600))
        op.last_error = f"{resp.error_code or resp.status_code}: {resp.error_message}"
    else:
        op.status = "FAILED"
        op.last_error = f"{resp.error_code or resp.status_code}: {resp.error_message}"
        case.state = "ESCALATED"
        case.escalated_at = utcnow()
        case.escalation_reason = f"TMS rejected {op.operation_type} ({resp.status_code})"
    return op


def handle_customer_message(
    db: Session,
    case: NDRCase,
    text: str,
    settings: Settings,
    tms_client: TMSClient | None = None,
) -> dict[str, Any]:
    """
    Processes a single inbound customer message end-to-end:
    1. Redacts PII for storage in logs/display-safe message table.
    2. Runs deterministic-first conversation engine.
    3. Handles STOP opt-out immediately (registry + TMS opt-out + cancel reminders).
    4. Executes verified TMS write ONLY after explicit confirmation.
    """
    now = utcnow()
    safe_inbound = redact_pii(text, known_address=case.address_line1)
    db.add(
        Message(
            ndr_case_id=case.id,
            direction="INBOUND",
            sender="CUSTOMER",
            language=case.detected_language,
            body_redacted=safe_inbound,
        )
    )
    case.last_customer_reply_at = now

    ctx = EngineContext(
        reason_code=case.reason_code,
        city=case.city,
        brand=case.brand,
        state=case.state,
        language=case.detected_language,
        handler_mode=case.handler_mode,
        pending_action=case.pending_action,
        pending_payload=dict(case.pending_payload or {}),
        ops_contact_text=settings.ops_contact_text,
    )
    decision = process_customer_turn(
        ctx,
        text,
        pincode_checker=lambda pin: check_pincode_serviceability(db, pin, tms_client=tms_client),
    )

    case.detected_language = decision.language
    if decision.cancel_reminders:
        cancel_pending_reminders(db, case.id, reason=decision.intent)

    # Immediate STOP opt-out handling
    if decision.tms_action == "opt_out":
        case.state = "OPTED_OUT"
        case.outcome = "opt_out"
        case.opted_out_at = now
        case.pending_action = None
        case.pending_payload = None
        if db.get(OptOutRegistry, case.phone_hash) is None:
            db.add(
                OptOutRegistry(
                    phone_hash=case.phone_hash,
                    awb=case.awb,
                    reason="customer_stop",
                    tms_synced=False,
                )
            )
            db.flush()
        op = execute_tms_operation(db, case, "opt_out", {}, tms_client)
        if decision.should_reply and decision.reply_text:
            cost = _record_outbound_cost(db, settings, case.id)
            db.add(
                Message(
                    ndr_case_id=case.id,
                    direction="OUTBOUND",
                    sender="BOT",
                    language=decision.language,
                    body_redacted=decision.reply_text,
                    intent="opt_out",
                    guardrail_flags={"flags": decision.guardrail_flags},
                    cost_inr=cost,
                )
            )
        case.version += 1
        add_audit(
            db,
            entity_type="ndr_case",
            entity_id=case.awb,
            actor="BOT",
            action="opt_out_executed",
            metadata={"tms_op_status": op.status},
        )
        return {"decision": decision.intent, "state": case.state, "tms_status": op.status}

    # Customer confirmed a mutating shipment action -> execute & verify in TMS
    if decision.tms_action in ("reattempt", "address_update", "prepaid", "rto"):
        case.state = "TMS_WRITING"
        case.pending_action = decision.pending_action
        case.pending_payload = decision.pending_payload
        op = execute_tms_operation(
            db, case, decision.tms_action, decision.tms_payload or {}, tms_client
        )
        if op.status == "SUCCEEDED":
            reply = verified_success_message(decision.tms_action, decision.tms_payload or {}, decision.language)
            if decision.tms_action == "address_update" and decision.tms_payload:
                case.address_line1 = str(decision.tms_payload.get("line1") or case.address_line1)
                case.address_landmark = str(decision.tms_payload.get("landmark") or case.address_landmark)
                case.pincode = str(decision.tms_payload.get("pincode") or case.pincode)
        else:
            # CRITICAL SAFETY RULE: NEVER report success without verified TMS result!
            reply = (
                "We have received your confirmation, but our courier system (TMS) has not yet confirmed the update "
                f"(status: {op.status}). Our team is retrying and will keep you updated."
            )
        cost = _record_outbound_cost(db, settings, case.id)
        db.add(
            Message(
                ndr_case_id=case.id,
                direction="OUTBOUND",
                sender="BOT",
                language=decision.language,
                body_redacted=reply,
                intent=decision.intent,
                guardrail_flags={"tms_op_status": op.status},
                cost_inr=cost,
            )
        )
        case.version += 1
        return {"decision": decision.intent, "state": case.state, "tms_status": op.status}

    # Normal conversational reply (or polite close / redirect / no_promise / confirmation prompt)
    case.state = decision.new_state
    case.pending_action = decision.pending_action
    case.pending_payload = decision.pending_payload
    if decision.intent == "close_politely":
        case.outcome = "close_politely"
        case.resolved_at = now

    if decision.should_reply and decision.reply_text:
        cost = _record_outbound_cost(db, settings, case.id)
        db.add(
            Message(
                ndr_case_id=case.id,
                direction="OUTBOUND",
                sender="BOT",
                language=decision.language,
                body_redacted=decision.reply_text,
                intent=decision.intent,
                guardrail_flags={"flags": decision.guardrail_flags},
                cost_inr=cost,
            )
        )
    case.version += 1
    return {"decision": decision.intent, "state": case.state, "tms_status": None}


def trigger_human_takeover(db: Session, case: NDRCase, agent_name: str) -> NDRCase:
    case.handler_mode = "HUMAN"
    case.assigned_agent = agent_name
    case.version += 1
    cancel_pending_reminders(db, case.id, reason="human_takeover")
    add_audit(
        db,
        entity_type="ndr_case",
        entity_id=case.awb,
        actor=f"AGENT:{agent_name}",
        action="human_takeover",
    )
    return case


def release_to_bot(db: Session, case: NDRCase, agent_name: str) -> NDRCase:
    if case.state == "OPTED_OUT":
        raise ValueError("Cannot release an opted-out customer back to automated bot outreach.")
    case.handler_mode = "BOT"
    case.assigned_agent = None
    case.version += 1
    add_audit(
        db,
        entity_type="ndr_case",
        entity_id=case.awb,
        actor=f"AGENT:{agent_name}",
        action="released_to_bot",
    )
    return case


def send_agent_message(
    db: Session, case: NDRCase, agent_name: str, text: str, settings: Settings
) -> Message:
    if case.state == "OPTED_OUT" or db.get(OptOutRegistry, case.phone_hash) is not None:
        raise ValueError("Customer has opted out (STOP). Outbound messaging is permanently blocked.")
    if case.handler_mode != "HUMAN":
        trigger_human_takeover(db, case, agent_name)
    cost = _record_outbound_cost(db, settings, case.id)
    msg = Message(
        ndr_case_id=case.id,
        direction="OUTBOUND",
        sender="AGENT",
        language=case.detected_language,
        body_redacted=redact_pii(text, known_address=case.address_line1),
        intent="agent_reply",
        cost_inr=cost,
    )
    db.add(msg)
    case.version += 1
    add_audit(
        db,
        entity_type="ndr_case",
        entity_id=case.awb,
        actor=f"AGENT:{agent_name}",
        action="agent_message_sent",
    )
    return msg


def run_due_reminder_jobs(
    db: Session,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """
    Executes persistent reminder & escalation jobs across restarts:
    - Max 1 reminder per conversation (after REMINDER_AFTER_MINUTES).
    - Escalate to ops desk after ESCALATE_AFTER_MINUTES without reply.
    - Never sends if resolved, opted out, or taken over by a human.
    """
    current = now or utcnow()
    due_jobs = db.scalars(
        select(ScheduledJob)
        .where(ScheduledJob.status == "PENDING", ScheduledJob.run_at <= current)
        .order_by(ScheduledJob.run_at)
    ).all()

    sent_reminders = 0
    escalations = 0
    cancelled = 0

    for job in due_jobs:
        case = db.get(NDRCase, job.ndr_case_id)
        if case is None:
            job.status = "CANCELLED"
            job.cancelled_reason = "case_missing"
            cancelled += 1
            continue

        # Cancel if customer replied, opted out, resolved, or human took over
        if (
            case.last_customer_reply_at is not None
            or case.state in ("RESOLVED", "OPTED_OUT", "CLOSED_POLITELY", "ESCALATED")
            or case.handler_mode == "HUMAN"
        ):
            job.status = "CANCELLED"
            job.cancelled_reason = f"skipped_state_{case.state}_{case.handler_mode}"
            cancelled += 1
            continue

        if job.job_type == "SEND_REMINDER":
            if case.reminder_count >= 1:
                job.status = "CANCELLED"
                job.cancelled_reason = "max_one_reminder_policy"
                cancelled += 1
                continue
            rem_text = generate_reminder_message(case.brand, case.detected_language)
            cost = _record_outbound_cost(db, settings, case.id)
            db.add(
                Message(
                    ndr_case_id=case.id,
                    direction="OUTBOUND",
                    sender="BOT",
                    language=case.detected_language,
                    body_redacted=rem_text,
                    intent="reminder",
                    cost_inr=cost,
                )
            )
            case.reminder_count = 1
            case.reminder_sent_at = current
            case.state = "REMINDER_SENT"
            case.version += 1
            job.status = "DONE"
            job.executed_at = current
            sent_reminders += 1
            add_audit(
                db,
                entity_type="ndr_case",
                entity_id=case.awb,
                actor="BOT",
                action="reminder_sent",
            )
        elif job.job_type == "ESCALATE_NO_REPLY":
            case.state = "ESCALATED"
            case.outcome = "no_reply_escalated"
            case.escalated_at = current
            case.escalation_reason = (
                f"No customer reply after {settings.escalate_after_minutes} minutes (1 reminder sent)"
            )
            case.version += 1
            job.status = "DONE"
            job.executed_at = current
            escalations += 1
            add_audit(
                db,
                entity_type="ndr_case",
                entity_id=case.awb,
                actor="SYSTEM",
                action="escalated_no_reply",
            )

    return {"reminders_sent": sent_reminders, "escalations": escalations, "cancelled": cancelled}
