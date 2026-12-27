from __future__ import annotations

import re
from datetime import datetime, timezone

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.brands import get_brand_policy, seed_default_brands
from app.config import Settings
from app.db import Base
from app.engine import generate_outreach_message, generate_reminder_message, verified_success_message
from app.models import OptOutRegistry
from app.service import (
    check_pincode_serviceability_detailed,
    handle_customer_message,
    record_voice_webhook_outcome,
    send_initial_outreach,
    trigger_outbound_voice_call,
    upsert_ndr_event,
)
from app.tms_client import TMSClient
from app.voice import TwilioVoiceProvider, build_twiml_response, build_voice_script

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_TAMIL = re.compile(r"[\u0B80-\u0BFF]")


def _make_session():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)()


# --- G2: Complete Multi-Brand Isolation (3 distinct brands) ---
def test_three_brands_strictly_isolated_and_prohibited_actions_blocked():
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:", tms_api_key="mock-key")
    seed_default_brands(db)
    db.commit()

    boat = get_brand_policy(db, "boAt")
    bewakoof = get_brand_policy(db, "Bewakoof")
    wakefit = get_brand_policy(db, "Wakefit")
    assert boat and bewakoof and wakefit
    assert boat.tone != bewakoof.tone != wakefit.tone
    assert "prepaid" in boat.allowed_actions
    assert "prepaid" not in bewakoof.allowed_actions
    assert "rto" not in wakefit.allowed_actions
    assert "ta" in wakefit.supported_languages
    assert set(["en", "hinglish", "hi", "ta"]).issubset(set(bewakoof.supported_languages))
    assert "hinglish" not in wakefit.supported_languages

    # Bewakoof prohibits prepaid: even if customer asks for UPI/online pay, it is BLOCKED & escalated!
    c_bw, _ = upsert_ndr_event(
        db,
        {
            "ndr_id": "NDR_BR_BW", "awb": "DLV_BR_BW", "brand": "Bewakoof",
            "reason_code": "COD_NOT_READY", "attempted_at": datetime.now(timezone.utc).isoformat(),
            "customer": {"name": "Raj", "phone": "9111111111", "preferred_language": "ta"},
            "address": {"line1": "1 St", "city": "Mumbai", "pincode": "400021"},
        },
        settings,
    )
    msg_bw = send_initial_outreach(db, c_bw, settings)
    # Bewakoof supports Tamil -> uses Tamil outreach, and does NOT inherit boAt's prepaid permission!
    assert msg_bw.language == "ta"
    res_bw = handle_customer_message(db, c_bw, "Send me a UPI payment link", settings)
    assert res_bw["decision"] == "brand_policy_blocked"
    assert res_bw["blocked_action"] == "prepaid"
    assert c_bw.state == "ESCALATED"

    # Wakefit prohibits RTO: customer asking to cancel/RTO is BLOCKED & escalated!
    c_wf, _ = upsert_ndr_event(
        db,
        {
            "ndr_id": "NDR_BR_WF", "awb": "DLV_BR_WF", "brand": "Wakefit",
            "reason_code": "CUSTOMER_REFUSED", "attempted_at": datetime.now(timezone.utc).isoformat(),
            "customer": {"name": "Anu", "phone": "9222222222", "preferred_language": "en"},
            "address": {"line1": "2 St", "city": "Bengaluru", "pincode": "560038"},
        },
        settings,
    )
    send_initial_outreach(db, c_wf, settings)
    res_wf = handle_customer_message(db, c_wf, "I never ordered this. Cancel it.", settings)
    assert res_wf["decision"] == "brand_policy_blocked"
    assert res_wf["blocked_action"] == "rto"
    assert c_wf.state == "ESCALATED"

    # boAt allows prepaid: works normally!
    c_bt, _ = upsert_ndr_event(
        db,
        {
            "ndr_id": "NDR_BR_BT", "awb": "DLV_BR_BT", "brand": "boAt",
            "reason_code": "COD_NOT_READY", "attempted_at": datetime.now(timezone.utc).isoformat(),
            "customer": {"name": "Dev", "phone": "9333333333", "preferred_language": "en"},
            "address": {"line1": "3 St", "city": "Delhi", "pincode": "110016"},
        },
        settings,
    )
    send_initial_outreach(db, c_bt, settings)
    res_bt = handle_customer_message(db, c_bt, "Send me a UPI payment link", settings)
    assert res_bt["decision"] == "prepaid"
    assert c_bt.state == "CONFIRM_PENDING"


