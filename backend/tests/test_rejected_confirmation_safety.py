from __future__ import annotations

from datetime import datetime, timezone

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as main_mod
from app.config import Settings, get_settings
from app.db import Base, get_db
from app.models import AuditLog, TMSOperation
from app.service import (
    cancel_unexecuted_tms_operations,
    handle_customer_message,
    send_initial_outreach,
    upsert_ndr_event,
)
from app.tms_client import TMSClient
from app.worker import run_worker_tick

REF_WED = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)


def _static_db():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)


def _mock_tms_counting():
    posts: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            posts.append((req.url.path, req.headers.get("Idempotency-Key") or ""))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://mock-tms.local",
        api_key="mock-key",
        rate_limit_per_minute=600,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=lambda _s: None,
    )
    return client, posts


def test_confirm_queued_then_reject_cancels_op_and_blocks_worker_and_manual_retry(monkeypatch):
    Session = _static_db()
    settings = Settings(database_url="sqlite:///:memory:", auth_enabled=False)

    with Session() as db:
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_SAFE_1",
                "awb": "DLV_SAFE_1",
                "brand": "Bewakoof",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempted_at": REF_WED.isoformat(),
                "customer": {"name": "Ravi", "phone": "9000099991", "preferred_language": "hi"},
                "address": {"line1": "10 MG Road", "city": "Mumbai", "pincode": "400021"},
            },
            settings,
        )
        send_initial_outreach(db, case, settings)

        # 1. Propose slot -> CONFIRM_PENDING, then confirm 'हाँ' without TMS key -> AWAITING_TMS
        handle_customer_message(db, case, "कल दोपहर को डिलीवरी कर दीजिए", settings, tms_client=None, ref_utc=REF_WED)
        assert case.state == "CONFIRM_PENDING"
        handle_customer_message(db, case, "हाँ", settings, tms_client=None, ref_utc=REF_WED)
        db.commit()

        ops = db.scalars(select(TMSOperation).where(TMSOperation.ndr_case_id == case.id)).all()
        assert len(ops) == 1
        assert ops[0].status == "AWAITING_TMS"

        # 2. Customer proposes again and then rejects with 'नहीं'
        handle_customer_message(db, case, "कल दोपहर को डिलीवरी कर दीजिए", settings, tms_client=None, ref_utc=REF_WED)
        assert case.state == "CONFIRM_PENDING"
        res_rej = handle_customer_message(db, case, "नहीं", settings, tms_client=None, ref_utc=REF_WED)
        db.commit()

        assert res_rej["decision"] == "confirmation_rejected"
        assert case.state == "AWAITING_DETAILS"
        assert case.pending_action is None
        assert case.pending_payload is None

        # Rejection creates NO additional TMS operation and cancels the unexecuted one
        ops_after = db.scalars(select(TMSOperation).where(TMSOperation.ndr_case_id == case.id)).all()
        assert len(ops_after) == 1
        assert ops_after[0].status == "CANCELLED"
        assert "rejection" in (ops_after[0].last_error or "").lower()
        assert any(e.get("event_type") == "tms_operation_cancelled" for e in case.tms_timeline_json)
        assert db.scalar(select(AuditLog).where(AuditLog.action == "tms_operation_cancelled")) is not None

    # 3. Worker MUST NOT execute the cancelled operation
    tms, posts = _mock_tms_counting()
    try:
        stats = run_worker_tick(tms_client=tms, session_factory=Session)
        assert stats["tms_retries"] == 0
        assert len(posts) == 0

        # 4. Manual retry endpoint MUST NOT execute the cancelled operation & explains why
        def override_db():
            db = Session()
            try:
                yield db
            finally:
                db.close()

        main_mod.app.dependency_overrides[get_db] = override_db
        main_mod.app.dependency_overrides[get_settings] = lambda: settings
        monkeypatch.setattr(main_mod, "settings", settings)
        monkeypatch.setattr(main_mod, "get_tms_client", lambda: tms)
        try:
            client = TestClient(main_mod.app)
            r = client.post("/api/cases/DLV_SAFE_1/retry-tms")
            assert r.status_code == 200
            body = r.json()
            assert body["retried"] == 0
            assert len(body["skipped"]) == 1
            assert body["skipped"][0]["status"] == "CANCELLED"
            assert "cancelled" in body["message"].lower()
            assert len(posts) == 0
        finally:
            main_mod.app.dependency_overrides.clear()
    finally:
        tms.close()


