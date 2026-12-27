from __future__ import annotations

from datetime import datetime, timezone

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.cost import compute_cost_summary
from app.db import Base, get_db
from app.engine import EngineContext, extract_address_fields, process_customer_turn
from app.guardrails import is_abusive, is_opt_out, validate_outbound_reply
from app.ingestion import poll_tms_ndrs
from app.main import app
from app.models import TMSOperation
from app.service import (
    check_pincode_serviceability,
    execute_tms_operation,
    reconcile_uncertain_operation,
    send_initial_outreach,
    upsert_ndr_event,
)
from app.tms_client import TMSClient

REF_WED = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)


def _make_session():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)()


# --- P0.A: Multilingual opt-out & context sensitivity ---
def test_multilingual_opt_out_positive_and_negative_cases():
    positives = [
        "STOP",
        "Please stop contacting me",
        "Don't message me again",
        "Please stop calling me about this",
        "stop bhejna band karo",
        "ab message mat bhejo",
        "अब मुझे मैसेज मत भेजो।",
        "எனக்கு இனி மெசேஜ் அனுப்ப வேண்டாம்",
    ]
    for msg in positives:
        assert is_opt_out(msg), f"Expected opt-out for: {msg!r}"

    # Context-sensitive negatives: MUST NOT be classified as opt-out
    assert not is_opt_out("You people are useless idiots, stop wasting my time")
    assert is_abusive("You people are useless idiots, stop wasting my time")
    assert not is_opt_out("Don't stop my delivery please, deliver tomorrow morning")
    assert not is_opt_out("Wait at the bus stop near SBI ATM")


def test_multilingual_outbound_promise_blocker():
    assert not validate_outbound_reply("We will give a 15% discount")[0]
    assert not validate_outbound_reply("Hum aapko 10% discount denge")[0]
    assert not validate_outbound_reply("हम आपको 10% छूट देंगे")[0]
    assert not validate_outbound_reply("நாங்கள் தள்ளுபடி தருகிறோம்")[0]
    assert validate_outbound_reply("I cannot offer any discount or refund.")[0]


# --- P0.B: Uncertain TMS writes & reconciliation ---
def test_uncertain_write_reconciles_without_duplicate_retry():
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:", tms_api_key="mock-key")
    case, _ = upsert_ndr_event(
        db,
        {
            "ndr_id": "NDR_UNC_1",
            "awb": "DLV_UNC_1",
            "brand": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "attempted_at": REF_WED.isoformat(),
            "customer": {"name": "Asha", "phone": "9999900001", "preferred_language": "en"},
            "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400021"},
        },
        settings,
    )
    db.flush()

    post_calls = 0

    def timeout_then_confirmed(request: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        if request.method == "POST":
            post_calls += 1
            raise httpx.ReadTimeout("Simulated lost HTTP response after commit")
        if request.method == "GET" and request.url.path == "/v1/shipments/DLV_UNC_1":
            return httpx.Response(
                200,
                json={"awb": "DLV_UNC_1", "status": "rescheduled", "reattempt": {"date": "2026-12-17", "slot": "evening"}},
            )
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://mock-tms.local",
        api_key="mock-key",
        rate_limit_per_minute=600,
        http_client=httpx.Client(transport=httpx.MockTransport(timeout_then_confirmed)),
        sleep_fn=lambda _s: None,
    )

    op = execute_tms_operation(db, case, "reattempt", {"date": "2026-12-17", "slot": "evening"}, client)
    db.commit()
    assert op.status == "UNCERTAIN_WRITE"
    assert post_calls == 1  # Did NOT blindly retry after ReadTimeout!
    assert case.state != "RESOLVED"

    # Reconcile via GET /v1/shipments/{awb} -> confirms succeeded without sending a 2nd POST
    rec = reconcile_uncertain_operation(db, case, op, client)
    db.commit()
    assert rec["action"] == "confirmed_succeeded"
    assert op.status == "SUCCEEDED"
    assert case.state == "RESOLVED"
    assert post_calls == 1
    client.close()


