from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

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


def mask_address_display(line1: str | None) -> str:
    """Masks house/flat prefix in API responses to reduce unnecessary PII exposure."""
    if not line1 or not line1.strip():
        return ""
    s = line1.strip()
    parts = [p.strip() for p in s.split(",") if p.strip()]
    if len(parts) >= 2:
        return f"***, {parts[-1]}"
    return f"*** {s[-min(6, len(s)):]}" if len(s) > 6 else "***"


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


_HKDF_SALT_V2 = b"dellivery-ndr-rescue-aead-v2"
_HKDF_INFO_V2 = b"eval-tms-api-key-aes256gcm-v2"


def _derive_aesgcm_key_v2(secret_key: str) -> bytes:
    if not secret_key:
        raise ValueError("SECRET_KEY must be non-empty.")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_HKDF_SALT_V2,
        info=_HKDF_INFO_V2,
    )
    return hkdf.derive(secret_key.encode("utf-8"))


def _derive_legacy_v1_keys(secret_key: str) -> tuple[bytes, bytes]:
    master = secret_key.encode("utf-8")
    enc_key = hmac.new(master, b"dlv-eval-enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"dlv-eval-mac-v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _legacy_v1_keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    while sum(len(b) for b in blocks) < length:
        blocks.append(
            hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        )
        counter += 1
    return b"".join(blocks)[:length]


def _decrypt_legacy_v1(ciphertext: str, secret_key: str, *, aad: str = "") -> str:
    """Controlled backward-compatible decryption for legacy v1: rows prior to v2: upgrade."""
    try:
        raw = base64.urlsafe_b64decode(ciphertext[3:].encode("ascii"))
    except Exception as exc:
        raise ValueError("Invalid ciphertext encoding.") from exc
    if len(raw) < 16 + 32 + 1:
        raise ValueError("Truncated ciphertext.")
    nonce, tag, ct = raw[:16], raw[16:48], raw[48:]
    enc_key, mac_key = _derive_legacy_v1_keys(secret_key)
    expected_tag = hmac.new(
        mac_key, b"v1|" + aad.encode("utf-8") + b"|" + nonce + ct, hashlib.sha256
    ).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Ciphertext authentication failed.")
    ks = _legacy_v1_keystream(enc_key, nonce, len(ct))
    return bytes(a ^ b for a, b in zip(ct, ks)).decode("utf-8")


def encrypt_secret(plaintext: str, secret_key: str, *, aad: str = "") -> str:
    """
    Standard AES-256-GCM authenticated encryption using HKDF-SHA256 key derivation
    and a fresh 12-byte random nonce, bound to AAD (e.g. conversation_id:awb).
    """
    if not plaintext:
        raise ValueError("Cannot encrypt empty secret.")
    key = _derive_aesgcm_key_v2(secret_key)
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    token = base64.urlsafe_b64encode(nonce + ct).decode("ascii")
    return f"v2:{token}"


def decrypt_secret(ciphertext: str, secret_key: str, *, aad: str = "") -> str:
    """
    Decrypts `v2:` (AES-256-GCM) or legacy `v1:` ciphertext.
    Rejects malformed, truncated, tampered, wrong-key, or wrong-AAD inputs safely.
    """
    if not ciphertext:
        raise ValueError("Empty ciphertext.")
    if not secret_key:
        raise ValueError("SECRET_KEY must be non-empty.")
    if ciphertext.startswith("v1:"):
        return _decrypt_legacy_v1(ciphertext, secret_key, aad=aad)
    if not ciphertext.startswith("v2:"):
        raise ValueError("Unsupported ciphertext version.")
    try:
        raw = base64.urlsafe_b64decode(ciphertext[3:].encode("ascii"))
    except Exception as exc:
        raise ValueError("Invalid ciphertext encoding.") from exc
    # 12-byte nonce + 16-byte GCM tag + at least 1 byte plaintext
    if len(raw) < 12 + 16 + 1:
        raise ValueError("Truncated ciphertext.")
    nonce, ct = raw[:12], raw[12:]
    key = _derive_aesgcm_key_v2(secret_key)
    try:
        pt = AESGCM(key).decrypt(nonce, ct, aad.encode("utf-8"))
        return pt.decode("utf-8")
    except InvalidTag as exc:
        raise ValueError("Ciphertext authentication failed.") from exc
    except Exception as exc:
        raise ValueError("Ciphertext decryption failed.") from exc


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