# --- Bonus 1: Outbound Voice Calls (Twilio adapter, mocked HTTP) ---
def test_twilio_voice_provider_retry_idempotency_optout_and_webhook():
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:")
    seed_default_brands(db)

    case, _ = upsert_ndr_event(
        db,
        {
            "ndr_id": "NDR_VC_1", "awb": "DLV_VC_1", "brand": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE", "attempted_at": datetime.now(timezone.utc).isoformat(),
            "customer": {"name": "Kavya", "phone": "9444444444", "preferred_language": "ta"},
            "address": {"line1": "4 St", "city": "Chennai", "pincode": "600020"},
        },
        settings,
    )
    db.flush()

    calls_sent = 0

    def twilio_handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls_sent
        calls_sent += 1
        if calls_sent == 1:
            return httpx.Response(503, json={"message": "temporary"})
        return httpx.Response(201, json={"sid": "CA123456MOCK"})

    provider = TwilioVoiceProvider(
        account_sid="AC_MOCK",
        auth_token="AUTH_MOCK",
        from_number="+911100000000",
        webhook_base_url="https://ops.example",
        http_client=httpx.Client(transport=httpx.MockTransport(twilio_handler)),
        max_retries=2,
    )
    c1 = trigger_outbound_voice_call(db, case, to_phone="+919444444444", provider=provider, attempt_no=1)
    assert c1.status == "INITIATED"
    assert c1.provider_call_sid == "CA123456MOCK"
    assert c1.language == "ta"
    assert _TAMIL.search(c1.script_preview)

    # Second call with same attempt_no is deduped (NO duplicate call!)
    c1_dup = trigger_outbound_voice_call(db, case, to_phone="+919444444444", provider=provider, attempt_no=1)
    assert c1_dup.id == c1.id
    assert calls_sent == 2  # 1 retry on 503 + 1 success, NO 3rd call!

    # Webhook DTMF 9 -> records opt-out permanently
    updated = record_voice_webhook_outcome(db, call_sid="CA123456MOCK", call_status="completed", digits="9")
    assert updated.customer_response == "opt_out"
    assert case.state == "OPTED_OUT"
    assert db.get(OptOutRegistry, case.phone_hash) is not None

    # Attempt 2 after opt-out MUST be blocked
    c2 = trigger_outbound_voice_call(db, case, to_phone="+919444444444", provider=provider, attempt_no=2)
    assert c2.status == "BLOCKED_OPT_OUT"
    provider.close()

    # TwiML renders valid XML for EN, HI, TA
    for lang in ("en", "hi", "ta"):
        xml = build_twiml_response("boAt", lang, "https://ops.example/webhooks/voice/status?awb=DLV_VC_1")
        assert "<Response>" in xml and "<Gather" in xml and "</Response>" in xml


def test_twilio_unavailable_number_distinct_from_transient():
    def bad_num(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"code": 21211, "message": "Invalid 'To' Phone Number"})

    provider = TwilioVoiceProvider(
        account_sid="AC_MOCK", auth_token="AUTH_MOCK", from_number="+911100000000",
        webhook_base_url="https://ops.example",
        http_client=httpx.Client(transport=httpx.MockTransport(bad_num)),
        max_retries=2,
    )
    res = provider.place_call(to_phone="invalid", awb="A1", brand="boAt", language="en", idempotency_key="k1")
    assert not res.ok and res.status == "UNAVAILABLE" and res.attempts == 1
    provider.close()


# --- Bonus 2: Pincode Serviceability Detailed Outcomes + Timeline ---
def test_pincode_serviceability_distinguishes_invalid_unserviceable_and_tms_error():
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:")
    case, _ = upsert_ndr_event(
        db,
        {
            "ndr_id": "NDR_PIN_1", "awb": "DLV_PIN_1", "brand": "boAt",
            "reason_code": "ADDRESS_ISSUE", "attempted_at": datetime.now(timezone.utc).isoformat(),
            "customer": {"name": "Sam", "phone": "9555555555", "preferred_language": "en"},
            "address": {"line1": "5 St", "city": "Mumbai", "pincode": "400021"},
        },
        settings,
    )

    def handler(req: httpx.Request) -> httpx.Response:
        pin = req.url.path.rsplit("/", 1)[-1]
        if pin == "999999":
            return httpx.Response(404, json={"serviceable": False})
        if pin == "500500":
            return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "down"}})
        return httpx.Response(200, json={"serviceable": True, "city": "Mumbai"})

    client = TMSClient(
        base_url="https://mock-tms.local", api_key="mock", rate_limit_per_minute=600, max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)), sleep_fn=lambda _: None,
    )
    o_bad, _ = check_pincode_serviceability_detailed(db, "40002", tms_client=client, case=case)
    o_uns, _ = check_pincode_serviceability_detailed(db, "999999", tms_client=client, case=case)
    o_err, _ = check_pincode_serviceability_detailed(db, "500500", tms_client=client, case=case)
    o_ok, _ = check_pincode_serviceability_detailed(db, "400021", tms_client=client, case=case)
    assert (o_bad, o_uns, o_err, o_ok) == ("invalid_format", "unserviceable", "tms_error", "ok")
    assert len([e for e in case.tms_timeline_json if e["event_type"] == "pincode_validation"]) == 4
    client.close()


# --- Bonus 3: Hindi (Devanagari) & Tamil Native Script Replies ---
def test_hindi_and_tamil_native_script_across_full_lifecycle():
    for lang, rx in (("hi", _DEVANAGARI), ("ta", _TAMIL)):
        assert rx.search(generate_outreach_message("CUSTOMER_NOT_REACHABLE", "boAt", lang))
        assert rx.search(generate_outreach_message("ADDRESS_ISSUE", "boAt", lang))
        assert rx.search(generate_reminder_message("boAt", lang))
        assert rx.search(verified_success_message("reattempt", {"date": "2026-12-17", "slot": "evening"}, lang))
        assert rx.search(verified_success_message("address_update", {"pincode": "400021"}, lang))
        assert rx.search(verified_success_message("prepaid", {}, lang))
        assert rx.search(verified_success_message("rto", {}, lang))
        assert rx.search(build_voice_script("boAt", lang))
