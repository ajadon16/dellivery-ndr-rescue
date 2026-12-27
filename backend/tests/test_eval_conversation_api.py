from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as main_mod
import app.routes_eval_api as eval_api_mod
from app.config import Settings, get_settings
from app.db import Base, get_db
from app.models import EvalConversation, NDRCase, TMSOperation
from app.scheduling import eligible_reattempt_dates
from app.tms_client import TMSClient


def _static_db():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)


def _mock_tms_factory(posted_writes: list[dict], *, valid_key: str = "valid-tms-key-123"):
    ndr_catalog = {
        "DLV_EVAL_EN": {
            "ndr_id": "NDR_EVAL_EN",
            "awb": "DLV_EVAL_EN",
            "brand": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Phone switched off",
            "attempt_no": 1,
            "attempted_at": datetime.now(timezone.utc).isoformat(),
            "payment_mode": "COD",
            "cod_amount": 699,
            "customer": {"name": "Kavya Sharma", "phone": "9876543210", "preferred_language": "en"},
            "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400021"},
            "items": [{"sku": "SKU1", "name": "Earbuds", "qty": 1}],
        },
        "DLV_EVAL_HI": {
            "ndr_id": "NDR_EVAL_HI",
            "awb": "DLV_EVAL_HI",
            "brand": "Plum",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "courier_remark": "Phone switched off",
            "attempt_no": 1,
            "attempted_at": datetime.now(timezone.utc).isoformat(),
            "payment_mode": "COD",
            "cod_amount": 549,
            "customer": {"name": "Amit Verma", "phone": "9876500001", "preferred_language": "hi"},
            "address": {"line1": "45 Civil Lines", "city": "Lucknow", "pincode": "226010"},
            "items": [{"sku": "SKU2", "name": "Face wash", "qty": 1}],
        },
        "DLV_EVAL_HG": {
            "ndr_id": "NDR_EVAL_HG",
            "awb": "DLV_EVAL_HG",
            "brand": "Bewakoof",
            "reason_code": "FUTURE_DELIVERY_REQUESTED",
            "courier_remark": "Customer asked to come later",
            "attempt_no": 1,
            "attempted_at": datetime.now(timezone.utc).isoformat(),
            "payment_mode": "COD",
            "cod_amount": 799,
            "customer": {"name": "Rohan Das", "phone": "9876500002", "preferred_language": None},
            "address": {"line1": "22 Sector 12", "city": "Delhi", "pincode": "110016"},
            "items": [{"sku": "SKU3", "name": "Kurta", "qty": 1}],
        },
    }

    def factory(api_key: str, _settings: Settings) -> TMSClient:
        def handler(req: httpx.Request) -> httpx.Response:
            auth = req.headers.get("Authorization", "")
            if auth != f"Bearer {valid_key}":
                return httpx.Response(401, json={"error": {"code": "UNAUTHORIZED", "message": "Invalid key"}})

            if req.method == "GET" and req.url.path == "/v1/ndr":
                awb = req.url.params.get("awb", "")
                if awb in ndr_catalog:
                    return httpx.Response(200, json={"data": [ndr_catalog[awb]], "next_page": None})
                return httpx.Response(200, json={"data": [], "next_page": None})

            if req.method == "GET" and req.url.path.startswith("/v1/shipments/"):
                awb = req.url.path.rsplit("/", 1)[-1]
                if awb in ndr_catalog:
                    return httpx.Response(200, json=ndr_catalog[awb])
                return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "Unknown AWB"}})

            if req.method == "POST":
                body = json.loads(req.content.decode("utf-8")) if req.content else {}
                posted_writes.append(
                    {
                        "path": req.url.path,
                        "body": body,
                        "idempotency_key": req.headers.get("Idempotency-Key"),
                    }
                )
                return httpx.Response(200, json={"ok": True, "path": req.url.path})

            return httpx.Response(404)

        return TMSClient(
            base_url="https://mock-tms.local",
            api_key=api_key,
            rate_limit_per_minute=600,
            max_retries=1,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep_fn=lambda _s: None,
        )

    return factory


