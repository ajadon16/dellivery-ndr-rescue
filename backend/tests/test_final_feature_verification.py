from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as main_mod
from app.brands import get_brand_policy, seed_default_brands
from app.config import Settings, get_settings
from app.db import Base, get_db
from app.models import VoiceCall
from app.service import (
    handle_customer_message,
    record_voice_webhook_outcome,
    run_due_reminder_jobs,
    send_initial_outreach,
    trigger_outbound_voice_call,
    upsert_ndr_event,
)
from app.tms_client import TMSClient
from app.voice import TwilioVoiceProvider


def _static_db():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)


def test_automatic_voice_fallback_after_no_reply_workflow():
    TS = _static_db()
    settings = Settings(database_url="sqlite:///:memory:", reminder_after_minutes=15, escalate_after_minutes=45)
    calls_placed = 0

    def twilio_ok(_req: httpx.Request) -> httpx.Response:
        nonlocal calls_placed
        calls_placed += 1
        return httpx.Response(201, json={"sid": f"CA_AUTO_{calls_placed}"})

    provider = TwilioVoiceProvider(
        account_sid="AC_MOCK", auth_token="AUTH_MOCK", from_number="+911100000000",
        webhook_base_url="https://ops.example",
        http_client=httpx.Client(transport=httpx.MockTransport(twilio_ok)),
    )

    with TS() as db:
        seed_default_brands(db)
        # boAt has voice_enabled=True
        c_boat, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_AUTOV_1", "awb": "DLV_AUTOV_1", "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE", "attempted_at": datetime.now(timezone.utc).isoformat(),
                "customer": {"name": "Neha", "phone": "9777711111", "preferred_language": "hi"},
                "address": {"line1": "1 St", "city": "Delhi", "pincode": "110016"},
            },
            settings,
        )
        # Bewakoof has voice_enabled=False
        c_bw, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_AUTOV_2", "awb": "DLV_AUTOV_2", "brand": "Bewakoof",
                "reason_code": "CUSTOMER_NOT_REACHABLE", "attempted_at": datetime.now(timezone.utc).isoformat(),
                "customer": {"name": "Arun", "phone": "9777722222", "preferred_language": "en"},
                "address": {"line1": "2 St", "city": "Mumbai", "pincode": "400021"},
            },
            settings,
        )
        send_initial_outreach(db, c_boat, settings)
        send_initial_outreach(db, c_bw, settings)
        db.commit()

        # +16m: exactly 1 reminder each, 0 voice calls
        r1 = run_due_reminder_jobs(db, settings, now=c_boat.outreach_sent_at + timedelta(minutes=16), voice_provider=provider)
        assert r1["reminders_sent"] == 2
        assert calls_placed == 0

        # +46m: escalation triggers AUTOMATIC voice call for boAt ONLY (not Bewakoof!)
        r2 = run_due_reminder_jobs(db, settings, now=c_boat.outreach_sent_at + timedelta(minutes=46), voice_provider=provider)
        assert r2["escalations"] == 2
        assert calls_placed == 1
        db.commit()

        vc = db.scalar(select(VoiceCall).where(VoiceCall.awb == "DLV_AUTOV_1"))
        assert vc is not None and vc.status == "INITIATED" and vc.language == "hi"
        assert db.scalar(select(VoiceCall).where(VoiceCall.awb == "DLV_AUTOV_2")) is None

        # Running scheduler again does NOT create duplicate calls
        run_due_reminder_jobs(db, settings, now=c_boat.outreach_sent_at + timedelta(minutes=55), voice_provider=provider)
        assert calls_placed == 1

        # Webhook captures DTMF response (9 = opt-out) & blocks future calls
        record_voice_webhook_outcome(db, call_sid=vc.provider_call_sid, call_status="completed", digits="9")
        assert c_boat.state == "OPTED_OUT"
        blocked = trigger_outbound_voice_call(db, c_boat, to_phone="+919777711111", provider=provider, attempt_no=2)
        assert blocked.status == "BLOCKED_OPT_OUT"
        assert calls_placed == 1

    provider.close()


