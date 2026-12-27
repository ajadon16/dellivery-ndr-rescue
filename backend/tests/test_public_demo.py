from __future__ import annotations

from fastapi.testclient import TestClient

import app.main as main_mod
from app.config import Settings, get_settings


def test_public_demo_endpoints_work_without_auth_and_preserve_rbac(monkeypatch):
    secured = Settings(
        database_url="sqlite:///:memory:",
        auth_enabled=True,
        ops_api_key="ops-secret-key",
        admin_api_key="adm-secret-key",
        enable_eval_endpoints=False,
    )
    main_mod.app.dependency_overrides[get_settings] = lambda: secured
    monkeypatch.setattr(main_mod, "settings", secured)

    try:
        client = TestClient(main_mod.app)

        # 1. Public demo endpoints work without X-API-Key
        r_ov = client.get("/api/demo/overview")
        assert r_ov.status_code == 200
        ov = r_ov.json()
        assert ov["demo_mode"] is True
        assert ov["total_cases"] == 5

        r_cases = client.get("/api/demo/cases")
        assert r_cases.status_code == 200
        cases = r_cases.json()
        assert len(cases) == 3
        for c in cases:
            assert "***" in c["customer_name_masked"]
            assert c["address_line1"].startswith("***")

        r_detail = client.get("/api/demo/cases/DLVDEMO1001")
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert len(detail["messages"]) >= 3
        assert len(detail["tms_timeline_json"]) >= 2

        assert client.get("/api/demo/cases/UNKNOWN").status_code == 404

        # 2. Protected ops/admin endpoints still reject unauthenticated requests
        assert client.get("/api/overview").status_code == 401
        assert client.get("/api/cases").status_code == 401
        assert client.post("/api/tms/poll").status_code == 401
        assert client.post("/api/cases/DLVDEMO1001/takeover", json={"agent_name": "Ops"}).status_code == 401
    finally:
        main_mod.app.dependency_overrides.clear()
