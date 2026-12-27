from __future__ import annotations

from urllib.parse import parse_qs
from typing import Any
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from twilio.request_validator import RequestValidator

from app.auth import Principal, require_admin, require_ops
from app.brands import seed_default_brands
from app.config import Settings, get_settings
from app.db import get_db
from app.models import BrandConfig, NDRCase, VoiceCall
from app.service import record_voice_webhook_outcome, trigger_outbound_voice_call
from app.voice import TwilioVoiceProvider, build_twiml_response

router = APIRouter()


class BrandConfigIn(BaseModel):
    brand_name: str = Field(..., min_length=1, max_length=120)
    display_name: str = Field(..., min_length=1, max_length=120)
    tone: str = "friendly"
    allowed_actions: list[str] = Field(default_factory=lambda: ["reattempt", "address_update", "prepaid", "rto"])
    supported_languages: list[str] = Field(default_factory=lambda: ["en", "hinglish", "hi", "ta"])
    custom_messages: dict[str, str] = Field(default_factory=dict)
    restrictions: dict[str, Any] = Field(default_factory=dict)
    voice_enabled: bool = False
    voice_languages: list[str] = Field(default_factory=lambda: ["en", "hi", "ta"])
    max_voice_attempts: int = 1


class VoiceTriggerIn(BaseModel):
    to_phone: str = Field(..., min_length=10, max_length=20)
    attempt_no: int = 1


def _serialize_brand(b: BrandConfig) -> dict[str, Any]:
    return {
        "id": b.id,
        "brand_name": b.brand_name,
        "display_name": b.display_name,
        "tone": b.tone,
        "allowed_actions": b.allowed_actions_json,
        "supported_languages": b.supported_languages_json,
        "custom_messages": b.custom_messages_json,
        "restrictions": b.restrictions_json,
        "voice_enabled": b.voice_enabled,
        "voice_languages": b.voice_languages_json,
        "max_voice_attempts": b.max_voice_attempts,
    }


