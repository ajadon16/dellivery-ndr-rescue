from __future__ import annotations

import hashlib
import logging
import re

# Matches Indian 10-digit mobile numbers with optional +91 / 0 prefix and separators
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s\-]?|0)?([6-9]\d{4}[\s\-]?\d{5})(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_API_KEY_RE = re.compile(r"(TMS_API_KEY|LLM_API_KEY|api_key|token)\s*[=:]\s*\S+", re.IGNORECASE)


def hash_phone(phone: str, salt: str = "") -> str:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) > 10:
        digits = digits[-10:]
    payload = f"{salt}:{digits}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def mask_phone_display(phone: str | None) -> str:
    if not phone:
        return "****"
    digits = re.sub(r"\D", "", phone)
    if len(digits) >= 4:
        return f"******{digits[-4:]}"
    return "****"


def mask_name_display(name: str | None) -> str:
    if not name or not name.strip():
        return "Customer"
    parts = name.strip().split()
    masked = []
    for p in parts:
        if len(p) <= 1:
            masked.append(p)
        else:
            masked.append(p[0] + "*" * min(len(p) - 1, 3))
    return " ".join(masked)


def redact_pii(text: str, known_address: str | None = None, known_phone: str | None = None) -> str:
    """
    Mandatory PII scrubber applied BEFORE any external LLM call or log emission.
    Strips phone numbers, emails, bearer tokens, and exact known address/phone strings.
    """
    if not text:
        return ""
    out = text
    if known_phone:
        digits = re.sub(r"\D", "", known_phone)
        if len(digits) >= 6:
            out = out.replace(known_phone, "[PHONE]").replace(digits, "[PHONE]")
            if len(digits) > 10:
                out = out.replace(digits[-10:], "[PHONE]")
    if known_address and len(known_address.strip()) >= 6:
        out = re.sub(re.escape(known_address.strip()), "[ADDRESS]", out, flags=re.IGNORECASE)
    out = _PHONE_RE.sub("[PHONE]", out)
    out = _EMAIL_RE.sub("[EMAIL]", out)
    out = _BEARER_RE.sub(r"\1[REDACTED]", out)
    out = _API_KEY_RE.sub(r"\1=[REDACTED]", out)
    return out


class PIIRedactingFilter(logging.Filter):
    """Prevents secrets, Bearer tokens, and customer phones from ever hitting logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            redacted = redact_pii(msg)
            if redacted != msg:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True