def test_worker_skips_superseded_op_even_if_claimed_in_awaiting_details():
    """Defense-in-depth: if an AWAITING_TMS op somehow exists while case is AWAITING_DETAILS, worker cancels it."""
    Session = _static_db()
    settings = Settings(database_url="sqlite:///:memory:")
    with Session() as db:
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_SAFE_2",
                "awb": "DLV_SAFE_2",
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempted_at": REF_WED.isoformat(),
                "customer": {"name": "Asha", "phone": "9000099992", "preferred_language": "en"},
                "address": {"line1": "11 MG Road", "city": "Mumbai", "pincode": "400021"},
            },
            settings,
        )
        db.flush()
        case.state = "AWAITING_DETAILS"
        db.add(
            TMSOperation(
                ndr_case_id=case.id,
                awb=case.awb,
                operation_type="REATTEMPT",
                idempotency_key="dlv-reattempt-superseded-test",
                request_payload={"date": "2026-12-17", "slot": "morning"},
                status="AWAITING_TMS",
            )
        )
        db.commit()

    tms, posts = _mock_tms_counting()
    try:
        stats = run_worker_tick(tms_client=tms, session_factory=Session)
        assert stats["tms_retries"] == 0
        assert len(posts) == 0
        with Session() as db:
            op = db.scalar(select(TMSOperation).where(TMSOperation.awb == "DLV_SAFE_2"))
            assert op.status == "CANCELLED"
    finally:
        tms.close()


def test_valid_non_rejected_operation_still_executes_normally():
    Session = _static_db()
    settings = Settings(database_url="sqlite:///:memory:")
    with Session() as db:
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_SAFE_3",
                "awb": "DLV_SAFE_3",
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempted_at": REF_WED.isoformat(),
                "customer": {"name": "Kiran", "phone": "9000099993", "preferred_language": "hi"},
                "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400021"},
            },
            settings,
        )
        send_initial_outreach(db, case, settings)
        handle_customer_message(db, case, "कल शाम को भेज दीजिए", settings, tms_client=None, ref_utc=REF_WED)
        handle_customer_message(db, case, "हाँ", settings, tms_client=None, ref_utc=REF_WED)
        db.commit()
        assert case.state == "TMS_WRITING"

    tms, posts = _mock_tms_counting()
    try:
        stats = run_worker_tick(tms_client=tms, session_factory=Session)
        assert stats["tms_retries"] == 1
        assert len(posts) == 1
        with Session() as db:
            op = db.scalar(select(TMSOperation).where(TMSOperation.awb == "DLV_SAFE_3"))
            assert op.status == "SUCCEEDED"
    finally:
        tms.close()


def test_rejection_never_cancels_succeeded_or_uncertain_operations():
    Session = _static_db()
    settings = Settings(database_url="sqlite:///:memory:")
    with Session() as db:
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_SAFE_4",
                "awb": "DLV_SAFE_4",
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempted_at": REF_WED.isoformat(),
                "customer": {"name": "Neha", "phone": "9000099994", "preferred_language": "en"},
                "address": {"line1": "14 MG Road", "city": "Mumbai", "pincode": "400021"},
            },
            settings,
        )
        db.flush()
        op_ok = TMSOperation(
            ndr_case_id=case.id,
            awb=case.awb,
            operation_type="REATTEMPT",
            idempotency_key="dlv-ok-1",
            request_payload={"date": "2026-12-17", "slot": "morning"},
            status="SUCCEEDED",
        )
        op_unc = TMSOperation(
            ndr_case_id=case.id,
            awb=case.awb,
            operation_type="ADDRESS_UPDATE",
            idempotency_key="dlv-unc-1",
            request_payload={"pincode": "400021"},
            status="UNCERTAIN_WRITE",
        )
        op_pend = TMSOperation(
            ndr_case_id=case.id,
            awb=case.awb,
            operation_type="REATTEMPT",
            idempotency_key="dlv-pend-1",
            request_payload={"date": "2026-12-18", "slot": "evening"},
            status="RETRYING",
        )
        db.add_all([op_ok, op_unc, op_pend])
        db.commit()

        cancelled = cancel_unexecuted_tms_operations(db, case, reason="Superseded by customer rejection")
        db.commit()
        assert cancelled == 1
        assert db.get(TMSOperation, op_ok.id).status == "SUCCEEDED"
        assert db.get(TMSOperation, op_unc.id).status == "UNCERTAIN_WRITE"
        assert db.get(TMSOperation, op_pend.id).status == "CANCELLED"
