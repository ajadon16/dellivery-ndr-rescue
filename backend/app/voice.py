from __future__ import annotations

import hashlib
import logging
import xml.sax.saxutils as saxutils
from dataclasses import dataclass
from typing import Protocol

import httpx

logger = logging.getLogger(__name__)

# Twilio Polly voice mapping for English, Hindi, and Tamil
TWILIO_VOICE_MAP = {
    "en": ("Polly.Aditi", "en-IN"),
    "hinglish": ("Polly.Aditi", "en-IN"),
    "hi": ("Polly.Aditi", "hi-IN"),
    "ta": ("Google.ta-IN-Standard-A", "ta-IN"),
}


def make_voice_idempotency_key(ndr_id: str, attempt_no: int = 1) -> str:
    digest = hashlib.sha256(f"voice:{ndr_id}:{attempt_no}".encode("utf-8")).hexdigest()[:28]
    return f"dlv-voice-{digest}"


def build_voice_script(brand: str, language: str) -> str:
    if language == "hi":
        return (
            f"नमस्ते। यह {brand} के आपके ऑर्डर की डिलीवरी के लिए स्वचालित कॉल है। "
            "कल डिलीवरी के लिए 1 दबाएं। ऑर्डर रद्द करने के लिए 2 दबाएं। "
            "संदेश या कॉल बंद करने के लिए 9 दबाएं।"
        )
    if language == "ta":
        return (
            f"வணக்கம். இது உங்கள் {brand} ஆர்டர் டெலிவரிக்கான தானியங்கி அழைப்பு. "
            "நாளை டெலிவரிக்கு 1 அழுத்தவும். ரத்து செய்ய 2 அழுத்தவும். "
            "அழைப்புகளை நிறுத்த 9 அழுத்தவும்."
        )
    return (
        f"Hello, this is an automated delivery recovery call for your {brand} order. "
        "Press 1 to reschedule delivery for tomorrow. "
        "Press 2 to cancel and return the order. "
        "Press 9 to opt out of further calls and messages."
    )


def build_twiml_response(brand: str, language: str, action_url: str) -> str:
    voice, locale = TWILIO_VOICE_MAP.get(language, TWILIO_VOICE_MAP["en"])
    script = saxutils.escape(build_voice_script(brand, language))
    safe_url = saxutils.escape(action_url)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather numDigits="1" action="{safe_url}" method="POST" timeout="8">'
        f'<Say voice="{voice}" language="{locale}">{script}</Say>'
        "</Gather>"
        f'<Say voice="{voice}" language="{locale}">We did not receive a response. Our team will follow up. Thank you.</Say>'
        "</Response>"
    )


def map_dtmf_to_intent(digits: str | None) -> str | None:
    d = (digits or "").strip()
    if d == "1":
        return "reattempt_requested"
    if d == "2":
        return "rto_requested"
    if d == "9":
        return "opt_out"
    return None


@dataclass
class VoiceCallResult:
    ok: bool
    status: str  # INITIATED | FAILED | UNAVAILABLE | TRANSIENT_ERROR
    call_sid: str | None = None
    error_message: str | None = None
    attempts: int = 1


class VoiceProvider(Protocol):
    def place_call(
        self,
        *,
        to_phone: str,
        awb: str,
        brand: str,
        language: str,
        idempotency_key: str,
    ) -> VoiceCallResult: ...


class TwilioVoiceProvider:
    """
    Real Twilio Programmable Voice adapter.
    - Uses HTTP Basic Auth (Account SID / Auth Token — never logged).
    - Retries transient 429 / 5xx safely (max 2 retries).
    - Distinguishes unavailable/invalid numbers (400/21211/21214) from transient errors.
    """

    def __init__(
        self,
        *,
        account_sid: str,
        auth_token: str,
        from_number: str,
        webhook_base_url: str,
        http_client: httpx.Client | None = None,
        max_retries: int = 2,
    ):
        self.account_sid = account_sid
        self._auth_token = auth_token
        self.from_number = from_number
        self.webhook_base_url = webhook_base_url.rstrip("/")
        self.max_retries = max_retries
        self._client = http_client or httpx.Client(timeout=15.0)
        self._owns_client = http_client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def place_call(
        self,
        *,
        to_phone: str,
        awb: str,
        brand: str,
        language: str,
        idempotency_key: str,
    ) -> VoiceCallResult:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.account_sid}/Calls.json"
        twiml_url = f"{self.webhook_base_url}/webhooks/voice/twiml/{awb}?lang={language}"
        status_url = f"{self.webhook_base_url}/webhooks/voice/status"
        data = {
            "To": to_phone,
            "From": self.from_number,
            "Url": twiml_url,
            "StatusCallback": status_url,
            "StatusCallbackMethod": "POST",
        }
        headers = {"Idempotency-Key": idempotency_key}

        for attempt in range(1, self.max_retries + 2):
            try:
                resp = self._client.post(
                    url,
                    data=data,
                    headers=headers,
                    auth=(self.account_sid, self._auth_token),
                )
            except httpx.RequestError as exc:
                logger.warning("Twilio call network error (attempt %d): %s", attempt, type(exc).__name__)
                if attempt <= self.max_retries:
                    continue
                return VoiceCallResult(
                    ok=False, status="TRANSIENT_ERROR", error_message=type(exc).__name__, attempts=attempt
                )

            if 200 <= resp.status_code < 300:
                body = resp.json() if resp.content else {}
                return VoiceCallResult(
                    ok=True, status="INITIATED", call_sid=body.get("sid"), attempts=attempt
                )

            if resp.status_code in (429, 500, 502, 503, 504) and attempt <= self.max_retries:
                continue

            err_code = None
            err_msg = f"HTTP {resp.status_code}"
            try:
                body = resp.json()
                err_code = body.get("code")
                err_msg = str(body.get("message") or err_msg)
            except Exception:
                pass

            if err_code in (21211, 21214, 21217, 13224) or resp.status_code == 400:
                return VoiceCallResult(ok=False, status="UNAVAILABLE", error_message=err_msg, attempts=attempt)
            return VoiceCallResult(ok=False, status="FAILED", error_message=err_msg, attempts=attempt)

        return VoiceCallResult(ok=False, status="FAILED", error_message="Retries exhausted", attempts=self.max_retries + 1)
