from __future__ import annotations

import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.models import NDRCase, ScheduledJob, TMSOperation
from app.worker import claim_tms_operations, recover_stale_processing_ops


PG_URL = os.environ.get("POSTGRES_TEST_URL") or (
    os.environ.get("DATABASE_URL") if (os.environ.get("DATABASE_URL") or "").startswith("postgresql") else ""
)


@pytest.mark.skipif(not PG_URL, reason="POSTGRES_TEST_URL / PostgreSQL DATABASE_URL not configured")
def test_postgres_skip_locked_idempotency_and_crash_recovery():
    eng = create_engine(PG_URL, pool_pre_ping=True)
    SessionPG = sessionmaker(bind=eng, autoflush=False, autocommit=False)
    uid = uuid.uuid4().hex[:8].upper()
    awb = f"DLVPG{uid}"
    ndr_id = f"NDRPG{uid}"
    idem_key = f"dlv-pg-{uid}"

    case_id: int | None = None
    try:
        with SessionPG() as db:
            case = NDRCase(
                ndr_id=ndr_id,
                awb=awb,
                brand="boAt",
                reason_code="CUSTOMER_NOT_REACHABLE",
                attempted_at=datetime.now(timezone.utc),
                phone_hash=f"hash-{uid}",
                state="CONFIRM_PENDING",
            )
            db.add(case)
            db.flush()
            case_id = case.id

            op = TMSOperation(
                ndr_case_id=case.id,
                awb=awb,
                operation_type="REATTEMPT",
                idempotency_key=idem_key,
                request_payload={"date": "2026-12-28", "slot": "afternoon"},
                status="PENDING",
            )
            db.add(op)
            db.add(
                ScheduledJob(
                    ndr_case_id=case.id,
                    job_type="SEND_REMINDER",
                    run_at=datetime.now(timezone.utc) + timedelta(minutes=15),
                    status="PENDING",
                )
            )
            db.commit()

        # 1. Duplicate idempotency_key rejected by PostgreSQL UNIQUE constraint
        with SessionPG() as db:
            db.add(
                TMSOperation(
                    ndr_case_id=case_id,
                    awb=awb,
                    operation_type="REATTEMPT",
                    idempotency_key=idem_key,
                    request_payload={},
                    status="PENDING",
                )
            )
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

        # 2. Concurrent FOR UPDATE SKIP LOCKED claim across 2 workers claims exactly once
        def claim_once():
            with SessionPG() as db:
                return claim_tms_operations(db, ["PENDING"], limit=10)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(claim_once)
            f2 = pool.submit(claim_once)
            c1, c2 = f1.result(), f2.result()

        with SessionPG() as db:
            op_row = db.scalar(select(TMSOperation).where(TMSOperation.idempotency_key == idem_key))
            assert op_row is not None
            assert op_row.id in (c1 + c2)
            assert (op_row.id in c1) != (op_row.id in c2)
            assert op_row.status == "PROCESSING"

            # 3. Crash recovery moves stale PROCESSING -> UNCERTAIN_WRITE
            op_row.updated_at = datetime.now(timezone.utc) - timedelta(seconds=300)
            db.commit()

            recovered = recover_stale_processing_ops(db)
            db.commit()
            assert recovered >= 1
            db.refresh(op_row)
            assert op_row.status == "UNCERTAIN_WRITE"
    finally:
        if case_id is not None:
            with SessionPG() as db:
                c = db.get(NDRCase, case_id)
                if c is not None:
                    db.delete(c)
                    db.commit()
        eng.dispose()
