from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.brands import get_brand_policy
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
    VoiceCall,
)
from app.security import hash_phone, mask_name_display, mask_phone_display, redact_pii
from app.tms_client import TMSClient, make_idempotency_key
from app.voice import VoiceProvider, build_voice_script, make_voice_idempotency_key, map_dtmf_to_intent

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def append_timeline_event(
    case: NDRCase,
    event_type: str,
    summary: str,
    *,
    actor: str = "SYSTEM",
    metadata: dict[str, Any] | None = None,
) -> None:
    """Appends an immutable event to the per-shipment timeline (tms_timeline_json)."""
    timeline = list(case.tms_timeline_json or [])
    timeline.append(
        {
            "at": utcnow().isoformat(),
            "event_type": event_type,
            "actor": actor,
            "summary": summary,
            "metadata": metadata or {},
        }
    )
    case.tms_timeline_json = timeline


def cancel_unexecuted_tms_operations(
    db: Session,
    case: NDRCase,
    *,
    reason: str,
) -> int:
    """
    Safely cancels unexecuted TMS operations (PENDING, AWAITING_TMS, RETRYING)
    when superseded by customer rejection.
    NEVER touches SUCCEEDED, UNCERTAIN_WRITE, PROCESSING, FAILED, or DLQ operations.
    """
    eligible = ["PENDING", "AWAITING_TMS", "RETRYING"]
    stmt = (
        select(TMSOperation)
        .where(
            TMSOperation.ndr_case_id == case.id,
            TMSOperation.status.in_(eligible),
        )
        .order_by(TMSOperation.id)
    )
    dialect = db.bind.dialect.name if db.bind is not None else ""
    if dialect == "postgresql":
        stmt = stmt.with_for_update()

    ops = db.scalars(stmt).all()
    cancelled_count = 0
    now = utcnow()
    for op in ops:
        res = db.execute(
            update(TMSOperation)
            .where(TMSOperation.id == op.id, TMSOperation.status.in_(eligible))
            .values(
                status="CANCELLED",
                last_error=reason,
                next_retry_at=None,
                updated_at=now,
            )
        )
        if res.rowcount == 1:
            op.status = "CANCELLED"
            op.last_error = reason
            op.next_retry_at = None
            cancelled_count += 1
            append_timeline_event(
                case,
                "tms_operation_cancelled",
                f"Cancelled queued {op.operation_type} operation: {reason}",
                actor="SYSTEM",
                metadata={"idempotency_key": op.idempotency_key, "reason": reason},
            )
            add_audit(
                db,
                entity_type="tms_operation",
                entity_id=op.idempotency_key,
                actor="SYSTEM",
                action="tms_operation_cancelled",
                metadata={"awb": case.awb, "operation_type": op.operation_type, "reason": reason},
            )
    return cancelled_count


def is_operation_superseded(case: NDRCase, op: TMSOperation) -> tuple[bool, str | None]:
    """
    Returns (True, reason) if a queued TMS operation was cancelled or superseded
    by a subsequent customer rejection / state reset.
    Allows OPT_OUT and ESCALATED (e.g. DLQ/FAILED) retries to proceed normally.
    """
    if op.status == "CANCELLED":
        return True, op.last_error or "Operation was cancelled and cannot be retried."
    if op.operation_type.upper() != "OPT_OUT" and case.state in (
        "AWAITING_DETAILS",
        "CONFIRM_PENDING",
        "CLOSED_POLITELY",
    ):
        return (
            True,
            f"Operation {op.operation_type} was superseded because case is in state {case.state}.",
        )
    return False, None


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
    append_timeline_event(
        case,
        "ndr_ingested",
        f"NDR ingested ({case.reason_code}) via {source}",
        actor="SYSTEM",
        metadata={"ndr_id": case.ndr_id, "attempt_no": case.attempt_no},
    )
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

    policy = get_brand_policy(db, case.brand)
    raw_lang = case.preferred_language if case.preferred_language in ("en", "hi", "ta", "hinglish") else "en"
    lang = policy.resolve_language(raw_lang) if policy else raw_lang
    text = generate_outreach_message(case.reason_code, case.brand, lang)
    if policy and policy.custom_messages.get(lang):
        text = f"{policy.custom_messages[lang]} {text}"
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
    append_timeline_event(
        case,
        "outreach_sent",
        f"Initial chat outreach sent ({lang})",
        actor="BOT",
        metadata={"language": lang},
    )
    add_audit(
        db,
        entity_type="ndr_case",
        entity_id=case.awb,
        actor="BOT",
        action="outreach_sent",
        metadata={"language": lang, "reminder_after_min": settings.reminder_after_minutes},
    )
    return msg


