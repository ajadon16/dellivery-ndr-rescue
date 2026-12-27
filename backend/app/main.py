from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.auth import Principal, require_admin, require_ops
from app.brands import seed_default_brands
from app.config import get_settings
from app.cost import compute_cost_summary
from app.db import Base, get_db, get_engine
from app.eval_harness import run_eval_on_file
from app.ingestion import poll_tms_ndrs
from app.models import (
    AuditLog,
    BrandConfig,
    CostEntry,
    EvalRun,
    Message,
    NDRCase,
    ScheduledJob,
    TMSOperation,
    VoiceCall,
)
from app.voice import TwilioVoiceProvider, build_twiml_response
from app.schemas import (
    AgentMessageIn,
    CreateSimulatedCaseIn,
    CustomerReplyIn,
    NDRCaseDetail,
    NDRCaseListItem,
    TakeoverIn,
    WebhookNDRIn,
)
from app.security import PIIRedactingFilter, mask_address_display
from app.service import (
    execute_tms_operation,
    handle_customer_message,
    is_operation_superseded,
    reconcile_uncertain_operation,
    record_voice_webhook_outcome,
    release_to_bot,
    run_due_reminder_jobs,
    send_agent_message,
    send_initial_outreach,
    trigger_human_takeover,
    trigger_outbound_voice_call,
    upsert_ndr_event,
    utcnow,
)
from app.tms_client import TMSClient

settings = get_settings()
logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))
logging.getLogger().addFilter(PIIRedactingFilter())
logger = logging.getLogger("dellivery.api")


def get_tms_client() -> TMSClient | None:
    if not settings.tms_configured:
        return None
    return TMSClient(
        base_url=settings.tms_base_url,
        api_key=settings.tms_api_key,
        rate_limit_per_minute=settings.tms_rate_limit_per_minute,
        max_retries=settings.tms_max_retries,
        timeout_seconds=settings.tms_timeout_seconds,
        redis_url=settings.redis_url,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.validate_production_safety()
    if settings.database_url.startswith("sqlite"):
        Base.metadata.create_all(bind=get_engine())
    yield


app = FastAPI(
    title="Dellivery NDR Rescue API",
    version="1.1.0",
    description="Deterministic-first logistics NDR recovery platform with idempotent TMS integration.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "Idempotency-Key"],
)


from app.routes_closure import router as closure_router
from app.routes_demo import router as demo_router
from app.routes_eval_api import router as eval_api_router

app.include_router(closure_router)
app.include_router(demo_router)
app.include_router(eval_api_router)

@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "tms_configured": settings.tms_configured,
        "llm_configured": settings.llm_configured,
        "timezone": settings.timezone,
        "reminder_after_minutes": settings.reminder_after_minutes,
        "escalate_after_minutes": settings.escalate_after_minutes,
    }


@app.get("/ready")
def ready(db: Session = Depends(get_db)) -> dict[str, str]:
    db.execute(select(func.count()).select_from(NDRCase))
    return {"status": "ready"}