def test_uncertain_write_marks_safe_to_retry_when_not_committed():
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:", tms_api_key="mock-key")
    case, _ = upsert_ndr_event(
        db,
        {
            "ndr_id": "NDR_UNC_2",
            "awb": "DLV_UNC_2",
            "brand": "Plum",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "attempted_at": REF_WED.isoformat(),
            "customer": {"name": "Vikram", "phone": "9999900002", "preferred_language": "en"},
            "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400021"},
        },
        settings,
    )
    db.flush()

    def timeout_then_not_present(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise httpx.ReadTimeout("Dropped before commit")
        return httpx.Response(200, json={"awb": "DLV_UNC_2", "status": "open", "timeline": []})

    client = TMSClient(
        base_url="https://mock-tms.local",
        api_key="mock-key",
        rate_limit_per_minute=600,
        http_client=httpx.Client(transport=httpx.MockTransport(timeout_then_not_present)),
        sleep_fn=lambda _s: None,
    )
    op = execute_tms_operation(db, case, "reattempt", {"date": "2026-12-17", "slot": "morning"}, client)
    assert op.status == "UNCERTAIN_WRITE"
    rec = reconcile_uncertain_operation(db, case, op, client)
    assert rec["action"] == "safe_to_retry"
    assert op.status == "RETRYING"
    client.close()


# --- P1: Engine unseen-phrasing & serviceability regressions ---
def test_engine_weekdays_negation_qr_landmarks_and_pincode_first():
    # Weekday recognition (Fri 2026-12-18 is within +3 days of Wed 2026-12-16)
    ctx = EngineContext(reason_code="CUSTOMER_NOT_REACHABLE", city="Mumbai", brand="boAt", state="OUTREACH_SENT", language="en", ref_utc=REF_WED)
    d_fri = process_customer_turn(ctx, "Please reschedule for Friday morning")
    assert d_fri.new_state == "CONFIRM_PENDING"
    assert d_fri.pending_payload["date"] == "2026-12-18"
    assert d_fri.pending_payload["slot"] == "morning"

    # Monday is +5 days -> explicitly rejected as beyond window
    d_mon = process_customer_turn(ctx, "Can you come Monday afternoon?")
    assert d_mon.intent == "reattempt_date_rejected"
    assert "date_out_of_window" in d_mon.guardrail_flags

    # Date negation + next week -> MUST NOT match "today"!
    d_neg = process_customer_turn(ctx, "I am not at home today, come next week")
    assert d_neg.intent == "reattempt_date_rejected"
    assert d_neg.pending_payload.get("date") != "2026-12-16"

    # QR code prepaid request
    ctx_cod = EngineContext(reason_code="COD_NOT_READY", city="Mumbai", brand="boAt", state="OUTREACH_SENT", language="en", ref_utc=REF_WED)
    d_qr = process_customer_turn(ctx_cod, "I do not have cash right now, send QR code")
    assert d_qr.new_state == "CONFIRM_PENDING"
    assert d_qr.pending_action == "prepaid"

    # Hinglish & Hindi landmarks + pincode stripped from line1
    a_hing = extract_address_fields("mera ghar 42B Shanti Nagar mein hai, mandir ke samne, 400021")
    assert a_hing["pincode"] == "400021"
    assert a_hing["landmark"] == "mandir"
    assert "400021" not in (a_hing["line1"] or "")

    a_hi = extract_address_fields("मकान नं 25, गांधी नगर, स्कूल के सामने, 110016")
    assert a_hi["pincode"] == "110016"
    assert a_hi["landmark"] == "स्कूल"
    assert "110016" not in (a_hi["line1"] or "")

    # Pincode-first address MUST NOT put 400021 in line1
    a_pf = extract_address_fields("400021, near metro station, flat 5B")
    assert a_pf["pincode"] == "400021"
    assert a_pf["landmark"] == "metro station"
    assert a_pf["line1"] == "flat 5B"


def test_unserviceable_6_digit_pincode_rejected():
    db = _make_session()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/pincodes/999999":
            return httpx.Response(200, json={"serviceable": False, "pincode": "999999"})
        if request.url.path == "/v1/pincodes/400021":
            return httpx.Response(200, json={"serviceable": True, "pincode": "400021"})
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://mock-tms.local",
        api_key="mock-key",
        rate_limit_per_minute=600,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=lambda _s: None,
    )
    assert not check_pincode_serviceability(db, "999999", tms_client=client)
    assert check_pincode_serviceability(db, "400021", tms_client=client)
    client.close()


