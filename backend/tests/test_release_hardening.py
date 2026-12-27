from __future__ import annotations

import base64
import hashlib
import json
import threading
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from twilio.request_validator import RequestValidator

import app.main as main_mod
from app.config import Settings, get_settings
from app.db import Base, get_db
from app.models import VoiceCall
from app.service import upsert_ndr_event
from app.tms_client import RedisRateLimiter, TMSClient


def _static_db():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)


def _live_twilio_settings() -> Settings:
    return Settings(
        database_url="sqlite:///:memory:",
        auth_enabled=False,
        voice_provider="twilio",
        twilio_account_sid="AC_TEST_12345",
        twilio_auth_token="super_secret_twilio_auth_token_123",
        twilio_from_number="+15550001111",
        voice_webhook_base_url="https://ops.dellivery.example",
    )


def test_twilio_webhook_signature_validation_form_json_missing_invalid_and_unknown_awb(monkeypatch):
    TS = _static_db()
    live_settings = _live_twilio_settings()

    def override_db():
        db = TS()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = override_db
    main_mod.app.dependency_overrides[get_settings] = lambda: live_settings
    monkeypatch.setattr(main_mod, "settings", live_settings)

    try:
        with TS() as db:
            case, _ = upsert_ndr_event(
                db,
                {
                    "ndr_id": "NDR_TW_1",
                    "awb": "DLV_TW_1",
                    "brand": "boAt",
                    "reason_code": "CUSTOMER_NOT_REACHABLE",
                    "attempted_at": datetime.now(timezone.utc).isoformat(),
                    "customer": {"name": "Riya", "phone": "9811112222", "preferred_language": "en"},
                    "address": {"line1": "10 Main St", "city": "Delhi", "pincode": "110016"},
                },
                live_settings,
            )
            db.add(
                VoiceCall(
                    ndr_case_id=case.id,
                    awb=case.awb,
                    provider_call_sid="CA_SIG_1",
                    idempotency_key="dlv-voice-sig-1",
                    language="en",
                    status="INITIATED",
                    script_preview="test",
                )
            )
            db.commit()

        client = TestClient(main_mod.app)
        validator = RequestValidator(live_settings.twilio_auth_token)

        # 1. Unknown AWB on TwiML route -> 404 (even with valid signature)
        unknown_url = "https://ops.dellivery.example/webhooks/voice/twiml/UNKNOWN_999?lang=en"
        unknown_sig = validator.compute_signature(unknown_url, {})
        r_unk = client.post(
            "/webhooks/voice/twiml/UNKNOWN_999?lang=en",
            headers={"X-Twilio-Signature": unknown_sig},
        )
        assert r_unk.status_code == 404

        # 2. Valid signature on TwiML route -> 200 XML
        twiml_url = "https://ops.dellivery.example/webhooks/voice/twiml/DLV_TW_1?lang=en"
        twiml_sig = validator.compute_signature(twiml_url, {})
        r_twiml = client.post(
            "/webhooks/voice/twiml/DLV_TW_1?lang=en",
            headers={"X-Twilio-Signature": twiml_sig},
        )
        assert r_twiml.status_code == 200
        assert "<Response>" in r_twiml.text

        # 3. Missing signature -> 403
        r_missing = client.post(
            "/webhooks/voice/status",
            data={"CallSid": "CA_SIG_1", "CallStatus": "completed", "Digits": "1"},
        )
        assert r_missing.status_code == 403

        # 4. Invalid / tampered signature -> 403
        r_bad = client.post(
            "/webhooks/voice/status",
            data={"CallSid": "CA_SIG_1", "CallStatus": "completed", "Digits": "1"},
            headers={"X-Twilio-Signature": "invalid-sig=="},
        )
        assert r_bad.status_code == 403

        # 5. Malformed signature (non-base64 / whitespace) -> 403
        r_malformed = client.post(
            "/webhooks/voice/status",
            data={"CallSid": "CA_SIG_1", "CallStatus": "completed", "Digits": "1"},
            headers={"X-Twilio-Signature": "!!!not_base64!!!"},
        )
        assert r_malformed.status_code == 403

        # 6. Valid form-encoded signature -> 200
        status_url = "https://ops.dellivery.example/webhooks/voice/status"
        form_params = {"CallSid": "CA_SIG_1", "CallStatus": "completed", "Digits": "1"}
        valid_form_sig = validator.compute_signature(status_url, form_params)
        r_ok = client.post(
            "/webhooks/voice/status",
            data=form_params,
            headers={"X-Twilio-Signature": valid_form_sig},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["customer_response"] == "reattempt_requested"

        # 7. Valid JSON signature with bodySHA256 -> 200
        json_payload = json.dumps({"CallSid": "CA_SIG_1", "CallStatus": "completed", "Digits": "2"})
        body_sha = hashlib.sha256(json_payload.encode("utf-8")).hexdigest()
        json_url = f"https://ops.dellivery.example/webhooks/voice/status?bodySHA256={body_sha}"
        valid_json_sig = validator.compute_signature(json_url, {})
        r_json = client.post(
            f"/webhooks/voice/status?bodySHA256={body_sha}",
            content=json_payload,
            headers={"Content-Type": "application/json", "X-Twilio-Signature": valid_json_sig},
        )
        assert r_json.status_code == 200
        assert r_json.json()["customer_response"] == "rto_requested"
    finally:
        main_mod.app.dependency_overrides.clear()


def test_tms_webhook_validation_and_idempotency(monkeypatch):
    TS = _static_db()
    test_settings = Settings(database_url="sqlite:///:memory:", auth_enabled=False)

    def override_db():
        db = TS()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = override_db
    main_mod.app.dependency_overrides[get_settings] = lambda: test_settings
    monkeypatch.setattr(main_mod, "settings", test_settings)

    try:
        client = TestClient(main_mod.app)
        # Missing ndr_id/awb -> 400
        r_bad = client.post("/webhooks/tms", json={"event": "ndr.created", "data": {"awb": "DLV_W1"}})
        assert r_bad.status_code == 400

        # Unsupported reason_code -> 422
        r_unsup = client.post(
            "/webhooks/tms",
            json={"event": "ndr.created", "data": {"ndr_id": "NDR_W1", "awb": "DLV_W1", "reason_code": "BAD_REASON"}},
        )
        assert r_unsup.status_code == 422

        # Valid event -> created=True; duplicate replay -> created=False
        payload = {
            "event": "ndr.created",
            "data": {
                "ndr_id": "NDR_W1",
                "awb": "DLV_W1",
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "customer": {"name": "Amit", "phone": "9822223333", "preferred_language": "en"},
                "address": {"line1": "12 MG Rd", "city": "Mumbai", "pincode": "400021"},
            },
        }
        r1 = client.post("/webhooks/tms", json=payload)
        assert r1.status_code == 200 and r1.json()["created"] is True
        r2 = client.post("/webhooks/tms", json=payload)
        assert r2.status_code == 200 and r2.json()["created"] is False
    finally:
        main_mod.app.dependency_overrides.clear()


def test_redis_rate_limiter_fails_closed_and_shares_quota_across_workers():
    http_calls = 0

    def mock_http(_req: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(200, json={"ok": True})

    # 1. Redis connection failure -> fail closed, 0 HTTP calls
    bad_client = TMSClient(
        base_url="https://mock.tms",
        api_key="key-1",
        redis_url="redis://127.0.0.1:1/0",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(mock_http)),
    )
    bad_client._limiter._redis = None  # Simulate connection failure
    resp_conn = bad_client.get_shipment("DLV_RL_1")
    assert not resp_conn.ok
    assert resp_conn.error_code == "RATE_LIMITER_UNAVAILABLE"
    assert http_calls == 0
    bad_client.close()

    # 2. Redis command failure -> fail closed, 0 HTTP calls
    class BrokenRedis:
        def pipeline(self):
            raise ConnectionError("Redis connection lost")

    cmd_fail_client = TMSClient(
        base_url="https://mock.tms",
        api_key="key-2",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(mock_http)),
    )
    cmd_fail_client._limiter = RedisRateLimiter("redis://localhost:6379/0", "key-2", rate_per_minute=25, redis_client=BrokenRedis())
    resp_cmd = cmd_fail_client.get_shipment("DLV_RL_2")
    assert not resp_cmd.ok
    assert resp_cmd.error_code == "RATE_LIMITER_UNAVAILABLE"
    assert http_calls == 0
    cmd_fail_client.close()

    # 3. Multiple workers sharing one Redis backend never exceed 30 RPM cap
    class SharedFakeRedis:
        def __init__(self):
            self.counts: dict[str, int] = {}
            self.lock = threading.Lock()

        def pipeline(self):
            outer = self

            class Pipe:
                def __init__(self):
                    self.key = ""

                def incr(self, key, amt):
                    self.key = key

                def expire(self, key, ttl):
                    pass

                def execute(self):
                    with outer.lock:
                        outer.counts[self.key] = outer.counts.get(self.key, 0) + 1
                        return outer.counts[self.key], True

            return Pipe()

    shared_redis = SharedFakeRedis()
    lim_w1 = RedisRateLimiter("redis://shared", "tenant-key", rate_per_minute=30, redis_client=shared_redis)
    lim_w2 = RedisRateLimiter("redis://shared", "tenant-key", rate_per_minute=30, redis_client=shared_redis)
    for i in range(15):
        lim_w1.acquire()
        lim_w2.acquire()
    assert sum(shared_redis.counts.values()) == 30
    with pytest.raises(RuntimeError):
        # 31st request in same minute hits cap and sleeps; verify sleep_fn is invoked rather than bypassing
        def abort_sleep(_s):
            raise RuntimeError("rate_limit_enforced")

        lim_w1.acquire(sleep_fn=abort_sleep)


def test_production_config_hardening_rejects_wildcard_cors_duplicate_keys_and_sqlite():
    base = dict(
        app_env="production",
        secret_key="a-very-strong-production-secret-key-24plus",
        auth_enabled=True,
        ops_api_key="ops-strong-key-1234",
        admin_api_key="adm-strong-key-5678",
        cors_origins="https://ops.dellivery.example",
        database_url="postgresql+psycopg://postgres:pass@postgres:5432/dellivery_ndr",
        redis_url="redis://redis:6379/0",
    )
    Settings(**base).validate_production_safety()

    with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
        Settings(**{**base, "cors_origins": "*"}).validate_production_safety()

    with pytest.raises(RuntimeError, match="identical"):
        Settings(**{**base, "admin_api_key": base["ops_api_key"]}).validate_production_safety()

    with pytest.raises(RuntimeError, match="PostgreSQL"):
        Settings(**{**base, "database_url": "sqlite:///./prod.db"}).validate_production_safety()

    with pytest.raises(RuntimeError, match="REDIS_URL"):
        Settings(**{**base, "redis_url": ""}).validate_production_safety()
