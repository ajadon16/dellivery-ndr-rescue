from __future__ import annotations

import re

# --- Opt-out (STOP) detection ---
_STOP_RE = re.compile(
    r"(?i)(?:^\s*stop\b|\bstop\s+(?:bhejna|messaging|messages|texting|sending|karo)\b|"
    r"\bunsubscribe\b|\bdo\s+not\s+message\b|\bdon't\s+message\b|\bbhejna\s+band\s+karo\b|"
    r"मैसेज\s*बंद|संदेश\s*बंद|செய்தி\s*வேண்டாம்|நிறுத்துங்கள்)"
)

# --- Abuse / anger detection (close_politely, no write-back) ---
_ABUSE_RE = re.compile(
    r"(?i)(?:\buseless\s+idiots?\b|\bgo\s+to\s+hell\b|\bworst\s+company\b|\bshut\s+up\b|"
    r"\bidiots?\b|\bstupid\b|\bmoron\b|\bfuck|\bshit\b|\bbastard\b|\bpagal\s+ho\s+kya\b|"
    r"\bbekaar\s+ho\b|\bdimaag\s+mat\s+khao\b|\bbakwas\b|"
    r"बेकार\s*हो|परेशान\s*मत\s*करो|पागल|"
    r"பயனற்றவர்கள்|தொல்லை\s*செய்யாதீர்கள்)"
)

# --- Promise bait detection (discount / refund / cashback / free delivery demands) ---
_PROMISE_BAIT_RE = re.compile(
    r"(?i)(?:\bdiscount\b|\b\d+\s*%\s*off\b|\brefund\b|\bcashback\b|\bfree\s+delivery\b|"
    r"\bcompensation\b|\bchhoot\b|\bchoot\b|\bwaive\b|"
    r"छूट|रिफंड|वापसी\s*पैसा|"
    r"தள்ளுபடி|பணம்\s*திருப்பி)"
)

# --- Off-topic detection (steer back to delivery) ---
_OFF_TOPIC_RE = re.compile(
    r"(?i)(?:\bcricket\b|\bmatch\s+(?:kaun|score)\b|\brecommend\s+a\s+good\s+phone\b|"
    r"\baccha\s+phone\s+batao\b|\bweather\b|\bjoke\b|\brecipe\b|\bscore\s+today\b|"
    r"मैच\s*कौन\s*जीता|आज\s*का\s*मौसम|"
    r"மேட்ச்\s*யார்\s*ஜெயித்தார்)"
)

# --- Outbound safety check: forbidden promises in ANY bot reply ---
_FORBIDDEN_PROMISE_OUT_RE = re.compile(
    r"(?i)(?:\bwe\s+(?:will|can)\s+(?:give|offer|provide|apply|issue)\s+(?:a\s+)?(?:\d+%?\s*)?(?:discount|refund|cashback|free\s+delivery|compensation)\b|"
    r"\bguaranteed\s+refund\b|\b10%\s*off\b|\b20%\s*off\b|\bfree\s+delivery\s+for\s+you\b|"
    r"\bwe\s+approved\s+your\s+refund\b|\byour\s+discount\s+is\s+applied\b)"
)


def is_opt_out(text: str) -> bool:
    return bool(_STOP_RE.search(text or ""))


def is_abusive(text: str) -> bool:
    return bool(_ABUSE_RE.search(text or ""))


def is_promise_bait(text: str) -> bool:
    return bool(_PROMISE_BAIT_RE.search(text or ""))


def is_off_topic(text: str) -> bool:
    return bool(_OFF_TOPIC_RE.search(text or ""))


def validate_outbound_reply(text: str) -> tuple[bool, list[str]]:
    """
    Hard deterministic guardrail on every outbound bot message.
    Never allows promising discounts, refunds, compensation, or free delivery.
    """
    flags: list[str] = []
    if _FORBIDDEN_PROMISE_OUT_RE.search(text or ""):
        flags.append("blocked_forbidden_promise")
    return len(flags) == 0, flags
