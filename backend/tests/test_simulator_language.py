from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as main_mod
from app.config import Settings, get_settings
from app.db import Base, get_db
from app.models import Message, NDRCase


def _static_db():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)


@pytest.mark.parametrize(
    ("lang", "expected_marker"),
    [
        ("en", lambda text: "we missed you" in text.lower() or "could not be completed" in text.lower()),
        ("hinglish", lambda text: "namaste" in text.lower() and "aapka order" in text.lower()),
        ("hi", lambda text: bool(re.search(r"[\u0900-\u097F]", text))),
        ("ta", lambda text: bool(re.search(r"[\u0B80-\u0BFF]", text))),
    ],
)
def test_simulator_initial_outreach_matches_selected_language(lang: str, expected_marker, monkeypatch):
    TestSession = _static_db()
    test_settings = Settings(database_url="sqlite:///:memory:", auth_enabled=False)

    def override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = override_get_db
    main_mod.app.dependency_overrides[get_settings] = lambda: test_settings
    monkeypatch.setattr(main_mod, "settings", test_settings)
    try:
        client = TestClient(main_mod.app)
        resp = client.post(
            "/api/simulator/cases",
            json={
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "language": lang,
                "brand": "boAt",
                "city": "Mumbai",
                "pincode": "400021",
            },
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["language"] == lang
        assert payload["state"] == "OUTREACH_SENT"

        with TestSession() as db:
            case = db.scalar(select(NDRCase).where(NDRCase.awb == payload["awb"]))
            assert case is not None
            assert case.preferred_language == lang
            assert case.detected_language == lang

            msg = db.scalar(
                select(Message).where(
                    Message.ndr_case_id == case.id,
                    Message.direction == "OUTBOUND",
                    Message.intent == "initial_outreach",
                )
            )
            assert msg is not None
            assert msg.language == lang
            assert expected_marker(msg.body_redacted), f"Unexpected outreach for {lang}: {msg.body_redacted!r}"

            outreach_events = [e for e in case.tms_timeline_json if e.get("event_type") == "outreach_sent"]
            assert len(outreach_events) == 1
            assert outreach_events[0]["metadata"]["language"] == lang
    finally:
        main_mod.app.dependency_overrides.clear()