def test_complete_brand_lifecycle_and_isolation(monkeypatch):
    TS = _static_db()
    secured = Settings(database_url="sqlite:///:memory:", auth_enabled=True, ops_api_key="ops-k", admin_api_key="adm-k")

    def override_db():
        db = TS()
        try: yield db
        finally: db.close()

    main_mod.app.dependency_overrides[get_db] = override_db
    main_mod.app.dependency_overrides[get_settings] = lambda: secured
    monkeypatch.setattr(main_mod, "settings", secured)
    try:
        cl = TestClient(main_mod.app)
        adm = {"X-API-Key": "adm-k"}
        ops = {"X-API-Key": "ops-k"}

        # Read seeded defaults
        brands = cl.get("/api/brands", headers=ops).json()
        assert {b["brand_name"] for b in brands} == {"boAt", "Bewakoof", "Wakefit"}

        # Create a new brand
        created = cl.post("/api/brands", headers=adm, json={
            "brand_name": "Snitch", "display_name": "Snitch Studio", "tone": "casual",
            "allowed_actions": ["reattempt"], "supported_languages": ["en", "hinglish"],
            "voice_enabled": True, "voice_languages": ["en"],
        })
        assert created.status_code == 200 and created.json()["tone"] == "casual"

        # Edit tone, languages, permitted actions, disable voice
        updated = cl.put("/api/brands/Snitch", headers=adm, json={
            "brand_name": "Snitch", "display_name": "Snitch Studio", "tone": "formal",
            "allowed_actions": ["reattempt", "address_update"], "supported_languages": ["en", "hi"],
            "voice_enabled": False, "voice_languages": ["en"],
        })
        assert updated.status_code == 200
        assert updated.json()["tone"] == "formal"
        assert updated.json()["voice_enabled"] is False

        # Deactivate Snitch
        deact = cl.post("/api/brands/Snitch/deactivate", headers=adm)
        assert deact.status_code == 200
        assert deact.json()["restrictions"]["active"] is False
        assert deact.json()["voice_enabled"] is False

        # Verify boAt was NOT affected by any Snitch edit/deactivation
        with TS() as db:
            boat = get_brand_policy(db, "boAt")
            assert boat.tone == "friendly"
            assert boat.voice_enabled is True
            assert "prepaid" in boat.allowed_actions
            assert "rto" in boat.allowed_actions
    finally:
        main_mod.app.dependency_overrides.clear()


def test_all_four_pincode_outcomes_through_conversation_workflow():
    TS = _static_db()
    settings = Settings(database_url="sqlite:///:memory:", tms_api_key="mock-key")

    def tms_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.startswith("/v1/pincodes/"):
            pin = req.url.path.rsplit("/", 1)[-1]
            if pin == "999999":
                return httpx.Response(404, json={"serviceable": False})
            if pin == "500500":
                return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "down"}})
            if pin == "560038":
                return httpx.Response(200, json={"serviceable": True, "city": "Bengaluru"})
        if req.method == "POST":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://mock-tms.local", api_key="mock-key", rate_limit_per_minute=600, max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(tms_handler)), sleep_fn=lambda _: None,
    )

    with TS() as db:
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_PW_1", "awb": "DLV_PW_1", "brand": "boAt",
                "reason_code": "ADDRESS_ISSUE", "attempted_at": datetime.now(timezone.utc).isoformat(),
                "customer": {"name": "Meera", "phone": "9666611111", "preferred_language": "en"},
                "address": {"line1": "10 St", "city": "Bengaluru", "pincode": "560001"},
            },
            settings,
        )
        send_initial_outreach(db, case, settings)

        # 1. Invalid format (5 digits)
        r1 = handle_customer_message(db, case, "The address is wrong. It is Flat 12, Shanti Apt, near SBI ATM, pincode 56003", settings, tms_client=client)
        assert r1["decision"] == "address_pincode_rejected" and case.state == "AWAITING_DETAILS"

        # 2. Valid 6-digit but unserviceable (404)
        r2 = handle_customer_message(db, case, "Sorry, 999999", settings, tms_client=client)
        assert r2["decision"] == "address_pincode_rejected" and case.state == "AWAITING_DETAILS"

        # 3. TMS unavailable (500) -> MUST NOT accept pincode!
        r3 = handle_customer_message(db, case, "Try 500500", settings, tms_client=client)
        assert r3["decision"] == "address_pincode_rejected" and case.state == "AWAITING_DETAILS"

        # 4. Valid & serviceable (200) -> CONFIRM_PENDING -> confirm -> RESOLVED
        r4 = handle_customer_message(db, case, "Okay, 560038", settings, tms_client=client)
        assert r4["decision"] == "address_update" and case.state == "CONFIRM_PENDING"
        r5 = handle_customer_message(db, case, "Yes, correct", settings, tms_client=client)
        assert r5["state"] == "RESOLVED" and r5["tms_status"] == "SUCCEEDED"
        assert case.pincode == "560038"

    client.close()


