from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import Base
from app.engine import EngineContext, process_customer_turn
from app.models import TMSOperation
from app.service import handle_customer_message, send_initial_outreach, upsert_ndr_event
from app.tms_client import TMSClient

REF_WED = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)


def _make_session():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)()


def _make_mock_tms():
    posts = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            posts.append((req.url.path, req.content.decode("utf-8"), req.headers.get("Idempotency-Key")))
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


@pytest.mark.parametrize("reply", ["Haan", "Han", "Haan!", "  haan  ", "Ji haan", "हाँ", "हां", "Yes", "Okay", "Sure"])
def test_standalone_confirmations_confirm_pending_reattempt_and_preserve_date_slot(reply: str):
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:", tms_api_key="mock-key")
    tms, posts = _make_mock_tms()
    try:
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_CONF_1",
                "awb": "DLV_CONF_1",
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempted_at": REF_WED.isoformat(),
                "customer": {"name": "Ravi", "phone": "9000012345", "preferred_language": "hi"},
                "address": {"line1": "10 MG Road", "city": "Mumbai", "pincode": "400021"},
            },
            settings,
        )
        send_initial_outreach(db, case, settings)

        # Turn 1: propose tomorrow evening -> CONFIRM_PENDING
        r1 = handle_customer_message(db, case, "kal shaam ko bhej do", settings, tms_client=tms, ref_utc=REF_WED)
        assert r1["decision"] == "reattempt"
        assert case.state == "CONFIRM_PENDING"
        assert case.pending_action == "reattempt"
        saved_date = case.pending_payload["date"]
        saved_slot = case.pending_payload["slot"]
        assert saved_date == "2026-12-17"
        assert saved_slot == "evening"
        assert len(posts) == 0  # NO TMS write before confirmation!

        # Turn 2: standalone confirmation -> executes TMS write preserving exact date & slot
        r2 = handle_customer_message(db, case, reply, settings, tms_client=tms, ref_utc=REF_WED)
        assert r2["decision"] == "reattempt"
        assert r2["tms_status"] == "SUCCEEDED"
        assert case.state == "RESOLVED"
        assert case.outcome == "reattempt"
        assert len(posts) == 1

        op = db.scalar(select(TMSOperation).where(TMSOperation.ndr_case_id == case.id))
        assert op is not None
        assert op.request_payload["date"] == saved_date
        assert op.request_payload["slot"] == saved_slot
    finally:
        tms.close()


@pytest.mark.parametrize("reply", ["Nahi", "Nahin", "No", "Nope", "Nai", "Nahi!", "  nahi  ", "नहीं", "नही"])
def test_standalone_rejections_reject_pending_reattempt_without_tms_write(reply: str):
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:", tms_api_key="mock-key")
    tms, posts = _make_mock_tms()
    try:
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_REJ_1",
                "awb": "DLV_REJ_1",
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempted_at": REF_WED.isoformat(),
                "customer": {"name": "Sita", "phone": "9000012346", "preferred_language": "hi"},
                "address": {"line1": "11 MG Road", "city": "Mumbai", "pincode": "400021"},
            },
            settings,
        )
        send_initial_outreach(db, case, settings)

        handle_customer_message(db, case, "kal shaam ko bhej do", settings, tms_client=tms, ref_utc=REF_WED)
        assert case.state == "CONFIRM_PENDING"

        r2 = handle_customer_message(db, case, reply, settings, tms_client=tms, ref_utc=REF_WED)
        assert r2["decision"] == "confirmation_rejected"
        assert case.state == "AWAITING_DETAILS"
        assert case.pending_action is None
        assert case.pending_payload is None
        assert len(posts) == 0
    finally:
        tms.close()


@pytest.mark.parametrize(
    "unrelated",
    [
        "I went to Hanuman temple yesterday",
        "My friend said haan earlier but I am checking",
        "Nainital trip is delayed",
        "No problem I will check and tell you",
    ],
)
def test_unrelated_sentences_do_not_accidentally_confirm_or_reject(unrelated: str):
    ctx = EngineContext(
        reason_code="CUSTOMER_NOT_REACHABLE",
        city="Mumbai",
        brand="boAt",
        state="CONFIRM_PENDING",
        language="hinglish",
        pending_action="reattempt",
        pending_payload={"date": "2026-12-17", "slot": "evening"},
        ref_utc=REF_WED,
    )
    dec = process_customer_turn(ctx, unrelated)
    assert dec.tms_action is None
    assert dec.intent not in ("reattempt", "confirmation_rejected")


def test_confirmation_without_pending_action_does_not_execute_tms_write():
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:", tms_api_key="mock-key")
    tms, posts = _make_mock_tms()
    try:
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_NOPEND_1",
                "awb": "DLV_NOPEND_1",
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempted_at": REF_WED.isoformat(),
                "customer": {"name": "Amit", "phone": "9000012347", "preferred_language": "en"},
                "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400021"},
            },
            settings,
        )
        send_initial_outreach(db, case, settings)

        r = handle_customer_message(db, case, "Haan", settings, tms_client=tms, ref_utc=REF_WED)
        assert r["tms_status"] is None
        assert case.state == "AWAITING_DETAILS"
        assert len(posts) == 0
    finally:
        tms.close()