def check_pincode_serviceability_detailed(
    db: Session,
    pincode: str,
    tms_client: TMSClient | None = None,
    *,
    case: NDRCase | None = None,
    ttl_hours: int = 24,
) -> tuple[str, str]:
    """
    Returns (outcome, detail) where outcome is one of:
      - 'ok'             : valid 6-digit & serviceable
      - 'invalid_format' : not 6 numeric digits
      - 'unserviceable'  : valid 6-digit format, rejected by TMS (404 or serviceable=false)
      - 'tms_error'      : API error/timeout/offline; never falsely approved
    Records validation outcomes in the shipment timeline when `case` is provided.
    """
    pin = (pincode or "").strip()
    if not (len(pin) == 6 and pin.isdigit()):
        if case is not None:
            append_timeline_event(case, "pincode_validation", f"Rejected invalid pincode format: {pin}", actor="SYSTEM", metadata={"outcome": "invalid_format", "pincode": pin})
        return "invalid_format", f"Pincode {pin} must be exactly 6 digits."

    cached = db.get(PincodeCache, pin)
    if cached is not None:
        checked_at = cached.checked_at
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=timezone.utc)
        if (utcnow() - checked_at) <= timedelta(hours=max(ttl_hours, 1)):
            outcome = "ok" if cached.serviceable else "unserviceable"
            if case is not None:
                append_timeline_event(case, "pincode_validation", f"Pincode {pin} checked (cache): {outcome}", actor="SYSTEM", metadata={"outcome": outcome, "pincode": pin, "source": "cache"})
            return outcome, f"Cached serviceability for {pin}: {outcome}"

    if tms_client is None:
        if case is not None:
            append_timeline_event(case, "pincode_validation", f"Pincode {pin} unverified (live TMS unavailable)", actor="SYSTEM", metadata={"outcome": "tms_error", "pincode": pin, "source": "tms_offline"})
        return "tms_error", f"Cannot confirm serviceability for pincode {pin}: live TMS is unavailable."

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
        outcome = "ok" if serviceable else "unserviceable"
        if case is not None:
            append_timeline_event(case, "pincode_validation", f"Pincode {pin} serviceability (TMS): {outcome}", actor="SYSTEM", metadata={"outcome": outcome, "pincode": pin, "source": "tms"})
        return outcome, f"TMS serviceability for {pin}: {outcome}"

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
        if case is not None:
            append_timeline_event(case, "pincode_validation", f"Pincode {pin} unserviceable (TMS 404)", actor="SYSTEM", metadata={"outcome": "unserviceable", "pincode": pin, "source": "tms"})
        return "unserviceable", f"Pincode {pin} is not serviceable by Dellivery."

    if case is not None:
        append_timeline_event(case, "pincode_validation", f"Pincode {pin} check failed (TMS error {resp.status_code})", actor="SYSTEM", metadata={"outcome": "tms_error", "pincode": pin, "status": resp.status_code})
    return "tms_error", f"Could not verify pincode {pin} due to TMS error ({resp.status_code})."