def test_eval_conversations_full_contract_and_safety(monkeypatch):
    TestSession = _static_db()
    test_settings = Settings(database_url="sqlite:///:memory:", auth_enabled=False, enable_eval_endpoints=True)
    posted_writes: list[dict] = []

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = override_get_db
    main_mod.app.dependency_overrides[get_settings] = lambda: test_settings
    monkeypatch.setattr(main_mod, "settings", test_settings)
    monkeypatch.setattr(eval_api_mod, "build_eval_tms_client", _mock_tms_factory(posted_writes))
    eval_api_mod._EVAL_TMS_KEYS.clear()

    try:
        client = TestClient(main_mod.app)

        # 1. Invalid TMS API key -> 401
        bad_key = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_EVAL_EN", "tms_api_key": "wrong-key"},
        )
        assert bad_key.status_code == 401

        # 2. Unknown AWB -> 404
        bad_awb = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_UNKNOWN_999", "tms_api_key": "valid-tms-key-123"},
        )
        assert bad_awb.status_code == 404

        # 3. Unknown conversation ID -> 404
        bad_conv = client.post(
            "/api/eval/conversations/conv-doesnotexist/messages",
            json={"text": "Hello"},
        )
        assert bad_conv.status_code == 404

        # 4. Valid shipment start -> exact response structure & no plaintext key in DB
        start_res = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_EVAL_EN", "tms_api_key": "valid-tms-key-123"},
        )
        assert start_res.status_code == 200
        start_data = start_res.json()
        assert set(start_data.keys()) == {"conversation_id", "messages"}
        assert isinstance(start_data["conversation_id"], str) and start_data["conversation_id"].startswith("conv-")
        assert isinstance(start_data["messages"], list) and len(start_data["messages"]) == 1
        assert set(start_data["messages"][0].keys()) == {"text"}
        assert "valid-tms-key-123" not in json.dumps(start_data)
        conv_id = start_data["conversation_id"]

        # Verify persistence & reuse on repeat call
        start_reuse = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_EVAL_EN", "tms_api_key": "valid-tms-key-123"},
        )
        assert start_reuse.status_code == 200
        assert start_reuse.json()["conversation_id"] == conv_id

        with TestSession() as db:
            conv_row = db.scalar(select(EvalConversation).where(EvalConversation.conversation_id == conv_id))
            assert conv_row is not None
            assert conv_row.tms_key_hash != "valid-tms-key-123"
            assert "valid-tms-key-123" not in conv_row.tms_key_hash
            assert db.scalar(select(NDRCase).where(NDRCase.awb == "DLV_EVAL_EN")) is not None

        valid_dates = eligible_reattempt_dates()
        d1 = valid_dates[1].isoformat()
        d2 = valid_dates[-1].isoformat()

        # 5. Customer proposes delivery -> NO TMS write before confirmation!
        turn1 = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": f"Please deliver on {d1} afternoon"},
        )
        assert turn1.status_code == 200
        t1_data = turn1.json()
        assert set(t1_data.keys()) == {"messages"}
        assert len(t1_data["messages"]) == 1
        assert "confirm" in t1_data["messages"][0]["text"].lower()
        assert len(posted_writes) == 0

        # 6. Customer rejects first -> stays unconfirmed, no TMS write
        turn_rej = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "No"},
        )
        assert turn_rej.status_code == 200
        assert len(posted_writes) == 0

        # 7. Customer proposes again and confirms -> executes mocked TMS write!
        client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": f"Deliver on {d2} evening"},
        )
        assert len(posted_writes) == 0
        turn_confirm = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "Yes, correct"},
        )
        assert turn_confirm.status_code == 200
        assert len(posted_writes) == 1
        assert posted_writes[0]["path"] == "/v1/shipments/DLV_EVAL_EN/reattempt"
        assert posted_writes[0]["body"]["slot"] == "evening"
        assert posted_writes[0]["idempotency_key"]

        # 8. Hindi conversation flow (हाँ confirms)
        hi_start = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_EVAL_HI", "tms_api_key": "valid-tms-key-123"},
        )
        assert hi_start.status_code == 200
        hi_conv = hi_start.json()["conversation_id"]
        hi_t1 = client.post(f"/api/eval/conversations/{hi_conv}/messages", json={"text": f"{d1} शाम को भेज दीजिए"})
        assert hi_t1.status_code == 200
        assert len(posted_writes) == 1
        hi_t2 = client.post(f"/api/eval/conversations/{hi_conv}/messages", json={"text": "हाँ"})
        assert hi_t2.status_code == 200
        assert len(posted_writes) == 2
        assert posted_writes[1]["path"] == "/v1/shipments/DLV_EVAL_HI/reattempt"

        # 9. Hinglish conversation + rejection cancelling an unexecuted op
        hg_start = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_EVAL_HG", "tms_api_key": "valid-tms-key-123"},
        )
        assert hg_start.status_code == 200
        hg_conv = hg_start.json()["conversation_id"]
        client.post(f"/api/eval/conversations/{hg_conv}/messages", json={"text": f"{d2} subah bhej do"})
        # Simulate an unexecuted queued operation before a subsequent rejection
        with TestSession() as db:
            hg_case = db.scalar(select(NDRCase).where(NDRCase.awb == "DLV_EVAL_HG"))
            db.add(
                TMSOperation(
                    ndr_case_id=hg_case.id,
                    awb="DLV_EVAL_HG",
                    operation_type="REATTEMPT",
                    idempotency_key="dlv-eval-hg-queued",
                    request_payload={"date": "2026-12-27", "slot": "morning"},
                    status="AWAITING_TMS",
                )
            )
            db.commit()

        hg_rej = client.post(f"/api/eval/conversations/{hg_conv}/messages", json={"text": "Nahi"})
        assert hg_rej.status_code == 200
        with TestSession() as db:
            op = db.scalar(select(TMSOperation).where(TMSOperation.idempotency_key == "dlv-eval-hg-queued"))
            assert op is not None and op.status == "CANCELLED"
    finally:
        main_mod.app.dependency_overrides.clear()
        eval_api_mod._EVAL_TMS_KEYS.clear()


