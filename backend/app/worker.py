from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal
from app.ingestion import poll_tms_ndrs
from app.models import NDRCase, TMSOperation
from app.security import PIIRedactingFilter
from app.service import (
    add_audit,
    append_timeline_event,
    execute_tms_operation,
    is_operation_superseded,
    reconcile_uncertain_operation,
    run_due_reminder_jobs,
    send_initial_outreach,
)
from app.tms_client import TMSClient
from app.voice import TwilioVoiceProvider, VoiceProvider

logger = logging.getLogger("dellivery.worker")

STALE_PROCESSING_SECONDS = 120


def recover_stale_processing_ops(db: Session, *, now: datetime | None = None) -> int:
    """
    If a worker crashes mid-POST while an operation is PROCESSING, mark it
    UNCERTAIN_WRITE (NEVER blindly RETRYING) so reconciliation runs first.
    """
    current = now or datetime.now(timezone.utc)
    cutoff = current - timedelta(seconds=STALE_PROCESSING_SECONDS)
    stale = db.scalars(
        select(TMSOperation).where(
            TMSOperation.status == "PROCESSING",
            TMSOperation.updated_at <= cutoff,
        )
    ).all()
    for op in stale:
        op.status = "UNCERTAIN_WRITE"
        op.last_error = "Worker crash recovery: operation was stuck in PROCESSING; reconciling before retry."
        op.next_retry_at = current
        if op.ndr_case_id is not None:
            case = db.get(NDRCase, op.ndr_case_id)
            if case is not None:
                append_timeline_event(
                    case,
                    "tms_write_uncertain",
                    f"Recovered stale PROCESSING {op.operation_type} as UNCERTAIN_WRITE",
                    actor="SYSTEM",
                )
    return len(stale)


def claim_tms_operations(
    db: Session,
    eligible_statuses: list[str],
    *,
    limit: int = 10,
    now: datetime | None = None,
) -> list[int]:
    """
    Atomically claims eligible TMS operations so two concurrent workers CANNOT
    process the same operation simultaneously.
    - On PostgreSQL: uses SELECT ... FOR UPDATE SKIP LOCKED inside the transaction.
    - On SQLite / all dialects: also guards every claim with conditional UPDATE
      WHERE id = :id AND status IN (:eligible_statuses).
    Returns claimed operation IDs.
    """
    current = now or datetime.now(timezone.utc)
    stmt = (
        select(TMSOperation.id, TMSOperation.status)
        .where(
            TMSOperation.status.in_(eligible_statuses),
            (TMSOperation.next_retry_at.is_(None)) | (TMSOperation.next_retry_at <= current),
        )
        .order_by(TMSOperation.id)
        .limit(limit)
    )
    dialect = db.bind.dialect.name if db.bind is not None else ""
    if dialect == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    candidates = db.execute(stmt).all()
    claimed: list[int] = []
    for op_id, old_status in candidates:
        res = db.execute(
            update(TMSOperation)
            .where(TMSOperation.id == op_id, TMSOperation.status == old_status)
            .values(status="PROCESSING", updated_at=current)
        )
        if res.rowcount == 1:
            claimed.append(op_id)
    db.commit()
    return claimed


