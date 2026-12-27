from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as main_mod
from app.brands import get_brand_policy, seed_default_brands
from app.config import Settings, get_settings
from app.db import Base, get_db
from app.models import BrandConfig, Message, NDRCase


def _static_db():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng)
    return sessionmaker(bind=eng)


def test_bewakoof_resolves_all_four_languages_and_upgrades_existing_record():
    Session = _static_db()
    with Session() as db:
        # Simulate an existing DB row with the legacy ["en", "hinglish"] setting
        legacy = BrandConfig(
            brand_name="Bewakoof",
            display_name="Bewakoof",
            tone="concise",
            allowed_actions_json=["reattempt", "address_update", "rto"],
            supported_languages_json=["en", "hinglish"],
            custom_messages_json={"en": "Bewakoof delivery update: action needed on your COD parcel."},
            restrictions_json={"no_discounts": True, "cod_to_prepaid_disabled": True},
            voice_enabled=False,
            voice_languages_json=["en"],
            max_voice_attempts=1,
        )
        db.add(legacy)
        db.commit()

        # Re-seeding safely upgrades existing Bewakoof supported_languages without altering other settings
        seed_default_brands(db)
        db.commit()

        policy = get_brand_policy(db, "Bewakoof")
        assert policy is not None
        assert list(policy.supported_languages) == ["en", "hinglish", "hi", "ta"]
        assert policy.tone == "concise"
        assert list(policy.allowed_actions) == ["reattempt", "address_update", "rto"]
        assert policy.voice_enabled is False

        assert policy.resolve_language("en") == "en"
        assert policy.resolve_language("hinglish") == "hinglish"
        assert policy.resolve_language("hi") == "hi"
        assert policy.resolve_language("ta") == "ta"


@pytest.mark.parametrize(
    ("lang", "expected_marker"),
    [
        ("en", lambda text: "bewakoof" in text.lower() and "could not be completed" in text.lower() or "we missed you" in text.lower()),
        ("hinglish", lambda text: "namaste" in text.lower() and "aapka order" in text.lower()),
        ("hi", lambda text: bool(re.search(r"[\u0900-\u097F]", text))),
        ("ta", lambda text: bool(re.search(r"[\u0B80-\u0BFF]", text))),
    ],
)
def test_bewakoof_simulator_outreach_for_all_four_languages(lang: str, expected_marker, monkeypatch):
    TestSession = _static_db()
    with TestSession() as db:
        seed_default_brands(db)
        db.commit()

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
                "brand": "Bewakoof",
                "city": "Mumbai",
                "pincode": "400021",
            },
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["language"] == lang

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
            assert expected_marker(msg.body_redacted), f"Unexpected Bewakoof outreach for {lang}: {msg.body_redacted!r}"
    finally:
        main_mod.app.dependency_overrides.clear()


def test_restricted_brand_still_falls_back_for_unsupported_language(monkeypatch):
    TestSession = _static_db()
    with TestSession() as db:
        seed_default_brands(db)
        # Wakefit intentionally supports ["en", "hi", "ta"] (not "hinglish")
        wakefit = get_brand_policy(db, "Wakefit")
        assert wakefit is not None
        assert wakefit.resolve_language("hinglish") == "en"
        db.commit()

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
                "language": "hinglish",
                "brand": "Wakefit",
                "city": "Bengaluru",
                "pincode": "560038",
            },
        )
        assert resp.status_code == 200
        # Wakefit does not support hinglish -> falls back to its first supported language ('en')
        assert resp.json()["language"] == "en"
    finally:
        main_mod.app.dependency_overrides.clear()