def check_pincode_serviceability(
    db: Session,
    pincode: str,
    tms_client: TMSClient | None = None,
    *,
    case: NDRCase | None = None,
    ttl_hours: int = 24,
) -> bool:
    outcome, _ = check_pincode_serviceability_detailed(db, pincode, tms_client=tms_client, case=case, ttl_hours=ttl_hours)
    return outcome == "ok"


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
        append_timeline_event(
            case,
            "tms_write_succeeded",
            f"TMS confirmed {op.operation_type} (HTTP {resp.status_code})",
            actor="SYSTEM",
            metadata={"idempotency_key": op.idempotency_key, "status_code": resp.status_code},
        )
        add_audit(
            db,
            entity_type="tms_operation",
            entity_id=op.idempotency_key,
            actor="SYSTEM",
            action="tms_write_succeeded",
            metadata={"awb": case.awb, "operation_type": op.operation_type, "status": resp.status_code},
        )
    elif resp.uncertain:
        # CRITICAL: Timeout/lost response MUST NOT be blindly treated as failed or retried immediately!
        op.status = "UNCERTAIN_WRITE"
        op.last_error = f"{resp.error_code}: {resp.error_message}"
        op.next_retry_at = utcnow() + timedelta(seconds=30)
        append_timeline_event(
            case,
            "tms_write_uncertain",
            f"TMS {op.operation_type} timed out; awaiting reconciliation via GET /v1/shipments/{case.awb}",
            actor="SYSTEM",
            metadata={"idempotency_key": op.idempotency_key, "error_code": resp.error_code},
        )
        add_audit(
            db,
            entity_type="tms_operation",
            entity_id=op.idempotency_key,
            actor="SYSTEM",
            action="tms_write_uncertain",
            metadata={"awb": case.awb, "operation_type": op.operation_type, "error_code": resp.error_code},
        )
    elif resp.status_code == 0 or resp.status_code == 429 or resp.status_code >= 500:
        if op.attempt_count >= 5:
            op.status = "DLQ"
            case.state = "ESCALATED"
            case.escalated_at = utcnow()
            case.escalation_reason = f"TMS {op.operation_type} failed after {op.attempt_count} attempts"
            append_timeline_event(
                case,
                "tms_write_dlq",
                f"TMS {op.operation_type} moved to DLQ after {op.attempt_count} attempts",
                actor="SYSTEM",
            )
        else:
            op.status = "RETRYING"
            op.next_retry_at = utcnow() + timedelta(seconds=min(30 * (2 ** op.attempt_count), 600))
            append_timeline_event(
                case,
                "tms_write_retrying",
                f"TMS {op.operation_type} failed transiently ({resp.status_code}); retry scheduled",
                actor="SYSTEM",
            )
        op.last_error = f"{resp.error_code or resp.status_code}: {resp.error_message}"
    else:
        op.status = "FAILED"
        op.last_error = f"{resp.error_code or resp.status_code}: {resp.error_message}"
        case.state = "ESCALATED"
        case.escalated_at = utcnow()
        case.escalation_reason = f"TMS rejected {op.operation_type} ({resp.status_code})"
        append_timeline_event(
            case,
            "tms_write_failed",
            f"TMS rejected {op.operation_type} (HTTP {resp.status_code})",
            actor="SYSTEM",
        )
    return op


def _shipment_confirms_operation(shipment_data: dict[str, Any], op: TMSOperation) -> bool | None:
    """
    Inspects a GET /v1/shipments/{awb} payload to determine if an uncertain write
    already committed. Returns:
      - True  if evidence clearly confirms the write succeeded
      - False if shipment state clearly indicates the write did NOT commit
      - None  if inconclusive
    """
    if not isinstance(shipment_data, dict):
        return None
    timeline = shipment_data.get("timeline")
    status_str = str(shipment_data.get("status") or "").lower()
    op_type = op.operation_type.upper()

    if isinstance(timeline, list):
        for ev in timeline:
            ev_text = str(ev).lower()
            if op_type == "REATTEMPT":
                d = str(op.request_payload.get("date") or "").lower()
                if "reattempt" in ev_text and (not d or d in ev_text):
                    return True
            elif op_type == "ADDRESS_UPDATE":
                pin = str(op.request_payload.get("pincode") or "")
                if "address" in ev_text and (not pin or pin in ev_text):
                    return True
            elif op_type == "PREPAID" and "prepaid" in ev_text:
                return True
            elif op_type == "RTO" and "rto" in ev_text:
                return True
            elif op_type == "OPT_OUT" and ("opt-out" in ev_text or "opt_out" in ev_text):
                return True

    if op_type == "RTO" and "rto" in status_str:
        return True
    if op_type == "PREPAID" and str(shipment_data.get("payment_mode") or "").lower() == "prepaid":
        return True
    if op_type == "OPT_OUT" and shipment_data.get("opted_out") is True:
        return True
    if op_type == "ADDRESS_UPDATE":
        pin = str(op.request_payload.get("pincode") or "")
        addr = shipment_data.get("address") or {}
        if isinstance(addr, dict) and pin and str(addr.get("pincode") or "") == pin:
            return True
    if op_type == "REATTEMPT":
        reatt = shipment_data.get("reattempt") or {}
        if isinstance(reatt, dict) and reatt.get("date") == op.request_payload.get("date") and reatt.get("slot") == op.request_payload.get("slot"):
            return True

    # If shipment data was fetched cleanly and explicitly shows none of the above
    if shipment_data.get("awb") or shipment_data.get("status"):
        return False
    return None