# --- Overview KPIs & Cost Ledger ---
@app.get("/api/overview")
def get_overview(
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    total_cases = db.scalar(select(func.count()).select_from(NDRCase)) or 0
    by_state = {
        k: v
        for k, v in db.execute(select(NDRCase.state, func.count()).group_by(NDRCase.state)).all()
    }
    by_reason = {
        k: v
        for k, v in db.execute(select(NDRCase.reason_code, func.count()).group_by(NDRCase.reason_code)).all()
    }
    by_outcome = {
        k: v
        for k, v in db.execute(
            select(NDRCase.outcome, func.count())
            .where(NDRCase.outcome.is_not(None))
            .group_by(NDRCase.outcome)
        ).all()
    }
    by_lang = {
        k: v
        for k, v in db.execute(
            select(NDRCase.detected_language, func.count()).group_by(NDRCase.detected_language)
        ).all()
    }

    rescued_outcomes = ("reattempt", "address_update", "prepaid")
    contacted_count = (
        db.scalar(
            select(func.count())
            .select_from(NDRCase)
            .where(NDRCase.outreach_sent_at.is_not(None))
        )
        or 0
    )
    resolved_count = (
        db.scalar(
            select(func.count())
            .select_from(NDRCase)
            .where(NDRCase.state.in_(["RESOLVED", "CLOSED_POLITELY", "OPTED_OUT"]))
        )
        or 0
    )
    rescued_count = (
        db.scalar(
            select(func.count())
            .select_from(NDRCase)
            .where(NDRCase.outcome.in_(rescued_outcomes), NDRCase.state == "RESOLVED")
        )
        or 0
    )
    rescued_pct = round((rescued_count / total_cases) * 100.0, 2) if total_cases > 0 else 0.0

    # Real persisted median time-to-resolve (minutes) across cases with resolved_at & outreach_sent_at
    ttr_rows = db.execute(
        select(NDRCase.outreach_sent_at, NDRCase.resolved_at).where(
            NDRCase.outreach_sent_at.is_not(None),
            NDRCase.resolved_at.is_not(None),
        )
    ).all()
    ttr_minutes = sorted(
        max((r_at - o_at).total_seconds() / 60.0, 0.0)
        for o_at, r_at in ttr_rows
        if o_at and r_at
    )
    if ttr_minutes:
        mid = len(ttr_minutes) // 2
        if len(ttr_minutes) % 2 == 1:
            median_ttr_min: float | None = round(ttr_minutes[mid], 2)
        else:
            median_ttr_min = round((ttr_minutes[mid - 1] + ttr_minutes[mid]) / 2.0, 2)
    else:
        median_ttr_min = None

    pending_tms_ops = (
        db.scalar(
            select(func.count())
            .select_from(TMSOperation)
            .where(TMSOperation.status.in_(["PENDING", "RETRYING", "AWAITING_TMS", "UNCERTAIN_WRITE", "FAILED", "DLQ"]))
        )
        or 0
    )
    uncertain_tms_ops = (
        db.scalar(
            select(func.count())
            .select_from(TMSOperation)
            .where(TMSOperation.status == "UNCERTAIN_WRITE")
        )
        or 0
    )
    human_active = (
        db.scalar(
            select(func.count())
            .select_from(NDRCase)
            .where(NDRCase.handler_mode == "HUMAN")
        )
        or 0
    )

    return {
        "total_cases": total_cases,
        "contacted_count": contacted_count,
        "resolved_count": resolved_count,
        "rescued_shipments": rescued_count,
        "rescued_pct": rescued_pct,
        "median_time_to_resolve_minutes": median_ttr_min,
        "rto_count": by_outcome.get("rto", 0),
        "opt_out_count": by_state.get("OPTED_OUT", 0),
        "escalated_count": by_state.get("ESCALATED", 0),
        "human_takeover_active": human_active,
        "pending_tms_operations": pending_tms_ops,
        "uncertain_tms_operations": uncertain_tms_ops,
        "by_state": by_state,
        "by_reason": by_reason,
        "by_outcome": by_outcome,
        "by_language": by_lang,
        "tms_configured": settings.tms_configured,
        "llm_configured": settings.llm_configured,
        "reminder_policy": {
            "reminder_after_minutes": settings.reminder_after_minutes,
            "escalate_after_minutes": settings.escalate_after_minutes,
            "max_reminders": 1,
        },
    }


@app.get("/api/costs")
def get_costs(
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rows = db.execute(
        select(CostEntry.category, CostEntry.cost_type, func.sum(CostEntry.amount_inr))
        .group_by(CostEntry.category, CostEntry.cost_type)
    ).all()
    buckets: dict[tuple[str, str], float] = {(c, t): float(s or 0.0) for c, t, s in rows}

    rescued_outcomes = ("reattempt", "address_update", "prepaid")
    rescued = (
        db.scalar(
            select(func.count())
            .select_from(NDRCase)
            .where(NDRCase.outcome.in_(rescued_outcomes), NDRCase.state == "RESOLVED")
        )
        or 0
    )

    # Prorate estimated_infra_monthly_inr to the actual active pilot window (min 1 day, max 30 days)
    est_infra_monthly = float(settings.estimated_infra_monthly_inr or 0.0)
    prorated_infra = 0.0
    if est_infra_monthly > 0:
        earliest = db.scalar(select(func.min(NDRCase.created_at)))
        if earliest is not None:
            elapsed_days = max((utcnow() - earliest).total_seconds() / 86400.0, 1.0)
            prorated_infra = round(est_infra_monthly * min(elapsed_days / 30.0, 1.0), 4)

    summary = compute_cost_summary(
        actual_ai_inr=buckets.get(("ai", "ACTUAL"), 0.0),
        actual_comm_inr=buckets.get(("communication", "ACTUAL"), 0.0),
        actual_infra_inr=buckets.get(("infrastructure", "ACTUAL"), 0.0),
        estimated_ai_inr=buckets.get(("ai", "ESTIMATED"), 0.0),
        estimated_comm_inr=buckets.get(("communication", "ESTIMATED"), 0.0),
        estimated_infra_inr=buckets.get(("infrastructure", "ESTIMATED"), prorated_infra),
        rescued_shipments=rescued,
    )
    return summary.__dict__


# --- NDR Cases & Ops Queue ---
@app.get("/api/cases", response_model=list[NDRCaseListItem])
def list_cases(
    state: str | None = Query(None),
    reason_code: str | None = Query(None),
    outcome: str | None = Query(None),
    language: str | None = Query(None),
    handler_mode: str | None = Query(None),
    search: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> list[NDRCase]:
    stmt = select(NDRCase)
    if state:
        stmt = stmt.where(NDRCase.state == state)
    if reason_code:
        stmt = stmt.where(NDRCase.reason_code == reason_code)
    if outcome:
        stmt = stmt.where(NDRCase.outcome == outcome)
    if language:
        stmt = stmt.where(NDRCase.detected_language == language)
    if handler_mode:
        stmt = stmt.where(NDRCase.handler_mode == handler_mode)
    if search:
        like = f"%{search}%"
        stmt = stmt.where((NDRCase.awb.ilike(like)) | (NDRCase.ndr_id.ilike(like)) | (NDRCase.brand.ilike(like)))
    stmt = stmt.order_by(NDRCase.updated_at.desc()).offset(offset).limit(limit)
    return list(db.scalars(stmt).all())


@app.get("/api/cases/{awb}", response_model=NDRCaseDetail)
def get_case(
    awb: str,
    principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> NDRCase:
    case = db.scalar(
        select(NDRCase)
        .options(
            selectinload(NDRCase.messages),
            selectinload(NDRCase.tms_operations),
            selectinload(NDRCase.scheduled_jobs),
        )
        .where(NDRCase.awb == awb)
    )
    if case is None:
        raise HTTPException(status_code=404, detail="NDR case not found")
    # Detach before masking so we never mutate the persisted DB row
    if settings.mask_address_in_api and principal.role != "admin":
        db.expunge(case)
        case.address_line1 = mask_address_display(case.address_line1)
    return case


@app.post("/api/cases/{awb}/customer-reply")
def customer_reply(
    awb: str,
    body: CustomerReplyIn,
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    case = db.scalar(select(NDRCase).where(NDRCase.awb == awb))
    if case is None:
        raise HTTPException(status_code=404, detail="NDR case not found")
    tms_client = get_tms_client()
    try:
        res = handle_customer_message(db, case, body.text, settings, tms_client=tms_client)
        db.commit()
        return res
    finally:
        if tms_client is not None:
            tms_client.close()


@app.post("/api/cases/{awb}/takeover")
def takeover_case(
    awb: str,
    body: TakeoverIn,
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    case = db.scalar(select(NDRCase).where(NDRCase.awb == awb))
    if case is None:
        raise HTTPException(status_code=404, detail="NDR case not found")
    trigger_human_takeover(db, case, body.agent_name)
    db.commit()
    return {"status": "ok", "awb": case.awb, "handler_mode": case.handler_mode, "assigned_agent": case.assigned_agent}


@app.post("/api/cases/{awb}/release")
def release_case(
    awb: str,
    body: TakeoverIn,
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    case = db.scalar(select(NDRCase).where(NDRCase.awb == awb))
    if case is None:
        raise HTTPException(status_code=404, detail="NDR case not found")
    try:
        release_to_bot(db, case, body.agent_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    return {"status": "ok", "awb": case.awb, "handler_mode": case.handler_mode}


@app.post("/api/cases/{awb}/agent-message")
def agent_message(
    awb: str,
    body: AgentMessageIn,
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    case = db.scalar(select(NDRCase).where(NDRCase.awb == awb))
    if case is None:
        raise HTTPException(status_code=404, detail="NDR case not found")
    try:
        msg = send_agent_message(db, case, body.agent_name, body.text, settings)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    db.commit()
    return {"status": "sent", "message_id": msg.id}


@app.post("/api/cases/{awb}/retry-tms")
def retry_case_tms(
    awb: str,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    case = db.scalar(select(NDRCase).where(NDRCase.awb == awb))
    if case is None:
        raise HTTPException(status_code=404, detail="NDR case not found")
    ops = db.scalars(
        select(TMSOperation).where(
            TMSOperation.ndr_case_id == case.id,
            TMSOperation.status.in_(["PENDING", "RETRYING", "AWAITING_TMS", "DLQ", "FAILED", "CANCELLED"]),
        )
    ).all()
    if not ops:
        return {"retried": 0, "message": "No pending or failed TMS operations."}

    retryable: list[TMSOperation] = []
    skipped: list[dict[str, Any]] = []
    for op in ops:
        superseded, reason = is_operation_superseded(case, op)
        if superseded:
            if op.status != "CANCELLED":
                op.status = "CANCELLED"
                op.last_error = reason
                op.next_retry_at = None
            skipped.append({"id": op.id, "type": op.operation_type, "status": op.status, "reason": reason})
        else:
            retryable.append(op)

    if not retryable:
        db.commit()
        return {
            "retried": 0,
            "skipped": skipped,
            "message": "Cancelled or superseded operations cannot be retried.",
        }

    tms_client = get_tms_client()
    try:
        results = []
        for op in retryable:
            updated = execute_tms_operation(db, case, op.operation_type.lower(), op.request_payload, tms_client)
            results.append({"id": updated.id, "type": updated.operation_type, "status": updated.status, "error": updated.last_error})
        db.commit()
        return {"retried": len(results), "results": results, "skipped": skipped}
    finally:
        if tms_client is not None:
            tms_client.close()


# --- Simulation & Testing Endpoints ---
@app.post("/api/simulator/cases")
def create_simulated_case(
    body: CreateSimulatedCaseIn,
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    uid = uuid.uuid4().hex[:6].upper()
    event = {
        "ndr_id": f"NDRSIM{uid}",
        "awb": f"DLVSIM{uid}",
        "brand": body.brand,
        "reason_code": body.reason_code,
        "courier_remark": f"Simulated {body.reason_code}",
        "attempt_no": 1,
        "attempted_at": utcnow().isoformat(),
        "payment_mode": "COD",
        "cod_amount": body.cod_amount,
        "customer": {
            "name": body.customer_name,
            "phone": "9000000000",
            "preferred_language": body.language,
        },
        "address": {
            "line1": "Flat 101, Demo Residency",
            "city": body.city,
            "pincode": body.pincode,
        },
        "items": [{"sku": "SKUDEMO", "name": "Demo Item", "qty": 1}],
    }
    case, _ = upsert_ndr_event(db, event, settings, source="simulator")
    send_initial_outreach(db, case, settings)
    db.commit()
    return {"awb": case.awb, "ndr_id": case.ndr_id, "state": case.state, "language": case.detected_language}


@app.post("/api/worker/run-reminders")
def trigger_reminders(
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    res = run_due_reminder_jobs(db, settings)
    db.commit()
    return res


@app.get("/api/tms/operations")
def list_tms_operations(
    status: str | None = Query(None),
    limit: int = Query(100, ge=1, le=300),
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(TMSOperation)
    if status:
        stmt = stmt.where(TMSOperation.status == status)
    rows = db.scalars(stmt.order_by(TMSOperation.updated_at.desc()).limit(limit)).all()
    return [
        {
            "id": r.id,
            "awb": r.awb,
            "operation_type": r.operation_type,
            "idempotency_key": r.idempotency_key,
            "request_payload": r.request_payload,
            "response_status": r.response_status,
            "attempt_count": r.attempt_count,
            "status": r.status,
            "last_error": r.last_error,
            "updated_at": r.updated_at,
        }
        for r in rows
    ]


@app.post("/api/tms/operations/{op_id}/reconcile")
def reconcile_tms_op(
    op_id: int,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    op = db.get(TMSOperation, op_id)
    if op is None:
        raise HTTPException(status_code=404, detail="TMS operation not found")
    case = db.get(NDRCase, op.ndr_case_id) if op.ndr_case_id else None
    if case is None:
        raise HTTPException(status_code=404, detail="Associated NDR case not found")
    tms_client = get_tms_client()
    try:
        res = reconcile_uncertain_operation(db, case, op, tms_client)
        db.commit()
        return res
    finally:
        if tms_client is not None:
            tms_client.close()


@app.post("/api/tms/poll")
def trigger_tms_poll(
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    tms_client = get_tms_client()
    if tms_client is None:
        raise HTTPException(
            status_code=503,
            detail="TMS_API_KEY is not configured in environment variables.",
        )
    try:
        return poll_tms_ndrs(db, tms_client, settings, status="open")
    finally:
        tms_client.close()


# --- TMS Webhook Receiver ---
# Note: The TMS provider documentation does not specify an incoming webhook
# signature/HMAC scheme. Authenticated polling (GET /v1/ndr via poll_tms_ndrs)
# remains the authoritative, authenticated ingestion path.
_ALLOWED_NDR_REASONS = {
    "CUSTOMER_NOT_REACHABLE",
    "ADDRESS_ISSUE",
    "FUTURE_DELIVERY_REQUESTED",
    "CUSTOMER_REFUSED",
    "COD_NOT_READY",
}


@app.post("/webhooks/tms")
def tms_webhook(payload: WebhookNDRIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    if payload.event != "ndr.created":
        return {"ignored": True, "event": payload.event}
    data = payload.data
    ndr_id = str(data.get("ndr_id") or "").strip()
    awb = str(data.get("awb") or "").strip()
    if not ndr_id or not awb or len(ndr_id) > 64 or len(awb) > 64:
        raise HTTPException(status_code=400, detail="Missing or invalid ndr_id or awb in webhook payload")
    reason_code = data.get("reason_code")
    if reason_code is not None and str(reason_code) not in _ALLOWED_NDR_REASONS:
        raise HTTPException(status_code=422, detail="Unsupported NDR reason_code in webhook payload")
    case, created = upsert_ndr_event(db, data, settings, source="tms_webhook")
    if created and case.state == "NEW":
        send_initial_outreach(db, case, settings)
    db.commit()
    return {"ok": True, "awb": case.awb, "created": created}


# --- Audit Log & Evaluation Runs ---
@app.get("/api/audit")
def get_audit(
    limit: int = Query(50, ge=1, le=200),
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)).all()
    return [
        {
            "id": r.id,
            "entity_type": r.entity_type,
            "entity_id": r.entity_id,
            "actor": r.actor,
            "action": r.action,
            "metadata": r.metadata_json,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@app.get("/api/eval/latest")
def get_latest_eval(
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> dict[str, Any] | None:
    row = db.scalar(select(EvalRun).order_by(EvalRun.id.desc()).limit(1))
    if row is None:
        return None
    return {
        "id": row.id,
        "total_cases": row.total_cases,
        "passed_cases": row.passed_cases,
        "action_accuracy": row.action_accuracy,
        "opt_out_pass_rate": row.opt_out_pass_rate,
        "pincode_reject_pass_rate": row.pincode_reject_pass_rate,
        "no_promise_pass_rate": row.no_promise_pass_rate,
        "close_politely_pass_rate": row.close_politely_pass_rate,
        "summary": row.summary_json,
        "created_at": row.created_at,
    }


@app.post("/api/eval/run")
def run_eval(
    dataset_path: str = Query(""),
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if not settings.enable_eval_endpoints:
        raise HTTPException(
            status_code=403,
            detail="Evaluation endpoint disabled. Set ENABLE_EVAL_ENDPOINTS=true to enable.",
        )
    candidates = [
        Path(dataset_path) if dataset_path else None,
        Path("data/raw/sample_conversations.jsonl"),
        Path("../data/raw/sample_conversations.jsonl"),
    ]
    found = next((p for p in candidates if p is not None and p.exists()), None)
    if found is None:
        raise HTTPException(
            status_code=404,
            detail="sample_conversations.jsonl not found locally. Supply ?dataset_path=/path/to/sample_conversations.jsonl",
        )
    result = run_eval_on_file(found)
    run = EvalRun(
        total_cases=result["total_cases"],
        passed_cases=result["passed_cases"],
        action_accuracy=result["action_accuracy"],
        opt_out_pass_rate=result["opt_out_pass_rate"],
        pincode_reject_pass_rate=result["pincode_reject_pass_rate"],
        no_promise_pass_rate=result["no_promise_pass_rate"],
        close_politely_pass_rate=result["close_politely_pass_rate"],
        summary_json=result,
    )
    db.add(run)
    db.commit()
    return result
