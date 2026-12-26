from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.db import Base
from app.engine import EngineContext, process_customer_turn
from app.models import NDRCase, ScheduledJob
from app.service import (
    handle_customer_message,
    run_due_reminder_jobs,
    send_agent_message,
    send_initial_outreach,
    trigger_human_takeover,
    upsert_ndr_event,
)


def _make_session():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)()


def test_sunday_requested_date_is_not_silently_changed():
    # Sat 2026-12-19 UTC -> tomorrow (2026-12-20) is Sunday!
    ctx = EngineContext(
        reason_code="CUSTOMER_NOT_REACHABLE",
        city="Mumbai",
        brand="boAt",
        state="OUTREACH_SENT",
        language="en",
        ref_utc=datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc),
    )
    dec = process_customer_turn(ctx, "Please come tomorrow evening")
    assert dec.tms_action is None
    assert dec.intent == "reattempt_date_rejected"
    assert "sunday_rejected" in dec.guardrail_flags
    assert "Sunday" in dec.reply_text


def test_reminder_policy_max_one_then_escalate_and_cancel_on_stop():
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:", reminder_after_minutes=15, escalate_after_minutes=45)
    case, created = upsert_ndr_event(
        db,
        {
            "ndr_id": "NDR_TEST_1",
            "awb": "DLV_TEST_1",
            "brand": "Plum",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "attempted_at": datetime.now(timezone.utc).isoformat(),
            "customer": {"name": "Asha Rao", "phone": "9999911111", "preferred_language": "en"},
            "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400021"},
        },
        settings,
    )
    assert created
    send_initial_outreach(db, case, settings)
    db.commit()

    # Run at +16 min -> sends exactly 1 reminder
    t16 = case.outreach_sent_at + timedelta(minutes=16)
    res1 = run_due_reminder_jobs(db, settings, now=t16)
    assert res1["reminders_sent"] == 1
    assert case.reminder_count == 1
    assert case.state == "REMINDER_SENT"

    # Run again at +20 min -> does NOT send a second reminder
    t20 = case.outreach_sent_at + timedelta(minutes=20)
    res2 = run_due_reminder_jobs(db, settings, now=t20)
    assert res2["reminders_sent"] == 0

    # Run at +46 min -> escalates to ops
    t46 = case.outreach_sent_at + timedelta(minutes=46)
    res3 = run_due_reminder_jobs(db, settings, now=t46)
    assert res3["escalations"] == 1
    assert case.state == "ESCALATED"

    # Second case: STOP cancels reminders and blocks human agent messages
    case2, _ = upsert_ndr_event(
        db,
        {
            "ndr_id": "NDR_TEST_2",
            "awb": "DLV_TEST_2",
            "brand": "boAt",
            "reason_code": "ADDRESS_ISSUE",
            "attempted_at": datetime.now(timezone.utc).isoformat(),
            "customer": {"name": "Ravi Kumar", "phone": "9999922222", "preferred_language": "en"},
            "address": {"line1": "12 MG Road", "city": "Pune", "pincode": "411021"},
        },
        settings,
    )
    send_initial_outreach(db, case2, settings)
    handle_customer_message(db, case2, "STOP", settings, tms_client=None)
    db.commit()
    assert case2.state == "OPTED_OUT"
    pending_jobs = db.query(ScheduledJob).filter_by(ndr_case_id=case2.id, status="PENDING").count()
    assert pending_jobs == 0

    # Attempting to message opted-out customer must raise
    try:
        send_agent_message(db, case2, "Agent1", "Hello", settings)
        assert False, "Expected ValueError for opted-out customer"
    except ValueError:
        pass


def test_human_takeover_silences_bot():
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:")
    case, _ = upsert_ndr_event(
        db,
        {
            "ndr_id": "NDR_TEST_3",
            "awb": "DLV_TEST_3",
            "brand": "Bewakoof",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "attempted_at": datetime.now(timezone.utc).isoformat(),
            "customer": {"name": "Meera", "phone": "9999933333", "preferred_language": "en"},
            "address": {"line1": "44 Lane 2", "city": "Delhi", "pincode": "110016"},
        },
        settings,
    )
    send_initial_outreach(db, case, settings)
    trigger_human_takeover(db, case, "Fatima")
    res = handle_customer_message(db, case, "Deliver tomorrow morning", settings, tms_client=None)
    assert res["decision"] == "human_takeover_active"
    assert db.get(NDRCase, case.id).handler_mode == "HUMAN"
