from __future__ import annotations

import hashlib
import hmac
import threading
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_db
from app.models import EvalConversation, Message, NDRCase
from app.security import decrypt_secret, encrypt_secret
from app.service import handle_customer_message, send_initial_outreach, upsert_ndr_event, utcnow
from app.tms_client import TMSClient

router = APIRouter()

# Optional in-memory fast cache; authoritative restart-safe source is
# EvalConversation.tms_key_ciphertext (authenticated encryption bound to conversation_id:awb).
_EVAL_TMS_KEYS: dict[str, str] = {}
_EVAL_KEYS_LOCK = threading.Lock()


class EvalConversationStartIn(BaseModel):
    awb: str = Field(..., min_length=1, max_length=64)
    tms_api_key: str = Field(..., min_length=1, max_length=512)


class EvalConversationMessageIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class EvalMessageOut(BaseModel):
    text: str


class EvalConversationStartOut(BaseModel):
    conversation_id: str
    messages: list[EvalMessageOut]


class EvalConversationMessagesOut(BaseModel):
    messages: list[EvalMessageOut]


def _hash_tms_key(tms_api_key: str, salt: str) -> str:
    return hashlib.sha256(f"eval-key:{salt}:{tms_api_key}".encode("utf-8")).hexdigest()


def make_eval_conversation_id(awb: str, tms_key_hash: str) -> str:
    digest = hashlib.sha256(f"{awb}:{tms_key_hash}".encode("utf-8")).hexdigest()[:20]
    return f"conv-{digest}"


def build_eval_tms_client(tms_api_key: str, settings: Settings) -> TMSClient:
    return TMSClient(
        base_url=settings.tms_base_url,
        api_key=tms_api_key,
        rate_limit_per_minute=settings.tms_rate_limit_per_minute,
        max_retries=settings.tms_max_retries,
        timeout_seconds=settings.tms_timeout_seconds,
        redis_url=settings.redis_url,
    )


def _extract_ndr_event(data: Any, awb: str) -> dict[str, Any] | None:
    """
    Extracts an NDR event ONLY if its AWB strictly matches the requested `awb`.
    Never falls back to the first item in a list or an unrelated shipment.
    """
    if not isinstance(data, dict):
        return None
    target_awb = awb.strip()
    items = data.get("data") or data.get("items") or data.get("ndrs")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and str(item.get("awb") or "").strip() == target_awb:
                return item
        return None

    if data.get("ndr_id") and data.get("awb") is not None:
        if str(data.get("awb") or "").strip() == target_awb:
            return data
        return None

    if isinstance(data.get("ndr"), dict):
        ndr = dict(data["ndr"])
        ndr_awb = str(ndr.get("awb") or data.get("awb") or "").strip()
        if ndr_awb == target_awb:
            ndr["awb"] = target_awb
            return ndr
        return None

    if str(data.get("awb") or "").strip() == target_awb:
        return {
            "ndr_id": data.get("ndr_id") or f"NDR-{target_awb}",
            "awb": target_awb,
            "brand": data.get("brand") or "Unknown",
            "reason_code": data.get("reason_code") or "CUSTOMER_NOT_REACHABLE",
            "courier_remark": data.get("courier_remark") or "",
            "attempt_no": data.get("attempt_no") or 1,
            "attempted_at": data.get("attempted_at") or utcnow().isoformat(),
            "payment_mode": data.get("payment_mode") or "COD",
            "cod_amount": data.get("cod_amount") or 0.0,
            "customer": data.get("customer") or {},
            "address": data.get("address") or {},
            "items": data.get("items") or [],
        }
    return None


def _fetch_ndr_event_from_tms(tms_client: TMSClient, awb: str) -> dict[str, Any]:
    resp = tms_client.list_ndrs(awb=awb, status="open", page=1, per_page=50)
    if resp.status_code in (401, 403):
        raise HTTPException(status_code=401, detail="Invalid TMS API key.")
    if resp.ok:
        ev = _extract_ndr_event(resp.data, awb)
        if ev is not None:
            return ev

    # Fallback: check shipment endpoint directly
    ship_resp = tms_client.get_shipment(awb)
    if ship_resp.status_code in (401, 403):
        raise HTTPException(status_code=401, detail="Invalid TMS API key.")
    if ship_resp.ok:
        ev = _extract_ndr_event(ship_resp.data, awb)
        if ev is not None:
            return ev
        raise HTTPException(status_code=404, detail=f"Shipment/NDR not found for AWB {awb}.")
    if ship_resp.status_code == 404 or resp.ok:
        raise HTTPException(status_code=404, detail=f"Shipment/NDR not found for AWB {awb}.")

    status = ship_resp.status_code or resp.status_code or 502
    msg = ship_resp.error_message or resp.error_message or "TMS request failed"
    raise HTTPException(status_code=502 if status >= 500 or status == 0 else status, detail=f"TMS error: {msg}")