def run_worker_tick(
    tms_client: TMSClient | None = None,
    session_factory=SessionLocal,
    voice_provider: VoiceProvider | None = None,
) -> dict[str, int]:
    settings = get_settings()
    stats = {
        "outreach_sent": 0,
        "reminders_sent": 0,
        "escalations": 0,
        "stale_recovered": 0,
        "tms_reconciled": 0,
        "tms_retries": 0,
    }
    with session_factory() as db:
        # 1. Dispatch initial outreach for newly ingested NDR cases
        new_cases = db.scalars(
            select(NDRCase)
            .where(NDRCase.state == "NEW", NDRCase.handler_mode == "BOT")
            .order_by(NDRCase.attempted_at)
            .limit(settings.outreach_batch_size)
        ).all()
        for case in new_cases:
            msg = send_initial_outreach(db, case, settings)
            if msg is not None:
                stats["outreach_sent"] += 1
        db.commit()

        # 2. Execute persistent reminder / escalation jobs
        rem_stats = run_due_reminder_jobs(db, settings, voice_provider=voice_provider)
        stats["reminders_sent"] = rem_stats["reminders_sent"]
        stats["escalations"] = rem_stats["escalations"]
        db.commit()

        if tms_client is not None:
            # 3. Crash recovery: stale PROCESSING -> UNCERTAIN_WRITE
            stats["stale_recovered"] = recover_stale_processing_ops(db)
            db.commit()

            # 4. Atomically claim & reconcile UNCERTAIN_WRITE operations BEFORE any retry
            uncertain_ids = claim_tms_operations(db, ["UNCERTAIN_WRITE"], limit=10)
            for op_id in uncertain_ids:
                uop = db.get(TMSOperation, op_id)
                if uop is None or uop.ndr_case_id is None:
                    continue
                ucase = db.get(NDRCase, uop.ndr_case_id)
                if ucase is None:
                    continue
                # Temporarily restore status for reconcile_uncertain_operation check
                uop.status = "UNCERTAIN_WRITE"
                reconcile_uncertain_operation(db, ucase, uop, tms_client)
                stats["tms_reconciled"] += 1
                db.commit()

            # 5. Atomically claim & retry safe RETRYING / AWAITING_TMS / PENDING ops
            retry_ids = claim_tms_operations(db, ["RETRYING", "AWAITING_TMS", "PENDING"], limit=10)
            for op_id in retry_ids:
                op = db.get(TMSOperation, op_id)
                if op is None or op.ndr_case_id is None:
                    continue
                case = db.get(NDRCase, op.ndr_case_id)
                if case is None:
                    continue
                db.refresh(case)
                superseded, reason = is_operation_superseded(case, op)
                if superseded:
                    op.status = "CANCELLED"
                    op.last_error = reason
                    op.next_retry_at = None
                    append_timeline_event(
                        case,
                        "tms_operation_cancelled",
                        f"Worker skipped superseded {op.operation_type}: {reason}",
                        actor="SYSTEM",
                        metadata={"idempotency_key": op.idempotency_key},
                    )
                    add_audit(
                        db,
                        entity_type="tms_operation",
                        entity_id=op.idempotency_key,
                        actor="SYSTEM",
                        action="tms_operation_cancelled",
                        metadata={"awb": case.awb, "reason": reason},
                    )
                    db.commit()
                    continue
                execute_tms_operation(db, case, op.operation_type.lower(), op.request_payload, tms_client)
                stats["tms_retries"] += 1
                db.commit()

    return stats


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger().addFilter(PIIRedactingFilter())
    settings = get_settings()

    tms_client = None
    if settings.tms_configured:
        tms_client = TMSClient(
            base_url=settings.tms_base_url,
            api_key=settings.tms_api_key,
            rate_limit_per_minute=settings.tms_rate_limit_per_minute,
            max_retries=settings.tms_max_retries,
            timeout_seconds=settings.tms_timeout_seconds,
            redis_url=settings.redis_url,
        )
        logger.info("Worker started with live TMS client (Redis distributed rate limit enabled).")
    else:
        logger.warning("Worker started WITHOUT TMS_API_KEY; TMS polling/writes will wait safely.")

    voice_provider = None
    if settings.voice_configured:
        voice_provider = TwilioVoiceProvider(
            account_sid=settings.twilio_account_sid,
            auth_token=settings.twilio_auth_token,
            from_number=settings.twilio_from_number,
            webhook_base_url=settings.voice_webhook_base_url,
        )
        logger.info("Worker voice fallback enabled (Twilio).")

    last_poll = 0.0
    try:
        while True:
            now_mono = time.monotonic()
            if tms_client is not None and (now_mono - last_poll) >= settings.poll_interval_seconds:
                try:
                    with SessionLocal() as db:
                        res = poll_tms_ndrs(db, tms_client, settings, status="open")
                        logger.info("TMS poll result: %s", res)
                except Exception:
                    logger.exception("TMS poll tick failed")
                last_poll = now_mono

            try:
                stats = run_worker_tick(tms_client=tms_client, voice_provider=voice_provider)
                if any(stats.values()):
                    logger.info("Worker tick: %s", stats)
            except Exception:
                logger.exception("Worker tick error")

            time.sleep(max(settings.worker_tick_seconds, 2))
    finally:
        if tms_client is not None:
            tms_client.close()
        if voice_provider is not None:
            voice_provider.close()


if __name__ == "__main__":
    main()