def reconcile_uncertain_operation(
    db: Session,
    case: NDRCase,
    op: TMSOperation,
    tms_client: TMSClient | None,
) -> dict[str, Any]:
    """
    Reconciles an UNCERTAIN_WRITE operation by reading GET /v1/shipments/{awb}.
    - Never retries blindly before checking shipment state.
    - Never marks succeeded without positive evidence from TMS.
    """
    if op.status != "UNCERTAIN_WRITE":
        return {"op_id": op.id, "status": op.status, "action": "skipped_not_uncertain"}
    if tms_client is None:
        return {"op_id": op.id, "status": op.status, "action": "tms_unavailable"}

    resp = tms_client.get_shipment(case.awb)
    if not resp.ok:
        op.last_error = f"Reconciliation GET failed ({resp.status_code}): {resp.error_message}"
        return {"op_id": op.id, "status": op.status, "action": "reconcile_read_failed"}

    confirmed = _shipment_confirms_operation(resp.data, op)
    if confirmed is True:
        op.status = "SUCCEEDED"
        op.response_status = resp.status_code
        op.response_body = {"reconciled_from_shipment": resp.data}
        op.last_error = None
        op.next_retry_at = None
        if op.operation_type.upper() == "OPT_OUT":
            reg = db.get(OptOutRegistry, case.phone_hash)
            if reg:
                reg.tms_synced = True
        else:
            case.state = "RESOLVED"
            case.outcome = op.operation_type.lower()
            case.resolved_at = utcnow()
            case.tms_status = "closed"
        append_timeline_event(
            case,
            "tms_write_reconciled_succeeded",
            f"Reconciliation confirmed {op.operation_type} already succeeded in TMS (no duplicate retry sent)",
            actor="SYSTEM",
            metadata={"idempotency_key": op.idempotency_key},
        )
        add_audit(
            db,
            entity_type="tms_operation",
            entity_id=op.idempotency_key,
            actor="SYSTEM",
            action="uncertain_write_reconciled_succeeded",
            metadata={"awb": case.awb, "operation_type": op.operation_type},
        )
        return {"op_id": op.id, "status": op.status, "action": "confirmed_succeeded"}

    if confirmed is False:
        op.status = "RETRYING"
        op.next_retry_at = utcnow()
        append_timeline_event(
            case,
            "tms_write_reconciled_retry",
            f"Reconciliation showed {op.operation_type} did not commit; safe to retry with same idempotency key",
            actor="SYSTEM",
            metadata={"idempotency_key": op.idempotency_key},
        )
        add_audit(
            db,
            entity_type="tms_operation",
            entity_id=op.idempotency_key,
            actor="SYSTEM",
            action="uncertain_write_reconciled_safe_retry",
            metadata={"awb": case.awb, "operation_type": op.operation_type},
        )
        return {"op_id": op.id, "status": op.status, "action": "safe_to_retry"}

    # Inconclusive — stay UNCERTAIN_WRITE for operator review
    op.last_error = "Reconciliation inconclusive; staying UNCERTAIN_WRITE to avoid duplicates."
    return {"op_id": op.id, "status": op.status, "action": "inconclusive"}