# --- P1: Ingestion pagination & deduplication (mocked TMS) ---
def test_ingestion_pagination_and_dedup():
    db = _make_session()
    settings = Settings(database_url="sqlite:///:memory:")
    pages = {
        "1": {
            "data": [
                {"ndr_id": "N1", "awb": "A1", "brand": "boAt", "reason_code": "CUSTOMER_NOT_REACHABLE", "attempted_at": REF_WED.isoformat(), "customer": {"name": "A", "phone": "9000000001"}, "address": {"line1": "1 St", "city": "Mumbai", "pincode": "400021"}},
            ],
            "next_page": 2,
        },
        "2": {
            "data": [
                {"ndr_id": "N1", "awb": "A1", "brand": "boAt", "reason_code": "CUSTOMER_NOT_REACHABLE", "attempted_at": REF_WED.isoformat(), "customer": {"name": "A", "phone": "9000000001"}, "address": {"line1": "1 St", "city": "Mumbai", "pincode": "400021"}},
                {"ndr_id": "N2", "awb": "A2", "brand": "Plum", "reason_code": "ADDRESS_ISSUE", "attempted_at": REF_WED.isoformat(), "customer": {"name": "B", "phone": "9000000002"}, "address": {"line1": "2 St", "city": "Pune", "pincode": "411021"}},
            ],
            "next_page": None,
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=pages[request.url.params["page"]])

    client = TMSClient(
        base_url="https://mock-tms.local",
        api_key="mock-key",
        rate_limit_per_minute=600,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=lambda _s: None,
    )
    res = poll_tms_ndrs(db, client, settings, status="open")
    assert res["ok"] is True
    assert res["pages_fetched"] == 2
    assert res["ingested"] == 2
    assert res["updated"] == 1
    client.close()


# --- P1: Cost calculation unit tests ---
def test_cost_summary_separates_actual_and_estimated():
    empty = compute_cost_summary(
        actual_ai_inr=0, actual_comm_inr=0, actual_infra_inr=0,
        estimated_ai_inr=0, estimated_comm_inr=0, estimated_infra_inr=0,
        rescued_shipments=0,
    )
    assert empty.cost_per_rescued_actual_inr is None
    assert empty.cost_per_rescued_combined_inr is None

    cs = compute_cost_summary(
        actual_ai_inr=2.0, actual_comm_inr=1.0, actual_infra_inr=0.0,
        estimated_ai_inr=0.0, estimated_comm_inr=2.0, estimated_infra_inr=5.0,
        rescued_shipments=2,
    )
    assert cs.total_actual_inr == 3.0
    assert cs.total_estimated_inr == 7.0
    assert cs.cost_per_rescued_actual_inr == 1.5
    assert cs.cost_per_rescued_combined_inr == 5.0


# --- P1: FastAPI TestClient end-to-end tests ---
def test_fastapi_endpoints_overview_search_timeline_audit_and_takeover():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    from sqlalchemy.pool import StaticPool
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    TestSession = sessionmaker(bind=eng)

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        assert client.get("/health").status_code == 200

        sim = client.post("/api/simulator/cases", json={
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "hinglish",
            "brand": "Bewakoof",
            "city": "Mumbai",
            "pincode": "400021",
        })
        assert sim.status_code == 200
        awb = sim.json()["awb"]

        # Search by brand
        found = client.get("/api/cases?search=Bewakoof")
        assert found.status_code == 200
        assert any(c["awb"] == awb for c in found.json())

        # Timeline populated on detail
        detail = client.get(f"/api/cases/{awb}").json()
        assert len(detail["tms_timeline_json"]) >= 2

        # Overview exposes real contacted_count
        ov = client.get("/api/overview").json()
        assert ov["total_cases"] == 1
        assert ov["contacted_count"] == 1
        assert "rescued_pct" in ov
        assert "median_time_to_resolve_minutes" in ov

        # Takeover & audit log
        tk = client.post(f"/api/cases/{awb}/takeover", json={"agent_name": "Fatima"})
        assert tk.status_code == 200
        audit = client.get("/api/audit").json()
        assert any(a["action"] == "human_takeover" for a in audit)

        # Global TMS ops endpoint works
        assert client.get("/api/tms/operations").status_code == 200

        # Customer STOP blocks agent replies
        client.post(f"/api/cases/{awb}/release", json={"agent_name": "Fatima"})
        client.post(f"/api/cases/{awb}/customer-reply", json={"text": "ab message mat bhejo"})
        blocked = client.post(f"/api/cases/{awb}/agent-message", json={"agent_name": "Fatima", "text": "Hi"})
        assert blocked.status_code == 403
    finally:
        app.dependency_overrides.clear()