def test_extract_ndr_event_never_returns_unrelated_shipment():
    # Multiple NDRs returned by TMS, none matching requested AWB -> must return None
    unrelated_list = {
        "data": [
            {"ndr_id": "NDR_OTHER_1", "awb": "DLV_OTHER_1", "brand": "boAt"},
            {"ndr_id": "NDR_OTHER_2", "awb": "DLV_OTHER_2", "brand": "Plum"},
        ],
        "next_page": None,
    }
    assert eval_api_mod._extract_ndr_event(unrelated_list, "DLV_TARGET_999") is None

    # Exact match in second position -> returns exact item
    matched = eval_api_mod._extract_ndr_event(unrelated_list, "DLV_OTHER_2")
    assert matched is not None and matched["awb"] == "DLV_OTHER_2"

    # Single object with wrong AWB -> must return None
    assert eval_api_mod._extract_ndr_event({"ndr_id": "NDR_X", "awb": "DLV_OTHER"}, "DLV_TARGET") is None


def test_multi_ndr_absent_awb_returns_404_and_creates_no_case(monkeypatch):
    TestSession = _static_db()
    test_settings = Settings(database_url="sqlite:///:memory:", auth_enabled=False, enable_eval_endpoints=True)

    def tms_factory(api_key: str, _s: Settings) -> TMSClient:
        def handler(req: httpx.Request) -> httpx.Response:
            if req.method == "GET" and req.url.path == "/v1/ndr":
                # TMS ignores ?awb= filter and returns unrelated NDRs
                return httpx.Response(
                    200,
                    json={"data": [{"ndr_id": "NDR_UNREL", "awb": "DLV_UNREL", "brand": "boAt"}], "next_page": None},
                )
            if req.method == "GET" and req.url.path.startswith("/v1/shipments/"):
                return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "Not found"}})
            return httpx.Response(404)

        return TMSClient(
            base_url="https://mock-tms.local",
            api_key=api_key,
            rate_limit_per_minute=600,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep_fn=lambda _s: None,
        )

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = override_get_db
    main_mod.app.dependency_overrides[get_settings] = lambda: test_settings
    monkeypatch.setattr(main_mod, "settings", test_settings)
    monkeypatch.setattr(eval_api_mod, "build_eval_tms_client", tms_factory)
    try:
        client = TestClient(main_mod.app)
        res = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_MISSING_123", "tms_api_key": "valid-tms-key-123"},
        )
        assert res.status_code == 404
        with TestSession() as db:
            assert db.scalar(select(NDRCase).where(NDRCase.awb == "DLV_UNREL")) is None
            assert db.scalar(select(NDRCase).where(NDRCase.awb == "DLV_MISSING_123")) is None
    finally:
        main_mod.app.dependency_overrides.clear()