def handle_customer_message(
    db: Session,
    case: NDRCase,
    text: str,
    settings: Settings,
    tms_client: TMSClient | None = None,
    ref_utc: datetime | None = None,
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
        ref_utc=ref_utc,
    )
    decision = process_customer_turn(
        ctx,
        text,
        pincode_checker=lambda pin: check_pincode_serviceability(
            db, pin, tms_client=tms_client, case=case, ttl_hours=settings.pincode_cache_ttl_hours
        ),
    )

    # G2: Enforce strictly isolated per-brand policy — prohibited actions CANNOT execute!
    policy = get_brand_policy(db, case.brand)
    if policy is not None:
        candidate_action = decision.tms_action or decision.pending_action
        if candidate_action in ("reattempt", "address_update", "prepaid", "rto") and not policy.allows_action(candidate_action):
            blocked_msg = {
                "en": f"Sorry, {policy.display_name} does not allow '{candidate_action}' via self-service chat. I've escalated this to our operations desk to assist you.",
                "hinglish": f"Maaf kijiye, {policy.display_name} chat par '{candidate_action}' allow nahi karta. Maine aapki request ops desk ko escalate kar di hai.",
                "hi": f"क्षमा करें, {policy.display_name} चैट के माध्यम से '{candidate_action}' की अनुमति नहीं देता। मैंने यह अनुरोध हमारी टीम को भेज दिया है।",
                "ta": f"மன்னிக்கவும், {policy.display_name} அரட்டை வழியாக '{candidate_action}' அனுமதிக்கவில்லை. உங்கள் கோரிக்கையை எங்கள் குழுவிற்கு அனுப்பியுள்ளேன்.",
            }.get(decision.language, f"Sorry, {policy.display_name} does not permit '{candidate_action}' via chat.")
            case.state = "ESCALATED"
            case.pending_action = None
            case.pending_payload = None
            case.escalation_reason = f"Brand policy for {policy.brand_name} prohibits action '{candidate_action}'"
            case.escalated_at = now
            case.version += 1
            cancel_pending_reminders(db, case.id, reason="brand_policy_escalation")
            append_timeline_event(
                case,
                "brand_policy_blocked",
                f"Blocked '{candidate_action}' per {policy.brand_name} configuration; escalated to ops",
                actor="SYSTEM",
                metadata={"brand": policy.brand_name, "blocked_action": candidate_action},
            )
            add_audit(
                db,
                entity_type="ndr_case",
                entity_id=case.awb,
                actor="SYSTEM",
                action="brand_policy_blocked",
                metadata={"brand": policy.brand_name, "blocked_action": candidate_action},
            )
            cost = _record_outbound_cost(db, settings, case.id)
            db.add(
                Message(
                    ndr_case_id=case.id,
                    direction="OUTBOUND",
                    sender="BOT",
                    language=decision.language,
                    body_redacted=blocked_msg,
                    intent="brand_policy_blocked",
                    guardrail_flags={"flags": ["brand_policy_prohibited"], "brand": policy.brand_name},
                    cost_inr=cost,
                )
            )
            return {"decision": "brand_policy_blocked", "state": case.state, "tms_status": None, "blocked_action": candidate_action}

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
        append_timeline_event(
            case,
            "opt_out",
            f"Customer opted out (STOP in {decision.language}); outreach & reminders permanently stopped",
            actor="BOT",
            metadata={"tms_op_status": op.status},
        )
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
    if decision.intent == "confirmation_rejected":
        cancel_unexecuted_tms_operations(
            db,
            case,
            reason="Superseded by customer confirmation rejection",
        )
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
    append_timeline_event(case, "human_takeover", f"Taken over by {agent_name}", actor=f"AGENT:{agent_name}")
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
    append_timeline_event(case, "released_to_bot", f"Returned to automation by {agent_name}", actor=f"AGENT:{agent_name}")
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
    voice_provider: VoiceProvider | None = None,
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
            append_timeline_event(case, "reminder_sent", "Single follow-up reminder sent", actor="BOT")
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
            append_timeline_event(
                case,
                "escalated_no_reply",
                f"Escalated to ops after {settings.escalate_after_minutes}m with no reply",
                actor="SYSTEM",
            )
            add_audit(
                db,
                entity_type="ndr_case",
                entity_id=case.awb,
                actor="SYSTEM",
                action="escalated_no_reply",
            )
            # Automatic voice fallback after 1 chat reminder + escalation (respects brand policy & opt-out)
            policy = get_brand_policy(db, case.brand)
            if policy is not None and policy.voice_enabled and bool(policy.restrictions.get("active", True)):
                trigger_outbound_voice_call(
                    db,
                    case,
                    to_phone=f"******{case.phone_last4}",
                    provider=voice_provider,
                    attempt_no=1,
                )

    return {"reminders_sent": sent_reminders, "escalations": escalations, "cancelled": cancelled}


