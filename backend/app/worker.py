from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.ingestion import poll_tms_ndrs
from app.models import NDRCase, TMSOperation
from app.security import PIIRedactingFilter
from app.service import (
    execute_tms_operation,
    run_due_reminder_jobs,
    send_initial_outreach,
)
from app.tms_client import TMSClient

logger = logging.getLogger("dellivery.worker")


def run_worker_tick(tms_client: TMSClient | None = None) -> dict[str, int]:
    settings = get_settings()
    stats = {
        "outreach_sent": 0,
        "reminders_sent": 0,
        "escalations": 0,
        "tms_retries": 0,
    }
    with SessionLocal() as db:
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
        rem_stats = run_due_reminder_jobs(db, settings)
        stats["reminders_sent"] = rem_stats["reminders_sent"]
        stats["escalations"] = rem_stats["escalations"]
        db.commit()

        # 3. Retry pending / failed TMS operations whose backoff has elapsed
        if tms_client is not None:
            now = datetime.now(timezone.utc)
            ops = db.scalars(
                select(TMSOperation)
                .where(
                    TMSOperation.status.in_(["RETRYING", "AWAITING_TMS", "PENDING"]),
                    (TMSOperation.next_retry_at.is_(None)) | (TMSOperation.next_retry_at <= now),
                )
                .limit(10)
            ).all()
            for op in ops:
                if op.ndr_case_id is None:
                    continue
                case = db.get(NDRCase, op.ndr_case_id)
                if case is None:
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
        )
        logger.info("Worker started with live TMS client.")
    else:
        logger.warning("Worker started WITHOUT TMS_API_KEY; TMS polling/writes will wait safely.")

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
                stats = run_worker_tick(tms_client=tms_client)
                if any(stats.values()):
                    logger.info("Worker tick: %s", stats)
            except Exception:
                logger.exception("Worker tick error")

            time.sleep(max(settings.worker_tick_seconds, 2))
    finally:
        if tms_client is not None:
            tms_client.close()


if __name__ == "__main__":
    main()