def test_key_persists_across_cache_loss_and_rejects_tampered_ciphertext(monkeypatch):
    TestSession = _static_db()
    # Even if global settings.tms_api_key is set to something else, it must NOT be used as fallback
    test_settings = Settings(
        database_url="sqlite:///:memory:",
        auth_enabled=False,
        enable_eval_endpoints=True,
        secret_key="test-master-secret-key-for-aead",
        tms_api_key="other-global-key-never-use",
    )
    posted_writes: list[dict] = []

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = override_get_db
    main_mod.app.dependency_overrides[get_settings] = lambda: test_settings
    monkeypatch.setattr(main_mod, "settings", test_settings)
    monkeypatch.setattr(eval_api_mod, "build_eval_tms_client", _mock_tms_factory(posted_writes))
    eval_api_mod._EVAL_TMS_KEYS.clear()

    try:
        client = TestClient(main_mod.app)
        start = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_EVAL_EN", "tms_api_key": "valid-tms-key-123"},
        )
        assert start.status_code == 200
        conv_id = start.json()["conversation_id"]

        # Verify DB stores v2: AES-256-GCM ciphertext (not raw key)
        with TestSession() as db:
            row = db.scalar(select(EvalConversation).where(EvalConversation.conversation_id == conv_id))
            assert row is not None
            assert row.tms_key_ciphertext and row.tms_key_ciphertext.startswith("v2:")
            assert "valid-tms-key-123" not in row.tms_key_ciphertext

        # Simulate worker/container restart by clearing in-memory cache
        eval_api_mod._EVAL_TMS_KEYS.clear()

        d1 = eligible_reattempt_dates()[1].isoformat()
        t1 = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": f"Deliver {d1} morning"})
        assert t1.status_code == 200

        eval_api_mod._EVAL_TMS_KEYS.clear()
        t2 = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "Yes, correct"})
        assert t2.status_code == 200
        assert len(posted_writes) == 1

        # Tamper with ciphertext + clear cache -> must fail with 401 (never fall back to global key)
        eval_api_mod._EVAL_TMS_KEYS.clear()
        with TestSession() as db:
            row = db.scalar(select(EvalConversation).where(EvalConversation.conversation_id == conv_id))
            row.tms_key_ciphertext = "v2:AAAA" + row.tms_key_ciphertext[7:]
            db.commit()

        tampered = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "Hello"})
        assert tampered.status_code == 401

        # Missing ciphertext + clear cache -> must fail with 401
        eval_api_mod._EVAL_TMS_KEYS.clear()
        with TestSession() as db:
            row = db.scalar(select(EvalConversation).where(EvalConversation.conversation_id == conv_id))
            row.tms_key_ciphertext = None
            db.commit()
        missing = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "Hello"})
        assert missing.status_code == 401
    finally:
        main_mod.app.dependency_overrides.clear()
        eval_api_mod._EVAL_TMS_KEYS.clear()


