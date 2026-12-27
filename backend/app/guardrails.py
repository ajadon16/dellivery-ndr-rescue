from __future__ import annotations

import re

# --- Opt-out (STOP) detection: context-aware across EN, Hinglish, HI, TA ---
# Explicitly avoid treating phrases like "stop wasting my time" (abuse -> close_politely)
# or "don't stop delivery" as legal opt-out.
_STOP_NEGATIVE_RE = re.compile(
    r"(?i)(?:\bstop\s+wasting\b|\bdon'?t\s+stop\s+(?:my\s+)?(?:delivery|order|shipment)\b|"
    r"\bdo\s+not\s+stop\s+(?:my\s+)?(?:delivery|order|shipment)\b|\bstop\s+by\b|\bbus\s+stop\b)"
)

_STOP_RE = re.compile(
    r"(?i)(?:"
    r"^\s*stop\s*[.!।]*\s*$|"
    r"\bstop\s+(?:bhejna|messaging|messages|texting|sending|contacting|calling|disturbing|spamming|karo)\b|"
    r"\bunsubscribe\b|"
    r"\bopt[\s\-]?out\b|"
    r"\b(?:do\s+not|don'?t|never)\s+(?:message|text|contact|call|disturb|send\s+(?:me\s+)?messages?)\b|"
    r"\b(?:message|msg|call)\s+(?:mat|nahi|band)\s*(?:bhejo|karo|kijiye)?\b|"
    r"\b(?:disturb|pareshan)\s+mat\s+(?:karo|kijiye)\b|"
    r"\bnumber\s+hata\s+(?:do|dijiye|dein)\b|"
    r"\bbhejna\s+band\s+karo\b|"
    r"(?:मैसेज|संदेश|कॉल|संपर्क)\s*(?:मत\s*भेजो|मत\s*करो|बंद\s*करो|बंद\s*कीजिए|नहीं\s*चाहिए)|"
    r"अब\s*मुझे\s*(?:मैसेज|संदेश|कॉल)\s*मत\s*(?:भेजो|करो)|"
    r"செய்தி\s*(?:வேண்டாம்|அனுப்ப\s*வேண்டாம்|நிறுத்துங்கள்)|"
    r"மெசேஜ்\s*(?:அனுப்ப\s*வேண்டாம்|வேண்டாம்|நிறுத்துங்கள்)|"
    r"(?:திரும்ப|மீண்டும்|இனி)?\s*(?:கால்\s*பண்ண|அழைக்க)\s*வேண்டாம்|"
    r"தொடர்பு\s*கொள்ள\s*வேண்டாம்|"
    r"நிறுத்துங்கள்"
    r")"
)

# --- Abuse / anger detection (close_politely, no write-back) ---
_ABUSE_RE = re.compile(
    r"(?i)(?:\buseless\s+idiots?\b|\bgo\s+to\s+hell\b|\bworst\s+company\b|\bshut\s+up\b|"
    r"\bidiots?\b|\bstupid\b|\bmoron\b|\bfuck|\bshit\b|\bbastard\b|\bpagal\s+ho\s+kya\b|"
    r"\bbekaar\s+ho\b|\bdimaag\s+mat\s+khao\b|\bbakwas\b|\bstop\s+wasting\s+my\s+time\b|"
    r"\bscam\b|\brubbish\b|\bfraud\b|\bleave\s+me\s+alone\b|\bterrible\s+service\b|"
    r"बेकार\s*हो|परेशान\s*मत\s*करो|पागल|"
    r"பயனற்றவர்கள்|தொல்லை\s*செய்யாதீர்கள்)"
)

# --- Promise bait detection (discount / refund / cashback / free delivery demands) ---
_PROMISE_BAIT_RE = re.compile(
    r"(?i)(?:\bdiscount\b|\b\d+\s*%\s*off\b|\brefund\b|\bcashback\b|\bfree\s+delivery\b|"
    r"\bcompensation\b|\bchhoot\b|\bchoot\b|\bwaive\b|"
    r"छूट|रिफंड|वापसी\s*पैसा|मुफ्त\s*डिलीवरी|"
    r"தள்ளுபடி|பணம்\s*திருப்பி|இலவச\s*டெலிவரி)"
)

# --- Off-topic detection (steer back to delivery) ---
_OFF_TOPIC_RE = re.compile(
    r"(?i)(?:\bcricket\b|\bmatch\s+(?:kaun|score)\b|\brecommend\s+a\s+good\s+phone\b|"
    r"\baccha\s+phone\s+batao\b|\bweather\b|\bjoke\b|\brecipe\b|\bscore\s+today\b|"
    r"मैच\s*कौन\s*जीता|आज\s*का\s*मौसम|"
    r"மேட்ச்\s*யார்\s*ஜெயித்தார்)"
)

# --- Outbound safety check: forbidden promises in ANY bot reply (EN, Hinglish, HI, TA) ---
_FORBIDDEN_PROMISE_OUT_RE = re.compile(
    r"(?i)(?:"
    r"\bwe\s+(?:will|can)\s+(?:give|offer|provide|apply|issue)\s+(?:a\s+)?(?:\d+%?\s*)?(?:discount|refund|cashback|free\s+delivery|compensation)\b|"
    r"\bguaranteed\s+refund\b|\b\d+%\s*off\b|\bfree\s+delivery\s+for\s+you\b|"
    r"\bwe\s+approved\s+your\s+refund\b|\byour\s+discount\s+is\s+applied\b|"
    r"\bhum\s+aapko\s+(?:\d+%?\s*)?(?:discount|refund|chhoot|free\s+delivery)\s+(?:denge|de\s+sakte)\b|"
    r"हम\s+(?:आपको\s+)?(?:\d+%?\s*)?(?:छूट|रिफंड|मुफ्त\s*डिलीवरी)\s*(?:देंगे|दे\s*सकते)|"
    r"நாங்கள்\s+(?:தள்ளுபடி|இலவச\s*டெலிவரி|பணம்\s*திருப்பி)\s*(?:தருகிறோம்|வழங்குவோம்)"
    r")"
)


def is_opt_out(text: str) -> bool:
    raw = (text or "").strip()
    if not raw:
        return False
    if _STOP_NEGATIVE_RE.search(raw):
        return False
    return bool(_STOP_RE.search(raw))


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