# --- Bonus: Outbound Voice Call Orchestration (Twilio-backed, optional) ---
def trigger_outbound_voice_call(
    db: Session,
    case: NDRCase,
    *,
    to_phone: str,
    provider: VoiceProvider | None,
    attempt_no: int = 1,
) -> VoiceCall:
    """
    Triggers an idempotent outbound voice call after chat non-response:
    - Respects global OptOutRegistry (never calls opted-out customers).
    - Respects brand voice_enabled & voice_languages configuration.
    - Never places duplicate calls for the same (ndr_id, attempt_no).
    - Persists call events in tms_timeline_json and audit_logs.
    """
    idem_key = make_voice_idempotency_key(case.ndr_id, attempt_no)
    existing = db.scalar(select(VoiceCall).where(VoiceCall.idempotency_key == idem_key))
    if existing is not None:
        return existing

    policy = get_brand_policy(db, case.brand)
    lang = case.detected_language if case.detected_language in ("en", "hi", "ta") else "en"
    if policy is not None and lang not in policy.voice_languages:
        lang = policy.voice_languages[0] if policy.voice_languages else "en"

    script = build_voice_script(case.brand, lang)

    if case.state == "OPTED_OUT" or db.get(OptOutRegistry, case.phone_hash) is not None:
        call = VoiceCall(
            ndr_case_id=case.id,
            awb=case.awb,
            idempotency_key=idem_key,
            language=lang,
            status="BLOCKED_OPT_OUT",
            script_preview=script,
            last_error="Customer has opted out (STOP).",
        )
        db.add(call)
        db.flush()
        append_timeline_event(case, "voice_call_blocked", "Voice call blocked due to opt-out (STOP)", actor="SYSTEM")
        return call

    if policy is not None and not policy.voice_enabled:
        call = VoiceCall(
            ndr_case_id=case.id,
            awb=case.awb,
            idempotency_key=idem_key,
            language=lang,
            status="FAILED",
            script_preview=script,
            last_error=f"Voice calls disabled for brand {policy.brand_name}.",
        )
        db.add(call)
        db.flush()
        return call

    if policy is not None and attempt_no > max(policy.max_voice_attempts, 1):
        call = VoiceCall(
            ndr_case_id=case.id,
            awb=case.awb,
            idempotency_key=idem_key,
            language=lang,
            status="FAILED",
            script_preview=script,
            last_error=f"Max voice attempts ({policy.max_voice_attempts}) exceeded for {policy.brand_name}.",
        )
        db.add(call)
        db.flush()
        append_timeline_event(case, "voice_call_blocked", f"Voice call skipped: max attempts ({policy.max_voice_attempts}) reached", actor="SYSTEM")
        return call

    call = VoiceCall(
        ndr_case_id=case.id,
        awb=case.awb,
        idempotency_key=idem_key,
        language=lang,
        status="PENDING",
        script_preview=script,
    )
    db.add(call)
    db.flush()

    if provider is None:
        call.status = "UNAVAILABLE"
        call.last_error = "Voice provider credentials not configured (set VOICE_PROVIDER=twilio and TWILIO_* env vars)."
        append_timeline_event(case, "voice_call_unavailable", "Voice call queued/unavailable: Twilio credentials not configured", actor="SYSTEM")
        return call

    call.attempt_count += 1
    res = provider.place_call(
        to_phone=to_phone,
        awb=case.awb,
        brand=case.brand,
        language=lang,
        idempotency_key=idem_key,
    )
    call.status = res.status
    call.provider_call_sid = res.call_sid
    call.attempt_count = res.attempts
    call.last_error = res.error_message
    append_timeline_event(
        case,
        "voice_call_" + res.status.lower(),
        f"Outbound voice call ({lang}) status: {res.status}",
        actor="SYSTEM",
        metadata={"call_sid": res.call_sid, "idempotency_key": idem_key},
    )
    add_audit(
        db,
        entity_type="voice_call",
        entity_id=idem_key,
        actor="SYSTEM",
        action=f"voice_call_{res.status.lower()}",
        metadata={"awb": case.awb, "language": lang, "call_sid": res.call_sid},
    )
    return call


def record_voice_webhook_outcome(
    db: Session,
    *,
    call_sid: str | None = None,
    awb: str | None = None,
    call_status: str | None = None,
    digits: str | None = None,
) -> VoiceCall | None:
    call = None
    if call_sid:
        call = db.scalar(select(VoiceCall).where(VoiceCall.provider_call_sid == call_sid))
    if call is None and awb:
        call = db.scalar(select(VoiceCall).where(VoiceCall.awb == awb).order_by(VoiceCall.id.desc()))
    if call is None:
        return None

    case = db.get(NDRCase, call.ndr_case_id)
    if call_status:
        mapped = call_status.upper().replace("-", "_")
        call.status = mapped
    intent = map_dtmf_to_intent(digits)
    if intent:
        call.customer_response = intent
        if case is not None:
            if intent == "opt_out":
                case.state = "OPTED_OUT"
                case.outcome = "opt_out"
                case.opted_out_at = utcnow()
                if db.get(OptOutRegistry, case.phone_hash) is None:
                    db.add(OptOutRegistry(phone_hash=case.phone_hash, awb=case.awb, reason="voice_dtmf_stop"))
            append_timeline_event(
                case,
                "voice_call_response",
                f"Customer pressed DTMF {digits} -> {intent}",
                actor="CUSTOMER",
                metadata={"call_sid": call.provider_call_sid, "status": call.status},
            )
    elif case is not None and call_status:
        append_timeline_event(
            case,
            "voice_call_status",
            f"Voice call status updated: {call.status}",
            actor="SYSTEM",
            metadata={"call_sid": call.provider_call_sid},
        )
    return call