def test_pincode_cache_expiry_and_offline_never_claims_serviceable():
    from app.models import PincodeCache
    from app.service import check_pincode_serviceability_detailed

    TS = _static_db()
    tms_calls = 0

    def tms_handler(req: httpx.Request) -> httpx.Response:
        nonlocal tms_calls
        tms_calls += 1
        return httpx.Response(200, json={"pincode": "400001", "serviceable": True, "city": "Mumbai"})

    client = TMSClient(
        base_url="https://mock.tms", api_key="k", max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(tms_handler)),
    )
    with TS() as db:
        # Offline TMS never claims serviceable
        o_off, _ = check_pincode_serviceability_detailed(db, "400001", tms_client=None)
        assert o_off == "tms_error"

        # Fresh cache hit avoids TMS call
        db.add(PincodeCache(pincode="400001", serviceable=True, city="Mumbai", raw_response={}, checked_at=datetime.now(timezone.utc)))
        db.commit()
        o_fresh, _ = check_pincode_serviceability_detailed(db, "400001", tms_client=client, ttl_hours=24)
        assert o_fresh == "ok" and tms_calls == 0

        # Expired cache entry (>24h) re-queries TMS
        row = db.get(PincodeCache, "400001")
        row.checked_at = datetime.now(timezone.utc) - timedelta(hours=30)
        db.commit()
        o_exp, _ = check_pincode_serviceability_detailed(db, "400001", tms_client=client, ttl_hours=24)
        assert o_exp == "ok" and tms_calls == 1
    client.close()


def test_voice_max_attempts_and_unknown_brand_fallback_and_cost_statuses():
    from app.cost import compute_cost_summary

    TS = _static_db()
    settings = Settings(database_url="sqlite:///:memory:")
    provider = TwilioVoiceProvider(
        account_sid="AC_M", auth_token="AU_M", from_number="+911100000000",
        webhook_base_url="https://ops.example",
        http_client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(201, json={"sid": "CA_1"}))),
    )
    with TS() as db:
        seed_default_brands(db)
        assert get_brand_policy(db, "UnknownBrandXYZ") is None
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_MAXV", "awb": "DLV_MAXV", "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE", "attempted_at": datetime.now(timezone.utc).isoformat(),
                "customer": {"name": "Raj", "phone": "9888811111", "preferred_language": "en"},
                "address": {"line1": "1 St", "city": "Delhi", "pincode": "110016"},
            },
            settings,
        )
        # boAt has max_voice_attempts=1 -> attempt 2 must be blocked
        c2 = trigger_outbound_voice_call(db, case, to_phone="+919888811111", provider=provider, attempt_no=2)
        assert c2.status == "FAILED" and "Max voice attempts" in (c2.last_error or "")
    provider.close()

    summary = compute_cost_summary(
        actual_ai_inr=0.0, actual_comm_inr=0.0, actual_infra_inr=0.0,
        estimated_ai_inr=0.0, estimated_comm_inr=0.5, estimated_infra_inr=0.0,
        rescued_shipments=1,
    )
    assert summary.ai_cost_status == "UNMEASURED_OR_DISABLED"
    assert summary.communication_cost_status == "ESTIMATED"
    assert summary.infra_cost_status == "UNMEASURED_OR_DISABLED"


def test_hindi_and_tamil_rejection_and_stop_lifecycle():
    TS = _static_db()
    settings = Settings(database_url="sqlite:///:memory:")
    tuesday_utc = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    with TS() as db:
        for awb, phone, lang, slot_txt, rej_txt, stop_txt in [
            ("DLV_HI_LC", "9700000001", "hi", "कल सुबह", "नहीं", "अब मुझे मैसेज मत भेजो।"),
            ("DLV_TA_LC", "9700000002", "ta", "நாளை காலை", "தவறு", "எனக்கு இனி மெசேஜ் அனுப்ப வேண்டாம்."),
        ]:
            c, _ = upsert_ndr_event(
                db,
                {
                    "ndr_id": f"NDR_{awb}", "awb": awb, "brand": "UnknownBrand",
                    "reason_code": "CUSTOMER_NOT_REACHABLE", "attempted_at": tuesday_utc.isoformat(),
                    "customer": {"name": "Test", "phone": phone, "preferred_language": lang},
                    "address": {"line1": "10 St", "city": "Chennai", "pincode": "600001"},
                },
                settings,
            )
            send_initial_outreach(db, c, settings)
            assert c.detected_language == lang
            handle_customer_message(db, c, slot_txt, settings, ref_utc=tuesday_utc)
            assert c.state == "CONFIRM_PENDING"
            r_rej = handle_customer_message(db, c, rej_txt, settings, ref_utc=tuesday_utc)
            assert c.state == "AWAITING_DETAILS" and r_rej["tms_status"] is None
            r_stop = handle_customer_message(db, c, stop_txt, settings, ref_utc=tuesday_utc)
            assert r_stop["decision"] == "opt_out" and c.state == "OPTED_OUT"