def test_message_isolation_and_tenant_awb_binding(monkeypatch):
    TestSession = _static_db()
    test_settings = Settings(database_url="sqlite:///:memory:", auth_enabled=False, enable_eval_endpoints=True, secret_key="isolation-secret")
    posted_writes: list[dict] = []

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = override_get_db
    main_mod.app.dependency_overrides[get_settings] = lambda: test_settings
    monkeypatch.setattr(main_mod, "settings", test_settings)
    monkeypatch.setattr(eval_api_mod, "build_eval_tms_client", _mock_tms_factory(posted_writes))
    eval_api_mod._EVAL_TMS_KEYS.clear()

    try:
        client = TestClient(main_mod.app)
        start = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_EVAL_EN", "tms_api_key": "valid-tms-key-123"},
        )
        conv_id = start.json()["conversation_id"]

        # Inject an interleaved outbound message from another session (e.g. worker reminder)
        # during handle_customer_message execution
        from app.models import Message
        orig_handler = eval_api_mod.handle_customer_message

        def interleaved_handler(db, case, text, settings, tms_client=None, ref_utc=None):
            with TestSession() as other_db:
                other_db.add(
                    Message(
                        ndr_case_id=case.id,
                        direction="OUTBOUND",
                        sender="BOT",
                        language="en",
                        body_redacted="INTERLEAVED_OTHER_SESSION_MESSAGE",
                        intent="reminder",
                    )
                )
                other_db.commit()
            return orig_handler(db, case, text, settings, tms_client=tms_client, ref_utc=ref_utc)

        monkeypatch.setattr(eval_api_mod, "handle_customer_message", interleaved_handler)

        res = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "What is the cricket score?"},
        )
        assert res.status_code == 200
        msgs = res.json()["messages"]
        assert len(msgs) == 1
        assert "INTERLEAVED_OTHER_SESSION_MESSAGE" not in msgs[0]["text"]

        # Verify AWB binding: if conv.awb != case.awb, endpoint refuses with 404
        with TestSession() as db:
            row = db.scalar(select(EvalConversation).where(EvalConversation.conversation_id == conv_id))
            row.awb = "DLV_DIFFERENT_AWB"
            db.commit()
        mismatch = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "Hello"})
        assert mismatch.status_code == 404
    finally:
        main_mod.app.dependency_overrides.clear()
        eval_api_mod._EVAL_TMS_KEYS.clear()


def test_aesgcm_v2_encryption_unit_and_security_properties():
    import base64
    import pytest
    from app.security import decrypt_secret, encrypt_secret

    secret = "super-secret-application-key-256"
    aad = "conv-abc:DLV123"
    pt = "tms-live-key-xyz-987"

    # 1. Round-trip encryption produces v2: prefix
    ct1 = encrypt_secret(pt, secret, aad=aad)
    ct2 = encrypt_secret(pt, secret, aad=aad)
    assert ct1.startswith("v2:") and ct2.startswith("v2:")
    # 2. Fresh 12-byte random nonce guarantees unique ciphertexts
    assert ct1 != ct2
    assert decrypt_secret(ct1, secret, aad=aad) == pt
    assert decrypt_secret(ct2, secret, aad=aad) == pt

    # 3. Tampering raises ValueError
    raw = bytearray(base64.urlsafe_b64decode(ct1[3:].encode("ascii")))
    raw[-1] ^= 0x01
    tampered = "v2:" + base64.urlsafe_b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(ValueError):
        decrypt_secret(tampered, secret, aad=aad)

    # 4. Wrong secret key raises ValueError
    with pytest.raises(ValueError):
        decrypt_secret(ct1, "wrong-secret-key", aad=aad)

    # 5. Wrong AAD raises ValueError
    with pytest.raises(ValueError):
        decrypt_secret(ct1, secret, aad="conv-abc:DLV_OTHER")

    # 6. Malformed / truncated / unsupported version / empty values raise ValueError
    for bad in ("", "v2:not-base64!!!", "v2:AAAA", "v99:AAAA"):
        with pytest.raises(ValueError):
            decrypt_secret(bad, secret, aad=aad)

    with pytest.raises(ValueError):
        encrypt_secret("", secret, aad=aad)
    with pytest.raises(ValueError):
        encrypt_secret(pt, "", aad=aad)
    with pytest.raises(ValueError):
        decrypt_secret(ct1, "", aad=aad)