def _resolve_conversation_tms_key(conv: EvalConversation, settings: Settings) -> str:
    """
    Resolves the TMS API key for `conv`:
    1. Check in-memory cache (if present and hash matches).
    2. Otherwise decrypt `conv.tms_key_ciphertext` (restart-safe & multi-worker safe),
       bound to AAD `conversation_id:awb`, and verify key hash.
    Never falls back to a different tenant's key or global settings.tms_api_key.
    """
    with _EVAL_KEYS_LOCK:
        cached = _EVAL_TMS_KEYS.get(conv.conversation_id)
    if cached and hmac.compare_digest(_hash_tms_key(cached, settings.secret_key), conv.tms_key_hash):
        return cached

    if not conv.tms_key_ciphertext:
        raise HTTPException(status_code=401, detail="Conversation credentials unavailable.")

    try:
        decrypted = decrypt_secret(
            conv.tms_key_ciphertext,
            settings.secret_key,
            aad=f"{conv.conversation_id}:{conv.awb}",
        )
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid conversation credentials.") from exc

    if not hmac.compare_digest(_hash_tms_key(decrypted, settings.secret_key), conv.tms_key_hash):
        raise HTTPException(status_code=401, detail="Conversation credentials mismatch.")

    # Controlled migration: transparently upgrade legacy v1: ciphertext to v2: (AES-256-GCM)
    if conv.tms_key_ciphertext.startswith("v1:"):
        conv.tms_key_ciphertext = encrypt_secret(
            decrypted, settings.secret_key, aad=f"{conv.conversation_id}:{conv.awb}"
        )

    with _EVAL_KEYS_LOCK:
        _EVAL_TMS_KEYS[conv.conversation_id] = decrypted
    return decrypted


@router.post("/api/eval/conversations", response_model=EvalConversationStartOut)
def start_eval_conversation(
    body: EvalConversationStartIn,
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> EvalConversationStartOut:
    if not settings.enable_eval_endpoints:
        raise HTTPException(
            status_code=403,
            detail="Evaluation endpoint disabled. Set ENABLE_EVAL_ENDPOINTS=true to enable.",
        )
    awb = body.awb.strip()
    tms_key = body.tms_api_key.strip()
    if not awb or not tms_key:
        raise HTTPException(status_code=422, detail="awb and tms_api_key must be non-empty.")

    tms_client = build_eval_tms_client(tms_key, settings)
    try:
        event = _fetch_ndr_event_from_tms(tms_client, awb)
    finally:
        tms_client.close()

    case, _ = upsert_ndr_event(db, event, settings, source="eval_api")
    if case.state == "NEW":
        msg = send_initial_outreach(db, case, settings)
    else:
        msg = db.scalar(
            select(Message)
            .where(Message.ndr_case_id == case.id, Message.direction == "OUTBOUND", Message.sender == "BOT")
            .order_by(Message.id.asc())
            .limit(1)
        )

    key_hash = _hash_tms_key(tms_key, settings.secret_key)
    conv_id = make_eval_conversation_id(case.awb, key_hash)
    ciphertext = encrypt_secret(tms_key, settings.secret_key, aad=f"{conv_id}:{case.awb}")

    existing_conv = db.scalar(select(EvalConversation).where(EvalConversation.conversation_id == conv_id))
    if existing_conv is None:
        db.add(
            EvalConversation(
                conversation_id=conv_id,
                ndr_case_id=case.id,
                awb=case.awb,
                tms_key_hash=key_hash,
                tms_key_ciphertext=ciphertext,
            )
        )
    else:
        existing_conv.tms_key_ciphertext = ciphertext
        existing_conv.updated_at = utcnow()

    with _EVAL_KEYS_LOCK:
        _EVAL_TMS_KEYS[conv_id] = tms_key

    db.commit()
    messages = [EvalMessageOut(text=msg.body_redacted)] if msg is not None else []
    return EvalConversationStartOut(conversation_id=conv_id, messages=messages)


@router.post("/api/eval/conversations/{conversation_id}/messages", response_model=EvalConversationMessagesOut)
def send_eval_conversation_message(
    conversation_id: str,
    body: EvalConversationMessageIn,
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> EvalConversationMessagesOut:
    if not settings.enable_eval_endpoints:
        raise HTTPException(
            status_code=403,
            detail="Evaluation endpoint disabled. Set ENABLE_EVAL_ENDPOINTS=true to enable.",
        )
    conv = db.scalar(select(EvalConversation).where(EvalConversation.conversation_id == conversation_id))
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    case_stmt = select(NDRCase).where(NDRCase.id == conv.ndr_case_id, NDRCase.awb == conv.awb)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        case_stmt = case_stmt.with_for_update()
    case = db.scalar(case_stmt)
    if case is None:
        raise HTTPException(status_code=404, detail="NDR case not found.")

    tms_key = _resolve_conversation_tms_key(conv, settings)
    tms_client = build_eval_tms_client(tms_key, settings)
    try:
        handle_customer_message(db, case, body.text, settings, tms_client=tms_client)
        # Extract ONLY outbound messages created inside this request's Session
        request_outbound = [
            obj
            for obj in db.new
            if isinstance(obj, Message) and obj.ndr_case_id == case.id and obj.direction == "OUTBOUND"
        ]
        db.commit()
        return EvalConversationMessagesOut(
            messages=[EvalMessageOut(text=m.body_redacted) for m in request_outbound]
        )
    finally:
        tms_client.close()