@router.get("/api/brands")
def list_brands(
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.scalars(select(BrandConfig).order_by(BrandConfig.brand_name)).all()
    if not rows:
        seed_default_brands(db)
        db.commit()
        rows = db.scalars(select(BrandConfig).order_by(BrandConfig.brand_name)).all()
    return [_serialize_brand(r) for r in rows]


@router.post("/api/brands")
def create_or_update_brand(
    body: BrandConfigIn,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = db.scalar(select(BrandConfig).where(BrandConfig.brand_name == body.brand_name))
    if row is None:
        row = BrandConfig(brand_name=body.brand_name, display_name=body.display_name)
        db.add(row)
    row.display_name = body.display_name
    row.tone = body.tone
    row.allowed_actions_json = body.allowed_actions
    row.supported_languages_json = body.supported_languages
    row.custom_messages_json = body.custom_messages
    row.restrictions_json = body.restrictions
    row.voice_enabled = body.voice_enabled
    row.voice_languages_json = body.voice_languages
    row.max_voice_attempts = body.max_voice_attempts
    db.commit()
    db.refresh(row)
    return _serialize_brand(row)


@router.put("/api/brands/{brand_name}")
def update_brand(
    brand_name: str,
    body: BrandConfigIn,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = db.scalar(select(BrandConfig).where(BrandConfig.brand_name == brand_name))
    if row is None:
        raise HTTPException(status_code=404, detail="Brand not found")
    row.display_name = body.display_name
    row.tone = body.tone
    row.allowed_actions_json = body.allowed_actions
    row.supported_languages_json = body.supported_languages
    row.custom_messages_json = body.custom_messages
    row.restrictions_json = body.restrictions
    row.voice_enabled = body.voice_enabled
    row.voice_languages_json = body.voice_languages
    row.max_voice_attempts = body.max_voice_attempts
    db.commit()
    db.refresh(row)
    return _serialize_brand(row)


@router.post("/api/brands/{brand_name}/deactivate")
def deactivate_brand(
    brand_name: str,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = db.scalar(select(BrandConfig).where(BrandConfig.brand_name == brand_name))
    if row is None:
        raise HTTPException(status_code=404, detail="Brand not found")
    restrictions = dict(row.restrictions_json or {})
    restrictions["active"] = False
    row.restrictions_json = restrictions
    row.voice_enabled = False
    db.commit()
    db.refresh(row)
    return _serialize_brand(row)


@router.get("/api/voice/calls")
def list_voice_calls(
    _principal: Principal = Depends(require_ops),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.scalars(select(VoiceCall).order_by(VoiceCall.id.desc()).limit(100)).all()
    return [
        {
            "id": r.id,
            "awb": r.awb,
            "provider": r.provider,
            "provider_call_sid": r.provider_call_sid,
            "idempotency_key": r.idempotency_key,
            "language": r.language,
            "status": r.status,
            "customer_response": r.customer_response,
            "attempt_count": r.attempt_count,
            "last_error": r.last_error,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.post("/api/cases/{awb}/voice-call")
def place_voice_call(
    awb: str,
    body: VoiceTriggerIn,
    _principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    case = db.scalar(select(NDRCase).where(NDRCase.awb == awb))
    if case is None:
        raise HTTPException(status_code=404, detail="NDR case not found")

    provider = None
    if settings.voice_configured:
        provider = TwilioVoiceProvider(
            account_sid=settings.twilio_account_sid,
            auth_token=settings.twilio_auth_token,
            from_number=settings.twilio_from_number,
            webhook_base_url=settings.voice_webhook_base_url,
        )
    try:
        call = trigger_outbound_voice_call(
            db, case, to_phone=body.to_phone, provider=provider, attempt_no=body.attempt_no
        )
        db.commit()
        return {
            "id": call.id,
            "awb": call.awb,
            "status": call.status,
            "language": call.language,
            "idempotency_key": call.idempotency_key,
            "provider_call_sid": call.provider_call_sid,
            "last_error": call.last_error,
        }
    finally:
        if provider is not None:
            provider.close()


def _external_webhook_url(request: Request, settings: Settings) -> str:
    query = f"?{request.url.query}" if request.url.query else ""
    base = (settings.voice_webhook_base_url or "").strip().rstrip("/")
    if base:
        return f"{base}{request.url.path}{query}"
    proto = request.headers.get("x-forwarded-proto")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if proto and host:
        return f"{proto}://{host}{request.url.path}{query}"
    return str(request.url)


def _parse_and_verify_twilio_request(
    request: Request,
    settings: Settings,
    raw_body: bytes,
) -> dict[str, Any]:
    """
    Validates X-Twilio-Signature using Twilio's official RequestValidator when
    live Twilio is configured (VOICE_PROVIDER=twilio + credentials).
    Preserves mocked/demo operation when Twilio is not configured.
    """
    import json as _json

    content_type = (request.headers.get("content-type") or "").lower()
    raw_str = raw_body.decode("utf-8", errors="ignore")
    if "application/json" in content_type:
        try:
            parsed = _json.loads(raw_str) if raw_str.strip() else {}
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Malformed JSON webhook payload.") from exc
        if not isinstance(parsed, dict):
            raise HTTPException(status_code=400, detail="Webhook JSON payload must be an object.")
        params_for_sig: str | dict[str, str] = raw_str
        data: dict[str, Any] = parsed
    else:
        qs = parse_qs(raw_str, keep_blank_values=True)
        form_params = {k: v[0] for k, v in qs.items()}
        params_for_sig = form_params
        data = form_params

    if settings.voice_configured:
        signature = (request.headers.get("X-Twilio-Signature") or "").strip()
        if not signature:
            raise HTTPException(status_code=403, detail="Missing X-Twilio-Signature header.")
        validator = RequestValidator(settings.twilio_auth_token)
        url = _external_webhook_url(request, settings)
        try:
            valid = bool(validator.validate(url, params_for_sig, signature))
        except Exception as exc:
            raise HTTPException(status_code=403, detail="Malformed Twilio signature.") from exc
        if not valid:
            raise HTTPException(status_code=403, detail="Invalid X-Twilio-Signature.")

    return data


@router.post("/webhooks/voice/twiml/{awb}")
async def voice_twiml(
    awb: str,
    request: Request,
    lang: str = "en",
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> Response:
    clean_awb = awb.strip()
    if not clean_awb or len(clean_awb) > 64:
        raise HTTPException(status_code=400, detail="Invalid shipment AWB.")
    raw_body = await request.body()
    _parse_and_verify_twilio_request(request, settings, raw_body)

    case = db.scalar(select(NDRCase).where(NDRCase.awb == clean_awb))
    if case is None:
        raise HTTPException(status_code=404, detail="Unknown shipment AWB.")
    action_url = f"{settings.voice_webhook_base_url.rstrip('/')}/webhooks/voice/status?awb={clean_awb}"
    xml = build_twiml_response(brand=case.brand, language=lang, action_url=action_url)
    return Response(content=xml, media_type="application/xml")


@router.post("/webhooks/voice/status")
async def voice_status_webhook(
    request: Request,
    awb: str | None = None,
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Validates Twilio signature (when configured) and parses form-encoded or JSON status/DTMF callbacks."""
    raw_body = await request.body()
    data = _parse_and_verify_twilio_request(request, settings, raw_body)
    call_sid = data.get("CallSid")
    call_status = data.get("CallStatus")
    digits = data.get("Digits")

    call = record_voice_webhook_outcome(
        db, call_sid=call_sid, awb=awb, call_status=call_status, digits=digits
    )
    if call is None:
        return {"ok": False, "detail": "Call not found"}
    db.commit()
    return {"ok": True, "awb": call.awb, "status": call.status, "customer_response": call.customer_response}