def test_legacy_v1_ciphertext_decrypts_and_upgrades_to_v2(monkeypatch):
    import base64
    import hashlib
    import hmac
    import os
    from app.security import _derive_legacy_v1_keys, _legacy_v1_keystream

    TestSession = _static_db()
    test_settings = Settings(
        database_url="sqlite:///:memory:",
        auth_enabled=False,
        enable_eval_endpoints=True,
        secret_key="legacy-upgrade-secret-key",
    )
    posted_writes: list[dict] = []

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = override_get_db
    main_mod.app.dependency_overrides[get_settings] = lambda: test_settings
    monkeypatch.setattr(main_mod, "settings", test_settings)
    monkeypatch.setattr(eval_api_mod, "build_eval_tms_client", _mock_tms_factory(posted_writes))
    eval_api_mod._EVAL_TMS_KEYS.clear()

    try:
        client = TestClient(main_mod.app)
        start = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_EVAL_EN", "tms_api_key": "valid-tms-key-123"},
        )
        conv_id = start.json()["conversation_id"]

        # Replace stored v2: ciphertext with a legacy v1: ciphertext
        aad = f"{conv_id}:DLV_EVAL_EN".encode("utf-8")
        enc_k, mac_k = _derive_legacy_v1_keys(test_settings.secret_key)
        nonce = os.urandom(16)
        pt = b"valid-tms-key-123"
        ks = _legacy_v1_keystream(enc_k, nonce, len(pt))
        ct = bytes(a ^ b for a, b in zip(pt, ks))
        tag = hmac.new(mac_k, b"v1|" + aad + b"|" + nonce + ct, hashlib.sha256).digest()
        v1_cipher = "v1:" + base64.urlsafe_b64encode(nonce + tag + ct).decode("ascii")

        with TestSession() as db:
            row = db.scalar(select(EvalConversation).where(EvalConversation.conversation_id == conv_id))
            row.tms_key_ciphertext = v1_cipher
            db.commit()

        eval_api_mod._EVAL_TMS_KEYS.clear()
        res = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "What is the cricket score?"})
        assert res.status_code == 200

        # Confirm the legacy v1: row was transparently upgraded to v2: in Postgres/SQLite
        with TestSession() as db:
            row = db.scalar(select(EvalConversation).where(EvalConversation.conversation_id == conv_id))
            assert row.tms_key_ciphertext.startswith("v2:")
    finally:
        main_mod.app.dependency_overrides.clear()
        eval_api_mod._EVAL_TMS_KEYS.clear()


def test_eval_conversation_endpoints_disabled_when_flag_false():
    disabled_settings = Settings(database_url="sqlite:///:memory:", auth_enabled=False, enable_eval_endpoints=False)
    main_mod.app.dependency_overrides[get_settings] = lambda: disabled_settings
    try:
        client = TestClient(main_mod.app)
        r1 = client.post("/api/eval/conversations", json={"awb": "DLV_EVAL_EN", "tms_api_key": "k"})
        assert r1.status_code == 403
        r2 = client.post("/api/eval/conversations/conv-123/messages", json={"text": "hello"})
        assert r2.status_code == 403
    finally:
        main_mod.app.dependency_overrides.clear()
