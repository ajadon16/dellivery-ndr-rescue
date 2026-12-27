from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as main_mod
from app.config import Settings, get_settings
from app.db import Base, get_db
from app.models import NDRCase, TMSOperation
from app.security import mask_address_display
from app.service import execute_tms_operation, upsert_ndr_event
from app.tms_client import TMSClient
from app.worker import claim_tms_operations, recover_stale_processing_ops


def _static_db():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)


def test_production_startup_rejects_insecure_config():
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        Settings(app_env="production", secret_key="dev-insecure-change-me", auth_enabled=True, ops_api_key="a", admin_api_key="b").validate_production_safety()

    with pytest.raises(RuntimeError, match="AUTH_ENABLED"):
        Settings(app_env="production", secret_key="x" * 32, auth_enabled=False, ops_api_key="a", admin_api_key="b").validate_production_safety()

    with pytest.raises(RuntimeError, match="OPS_API_KEY"):
        Settings(app_env="production", secret_key="x" * 32, auth_enabled=True, ops_api_key="", admin_api_key="").validate_production_safety()

    # Valid production config passes
    Settings(app_env="production", secret_key="s" * 32, auth_enabled=True, ops_api_key="ops-secret", admin_api_key="adm-secret").validate_production_safety()


def test_cors_never_uses_wildcard():
    s = Settings(cors_origins="*, https://ops.dellivery.example")
    assert "*" not in s.cors_origin_list
    assert "https://ops.dellivery.example" in s.cors_origin_list


def test_rbac_auth_address_masking_and_eval_flag(monkeypatch):
    TestSession = _static_db()
    secured_settings = Settings(
        database_url="sqlite:///:memory:",
        auth_enabled=True,
        ops_api_key="test-ops-key",
        admin_api_key="test-admin-key",
        enable_eval_endpoints=False,
        mask_address_in_api=True,
    )

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = override_get_db
    main_mod.app.dependency_overrides[get_settings] = lambda: secured_settings
    monkeypatch.setattr(main_mod, "settings", secured_settings)
    try:
        client = TestClient(main_mod.app)

        # Public health remains reachable
        assert client.get("/health").status_code == 200

        # Unauthenticated -> 401
        assert client.get("/api/overview").status_code == 401

        # Wrong key -> 403
        assert client.get("/api/overview", headers={"X-API-Key": "wrong"}).status_code == 403

        # Ops can create sim case & view overview/case, with masked address
        ops_hdr = {"X-API-Key": "test-ops-key"}
        admin_hdr = {"X-API-Key": "test-admin-key"}
        sim = client.post(
            "/api/simulator/cases",
            headers=ops_hdr,
            json={"reason_code": "ADDRESS_ISSUE", "language": "en", "brand": "boAt", "city": "Mumbai", "pincode": "400021"},
        )
        assert sim.status_code == 200
        awb = sim.json()["awb"]

        detail_ops = client.get(f"/api/cases/{awb}", headers=ops_hdr).json()
        assert detail_ops["address_line1"].startswith("***")

        detail_admin = client.get(f"/api/cases/{awb}", headers=admin_hdr).json()
        assert detail_admin["address_line1"] == "Flat 101, Demo Residency"

        # Ops CANNOT trigger admin endpoints (poll, eval, retry-tms, reconcile)
        assert client.post("/api/tms/poll", headers=ops_hdr).status_code == 403
        assert client.post("/api/eval/run", headers=ops_hdr).status_code == 403
        assert client.post(f"/api/cases/{awb}/retry-tms", headers=ops_hdr).status_code == 403

        # Even Admin cannot run /api/eval/run when ENABLE_EVAL_ENDPOINTS=false
        assert client.post("/api/eval/run", headers=admin_hdr).status_code == 403
    finally:
        main_mod.app.dependency_overrides.clear()


def test_address_mask_helper():
    assert mask_address_display("Flat 302, Shanti Apartments, Sector 21") == "***, Sector 21"
    assert mask_address_display("") == ""


def test_two_workers_claim_exactly_once_and_send_one_post():
    Session = _static_db()
    settings = Settings(database_url="sqlite:///:memory:", tms_api_key="mock-key")
    with Session() as db:
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_LOCK_1",
                "awb": "DLV_LOCK_1",
                "brand": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempted_at": datetime.now(timezone.utc).isoformat(),
                "customer": {"name": "A", "phone": "9000000011"},
                "address": {"line1": "1 St", "city": "Mumbai", "pincode": "400021"},
            },
            settings,
        )
        db.flush()
        op = TMSOperation(
            ndr_case_id=case.id,
            awb=case.awb,
            operation_type="REATTEMPT",
            idempotency_key="dlv-reattempt-locktest-1",
            request_payload={"date": "2026-12-17", "slot": "evening"},
            status="RETRYING",
            next_retry_at=datetime.now(timezone.utc) - timedelta(seconds=5),
        )
        db.add(op)
        db.commit()

    # Two independent worker sessions race to claim the same RETRYING op
    with Session() as w1_db:
        w1_claims = claim_tms_operations(w1_db, ["RETRYING"])
    with Session() as w2_db:
        w2_claims = claim_tms_operations(w2_db, ["RETRYING"])

    assert len(w1_claims) == 1
    assert len(w2_claims) == 0  # Second worker MUST NOT claim already-PROCESSING op!

    posts = 0

    def ok_handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        posts += 1
        return httpx.Response(200, json={"ok": True})

    client = TMSClient(
        base_url="https://mock-tms.local",
        api_key="mock-key",
        rate_limit_per_minute=600,
        http_client=httpx.Client(transport=httpx.MockTransport(ok_handler)),
        sleep_fn=lambda _s: None,
    )
    with Session() as w1_db:
        for op_id in w1_claims:
            op = w1_db.get(TMSOperation, op_id)
            case = w1_db.get(NDRCase, op.ndr_case_id)
            execute_tms_operation(w1_db, case, op.operation_type.lower(), op.request_payload, client)
        w1_db.commit()
    client.close()

    assert posts == 1  # EXACTLY ONE outgoing POST!


def test_stale_processing_recovers_to_uncertain_write():
    Session = _static_db()
    settings = Settings(database_url="sqlite:///:memory:", tms_api_key="mock-key")
    with Session() as db:
        case, _ = upsert_ndr_event(
            db,
            {
                "ndr_id": "NDR_CRASH_1",
                "awb": "DLV_CRASH_1",
                "brand": "Plum",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "attempted_at": datetime.now(timezone.utc).isoformat(),
                "customer": {"name": "B", "phone": "9000000012"},
                "address": {"line1": "2 St", "city": "Mumbai", "pincode": "400021"},
            },
            settings,
        )
        db.flush()
        op = TMSOperation(
            ndr_case_id=case.id,
            awb=case.awb,
            operation_type="REATTEMPT",
            idempotency_key="dlv-reattempt-crashtest-1",
            request_payload={"date": "2026-12-17", "slot": "morning"},
            status="PROCESSING",
            updated_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        )
        db.add(op)
        db.commit()

        recovered = recover_stale_processing_ops(db)
        db.commit()
        assert recovered == 1
        assert db.get(TMSOperation, op.id).status == "UNCERTAIN_WRITE"
