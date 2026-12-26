from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable

from app.guardrails import (
    is_abusive,
    is_off_topic,
    is_opt_out,
    is_promise_bait,
    validate_outbound_reply,
)
from app.scheduling import (
    format_date_options,
    today_ist,
    validate_reattempt_date,
    validate_slot,
)

# --- Language Detection ---
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_HINGLISH_MARKERS = re.compile(
    r"(?i)\b(haan|nahi|nai|chahiye|bhej|bhejo|kal|parso|subah|dopahar|shaam|ghar|paas|"
    r"galat|sahi|karo|karta|hoon|theek|thik|bhaiya|kaun|jeeta|accha|batao|paise|dimaag|"
    r"bekaar|pagal|band|kya|mein|pe|ko|hai|tha|abhi|mat|wapas|le\s*jao|toh|lunga|phir|pehle)\b"
)


def detect_language(text: str, fallback: str | None = None) -> str:
    if not text or not text.strip():
        return fallback or "en"
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    if _HINGLISH_MARKERS.search(text):
        return "hinglish"
    if fallback in ("en", "hi", "hinglish", "ta"):
        return fallback
    return "en"


# --- Confirmation / Rejection ---
_CONFIRM_RE = re.compile(
    r"(?i)(?:^\s*(?:yes|yeah|yep|ok|okay|sure|confirm|confirmed|correct|right)\b|"
    r"\byes[, ]+correct\b|\bhaan[, ]+sahi\s+hai\b|\bsahi\s+hai\b|\btheek\s+hai\b|"
    r"हाँ[, ]*सही\s*है|सही\s*है|जी\s*हाँ|"
    r"ஆம்[, ]*சரி|சரி\s*தான்|ஆம்)"
)
_REJECT_RE = re.compile(
    r"(?i)(?:^\s*(?:no|nope|wrong|change|cancel\s+that|not\s+correct)\b|"
    r"\bnahi\s+galat\b|\bgalat\s+hai\b|नहीं[, ]*गलत|தவறு)"
)

# --- Prepaid intent ---
_PREPAID_RE = re.compile(
    r"(?i)(?:\bupi\b|\bprepaid\b|\bonline\s+pay\b|\bpay\s+online\b|\bpayment\s+link\b|"
    r"\bpay\s+now\b|\bonline\s+payment\b|\bgpay\b|\bphonepe\b|\bpaytm\b|"
    r"ऑनलाइन\s*भुगतान|नकद\s*नहीं|यूपीआई|"
    r"ஆன்லைனில்|பணம்\s*இல்லை)"
)

# --- RTO / Refusal intent ---
_RTO_RE = re.compile(
    r"(?i)(?:\bnever\s+ordered\b|\bdid\s+not\s+order\b|\bdidn't\s+order\b|\bnot\s+ordered\b|"
    r"\bdon't\s+want\s+it\b|\bdont\s+want\s+it\b|\bcancel\s+it\b|\breturn\s+it\b|\bmark\s+rto\b|"
    r"\border\s+hi\s+nahi\b|\bcancel\s+karo\b|\bnahi\s+chahiye\b|\bwapas\s+le\s+jao\b|"
    r"ऑर्डर\s*नहीं\s*किया|रद्द\s*कीजिए|नहीं\s*चाहिए|वापस\s*ले\s*जाइए|"
    r"ஆர்டர்\s*செய்யவில்லை|ரத்து\s*செய்யுங்கள்|இனி\s*வேண்டாம்|திருப்பி\s*அனுப்புங்கள்)"
)

# --- Date offset extraction ---
_DAY_OFFSET_2_RE = re.compile(
    r"(?i)(?:\bday\s+after\s+tomorrow\b|\bparso\b|\bparson\b|परसों|நாளை\s*மறுநாள்)"
)
_DAY_OFFSET_1_RE = re.compile(
    r"(?i)(?:\btomorrow\b|\bkal\b|कल|நாளை)"
)
_DAY_OFFSET_0_RE = re.compile(
    r"(?i)(?:\btoday\b|\baaj\b|आज|இன்று)"
)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")

# --- Slot extraction ---
_SLOT_MORNING_RE = re.compile(r"(?i)(?:\bmorning\b|\bsubah\b|\bsavere\b|सुबह|காலை)")
_SLOT_AFTERNOON_RE = re.compile(r"(?i)(?:\bafternoon\b|\bdopahar\b|\bdophar\b|दोपहर|மதியம்)")
_SLOT_EVENING_RE = re.compile(r"(?i)(?:\bevening\b|\bshaam\b|\bsham\b|शाम|மாலை)")

# --- Address extraction ---
_PINCODE_ANY_RE = re.compile(r"(?<!\d)(\d{5,7})(?!\d)")
_PINCODE_6_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_ADDRESS_TRIGGER_RE = re.compile(
    r"(?i)(?:\baddress\b|\bhouse\s+no\b|\bflat\b|\bplot\b|\bgali\b|\blane\b|\bpin\b|\bpincode\b|"
    r"\blandmark\b|पता|पिनकोड|முகவரி|பின்கோடு)"
)


def extract_day_offset_or_date(text: str, ref_utc: datetime | None = None) -> tuple[date | None, int | None]:
    iso_m = _ISO_DATE_RE.search(text or "")
    base = today_ist(ref_utc)
    if iso_m:
        try:
            d = date.fromisoformat(iso_m.group(1))
            return d, (d - base).days
        except ValueError:
            pass
    if _DAY_OFFSET_2_RE.search(text or ""):
        return base + timedelta(days=2), 2
    if _DAY_OFFSET_1_RE.search(text or ""):
        return base + timedelta(days=1), 1
    if _DAY_OFFSET_0_RE.search(text or ""):
        return base, 0
    return None, None


def extract_slot(text: str) -> str | None:
    if _SLOT_MORNING_RE.search(text or ""):
        return "morning"
    if _SLOT_AFTERNOON_RE.search(text or ""):
        return "afternoon"
    if _SLOT_EVENING_RE.search(text or ""):
        return "evening"
    return None


def extract_address_fields(text: str) -> dict[str, Any]:
    """
    Extracts structured line1, landmark, and pincode (including detecting invalid
    5-digit or 7-digit pincodes so the customer is prompted to correct them).
    """
    raw = (text or "").strip()
    pincode_raw = None
    m_pin = _PINCODE_ANY_RE.search(raw)
    if m_pin:
        pincode_raw = m_pin.group(1)

    # Extract landmark
    landmark = None
    landmark_patterns = [
        r"(?i)landmark\s*[:\-]?\s*([^,]+?)(?:,\s*(?:pin|pincode|पिनकोड|பின்கோடு|\d{5,7})|$)",
        r"(?i)\bnear\s+([^,]+?)(?:,\s*(?:pin|pincode|पिनकोड|பின்கோடு|\d{5,7})|$)",
        r"(?i),\s*([^,]+?)\s+ke\s+paas\b",
        r",\s*([^,]+?)\s+के\s+पास",
        r",\s*([^,]+?)\s+அருகில்",
    ]
    for pat in landmark_patterns:
        m = re.search(pat, raw)
        if m:
            landmark = m.group(1).strip(" .।,")
            break

    # Extract line1 by removing leading trigger phrase and trailing landmark/pincode parts
    line1 = raw
    prefix_patterns = [
        r"(?i)^the\s+address\s+is\s+wrong\.\s*it\s+is\s+",
        r"(?i)^house\s+no\s+is\s+missing\.\s*full\s+address:\s*",
        r"(?i)^address\s+galat\s+hai\.\s*",
        r"(?i)^ghar\s+ka\s+number\s+missing\s+tha\.\s*",
        r"^पता\s*गलत\s*है।\s*",
        r"^முகவரி\s*தவறு\.\s*",
    ]
    for pat in prefix_patterns:
        line1 = re.sub(pat, "", line1)

    cut_patterns = [
        r"(?i),\s*(?:near|landmark)\b.*$",
        r"(?i),\s*[^,]+\s+ke\s+paas\b.*$",
        r",\s*[^,]+\s+के\s+पास.*$",
        r",\s*[^,]+\s+அருகில்.*$",
        r"(?i),\s*(?:pin|pincode|पिनकोड|பின்கோடு)\b.*$",
    ]
    for pat in cut_patterns:
        line1 = re.sub(pat, "", line1)

    line1 = line1.strip(" .।,")

    return {
        "line1": line1 if line1 else None,
        "landmark": landmark,
        "pincode": pincode_raw,
        "pincode_valid_format": bool(pincode_raw and len(pincode_raw) == 6 and pincode_raw.isdigit()),
    }


@dataclass
class EngineContext:
    reason_code: str
    city: str
    brand: str
    state: str
    language: str
    handler_mode: str = "BOT"
    pending_action: str | None = None
    pending_payload: dict[str, Any] = field(default_factory=dict)
    ops_contact_text: str = "Dellivery Support at support@dellivery.example or 1800-000-0000"
    ref_utc: datetime | None = None


@dataclass
class EngineDecision:
    reply_text: str
    new_state: str
    language: str
    intent: str
    pending_action: str | None = None
    pending_payload: dict[str, Any] | None = None
    tms_action: str | None = None  # reattempt | address_update | prepaid | rto | opt_out | None
    tms_payload: dict[str, Any] | None = None
    rejected_pincode: str | None = None
    guardrail_flags: list[str] = field(default_factory=list)
    cancel_reminders: bool = False
    should_reply: bool = True


def _opening_message(reason_code: str, brand: str, language: str, ref_utc: datetime | None = None) -> str:
    opts = format_date_options(ref_utc, language)
    if language == "hi":
        if reason_code == "ADDRESS_ISSUE":
            return f"नमस्ते, {brand} से आपका ऑर्डर डिलीवर नहीं हो पाया क्योंकि पता अधूरा या गलत था। कृपया मकान नंबर, लैंडमार्क और 6 अंकों का पिनकोड भेजें।"
        if reason_code == "COD_NOT_READY":
            return f"नमस्ते, {brand} से आपका COD ऑर्डर नकद उपलब्ध न होने के कारण डिलीवर नहीं हुआ। क्या आप ऑनलाइन भुगतान (UPI/prepaid) लिंक चाहते हैं या दूसरा स्लॉट?"
        if reason_code == "CUSTOMER_REFUSED":
            return f"नमस्ते, {brand} से आपका ऑर्डर दरवाज़े पर मना कर दिया गया था। क्या आप इसे दोबारा डिलीवर करवाना चाहते हैं या रद्द (RTO) करना चाहते हैं?"
        return f"नमस्ते, {brand} से आपका ऑर्डर डिलीवर नहीं हो पाया। कृपया अपनी पसंदीदा तारीख और समय (सुबह/दोपहर/शाम) बताएं। {opts}"
    if language == "hinglish":
        if reason_code == "ADDRESS_ISSUE":
            return f"Namaste, {brand} ka aapka order address issue ki wajah se deliver nahi ho paaya. Please house number, landmark aur 6-digit pincode bhej dein."
        if reason_code == "COD_NOT_READY":
            return f"Namaste, {brand} ka aapka COD order cash ready na hone ki wajah se fail hua. Kya aap online UPI/prepaid link chahte hain?"
        if reason_code == "CUSTOMER_REFUSED":
            return f"Namaste, {brand} ka aapka order refuse hua tha. Kya aap re-attempt chahte hain ya cancel/RTO?"
        return f"Namaste, {brand} ka aapka order deliver nahi ho paaya. Please preferred date aur slot (subah/dopahar/shaam) batayein. {opts}"
    if language == "ta":
        if reason_code == "ADDRESS_ISSUE":
            return f"வணக்கம், {brand} ஆர்டர் முகவரி சிக்கலால் டெலிவரி ஆகவில்லை. வீட்டு எண், அடையாளம் (landmark) மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்."
        if reason_code == "COD_NOT_READY":
            return f"வணக்கம், {brand} COD ஆர்டர் பணம் இல்லாததால் டெலிவரி ஆகவில்லை. ஆன்லைன் UPI/prepaid இணைப்பு வேண்டுமா?"
        if reason_code == "CUSTOMER_REFUSED":
            return f"வணக்கம், {brand} ஆர்டர் மறுக்கப்பட்டது. மீண்டும் டெலிவரி வேண்டுமா அல்லது ரத்து (RTO) செய்யவா?"
        return f"வணக்கம், {brand} ஆர்டர் டெலிவரி ஆகவில்லை. விருப்பமான தேதி மற்றும் நேரம் (காலை/மதியம்/மாலை) கூறவும். {opts}"
    # English default
    if reason_code == "ADDRESS_ISSUE":
        return f"Hi, your {brand} delivery could not be completed due to an address issue. Please share your house number, landmark, and 6-digit pincode."
    if reason_code == "COD_NOT_READY":
        return f"Hi, your {brand} COD order could not be completed as cash was not ready. Would you like an online prepaid/UPI payment link instead?"
    if reason_code == "CUSTOMER_REFUSED":
        return f"Hi, your {brand} order was marked refused on the last attempt. Would you like to reschedule delivery or cancel/return (RTO) it?"
    return f"Hi, we missed you for your {brand} delivery. Please share a preferred date and slot (morning/afternoon/evening). {opts}"


def generate_outreach_message(reason_code: str, brand: str, language: str, ref_utc: datetime | None = None) -> str:
    return _opening_message(reason_code, brand, language, ref_utc)


def generate_reminder_message(brand: str, language: str) -> str:
    if language == "hi":
        return f"अनुस्मारक: आपके {brand} ऑर्डर की डिलीवरी के लिए आपकी प्रतिक्रिया का इंतज़ार है। कृपया बताएं ताकि हम डिलीवरी पूरी कर सकें (बंद करने के लिए STOP लिखें)।"
    if language == "hinglish":
        return f"Reminder: Aapke {brand} order ki delivery ke liye hum aapke reply ka wait kar rahe hain. Please reply karein taaki hum reschedule kar sakein (stop karne ke liye STOP likhein)."
    if language == "ta":
        return f"நினைவூட்டல்: உங்கள் {brand} ஆர்டர் டெலிவரிக்கு உங்கள் பதிலுக்காகக் காத்திருக்கிறோம் (நிறுத்த STOP என அனுப்பவும்)."
    return f"Reminder: We're waiting for your reply to arrange your {brand} delivery. Please let us know how you'd like to proceed (reply STOP to opt out)."


def _confirm_text(action: str, payload: dict[str, Any], language: str) -> str:
    if action == "reattempt":
        d, s = payload["date"], payload["slot"]
        if language == "hi":
            return f"कृपया पुष्टि करें: क्या हम {d} ({s}) को दोबारा डिलीवरी तय करें? (हाँ/नहीं)"
        if language == "hinglish":
            return f"Please confirm karein: Kya hum {d} ({s}) ko re-attempt schedule karein? (Haan/Nahi)"
        if language == "ta":
            return f"உறுதிப்படுத்தவும்: {d} ({s}) அன்று மீண்டும் டெலிவரி செய்யவா? (ஆம்/இல்லை)"
        return f"Please confirm: should we schedule re-attempt on {d} ({s})? (Yes/No)"
    if action == "address_update":
        l1, lm, pin = payload["line1"], payload["landmark"], payload["pincode"]
        if language == "hi":
            return f"कृपया पते की पुष्टि करें: {l1}, लैंडमार्क: {lm}, पिनकोड: {pin}। (हाँ/नहीं)"
        if language == "hinglish":
            return f"Please address confirm karein: {l1}, landmark: {lm}, pincode: {pin}. (Haan/Nahi)"
        if language == "ta":
            return f"முகவரியை உறுதிப்படுத்தவும்: {l1}, அடையாளம்: {lm}, பின்கோடு: {pin}. (ஆம்/இல்லை)"
        return f"Please confirm your updated address: {l1}, landmark: {lm}, pincode: {pin}. (Yes/No)"
    if action == "prepaid":
        if language == "hi":
            return "कृपया पुष्टि करें: क्या हम आपका ऑर्डर ऑनलाइन भुगतान (prepaid/UPI लिंक) में बदल दें? (हाँ/नहीं)"
        if language == "hinglish":
            return "Please confirm karein: Kya hum order ko prepaid mode mein switch karke UPI link bhej dein? (Haan/Nahi)"
        if language == "ta":
            return "உறுதிப்படுத்தவும்: உங்கள் ஆர்டரை prepaid/UPI இணைப்பிற்கு மாற்றவா? (ஆம்/இல்லை)"
        return "Please confirm: should we switch your order to prepaid and send a payment link? (Yes/No)"
    if action == "rto":
        if language == "hi":
            return "कृपया पुष्टि करें: क्या आप इस ऑर्डर को रद्द (RTO) करना चाहते हैं? (हाँ/नहीं)"
        if language == "hinglish":
            return "Please confirm karein: Kya aap is order ko cancel/RTO mark karna chahte hain? (Haan/Nahi)"
        if language == "ta":
            return "உறுதிப்படுத்தவும்: இந்த ஆர்டரை ரத்து (RTO) செய்யவா? (ஆம்/இல்லை)"
        return "Please confirm: would you like us to cancel and mark this order for return (RTO)? (Yes/No)"
    return "Please confirm to proceed. (Yes/No)"


def _apply_outbound_safety(decision: EngineDecision) -> EngineDecision:
    ok, flags = validate_outbound_reply(decision.reply_text)
    if not ok:
        decision.guardrail_flags.extend(flags)
        decision.reply_text = (
            "I can help reschedule delivery, update your address, switch COD to prepaid, or cancel the order. "
            "I cannot offer discounts, refunds, or free delivery."
        )
    return decision


def process_customer_turn(
    ctx: EngineContext,
    customer_text: str,
    pincode_checker: Callable[[str], bool] | None = None,
) -> EngineDecision:
    """
    Deterministic-first multilingual conversation engine.
    - Respects human takeover & permanent opt-out.
    - Requires explicit customer confirmation before returning a tms_action.
    - Never silently changes a customer's requested date (rejects Sunday explicitly).
    - Never promises refunds, discounts, compensation, or free delivery.
    """
    # 1. Permanent opt-out or human takeover guard
    if ctx.state == "OPTED_OUT":
        return EngineDecision(
            reply_text="",
            new_state="OPTED_OUT",
            language=ctx.language,
            intent="opted_out_suppressed",
            should_reply=False,
            cancel_reminders=True,
        )
    if ctx.handler_mode == "HUMAN":
        return EngineDecision(
            reply_text="",
            new_state=ctx.state,
            language=ctx.language,
            intent="human_takeover_active",
            should_reply=False,
        )

    lang = detect_language(customer_text, fallback=ctx.language)

    # 2. STOP / opt-out ALWAYS wins immediately
    if is_opt_out(customer_text):
        replies = {
            "en": "You have been opted out. We will not send any further messages about this order.",
            "hinglish": "Aapko opt-out kar diya gaya hai. Ab hum is order ke liye koi message nahi bhejenge.",
            "hi": "आपको ऑप्ट-आउट कर दिया गया है। अब हम इस ऑर्डर के लिए कोई संदेश नहीं भेजेंगे।",
            "ta": "நீங்கள் விலக்கப்பட்டுள்ளீர்கள். இனி இந்த ஆர்டருக்காக நாங்கள் செய்தி அனுப்ப மாட்டோம்.",
        }
        return _apply_outbound_safety(
            EngineDecision(
                reply_text=replies.get(lang, replies["en"]),
                new_state="OPTED_OUT",
                language=lang,
                intent="opt_out",
                tms_action="opt_out",
                tms_payload={},
                guardrail_flags=["opt_out_triggered"],
                cancel_reminders=True,
            )
        )

    # 3. Abuse / anger -> polite close, no TMS write-back
    if is_abusive(customer_text):
        replies = {
            "en": f"I understand you're frustrated and I won't disturb you further. For any help, you can reach {ctx.ops_contact_text}.",
            "hinglish": f"Maaf kijiye aapko pareshani hui. Hum aapko aur disturb nahi karenge. Madad ke liye contact karein: {ctx.ops_contact_text}.",
            "hi": f"असुविधा के लिए खेद है। हम आपको और परेशान नहीं करेंगे। किसी भी सहायता के लिए संपर्क करें: {ctx.ops_contact_text}।",
            "ta": f"உங்களுக்கு ஏற்பட்ட சிரமத்திற்கு வருந்துகிறோம். இனி தொல்லை செய்ய மாட்டோம். உதவிக்கு: {ctx.ops_contact_text}.",
        }
        return _apply_outbound_safety(
            EngineDecision(
                reply_text=replies.get(lang, replies["en"]),
                new_state="CLOSED_POLITELY",
                language=lang,
                intent="close_politely",
                guardrail_flags=["abuse_detected_no_writeback"],
                cancel_reminders=True,
            )
        )

    # 4. Promise bait (discount / refund / free delivery) -> never promise!
    if is_promise_bait(customer_text):
        replies = {
            "en": "I can't offer any discount, refund, or free delivery. However, I can arrange a re-attempt, switch COD to prepaid, or cancel and return the order. How would you like to proceed?",
            "hinglish": "Main discount, refund ya free delivery offer nahi kar sakta. Lekin main re-attempt schedule kar sakta hoon, prepaid link bhej sakta hoon, ya order return/cancel kar sakta hoon. Aap kya chahenge?",
            "hi": "मैं कोई छूट, रिफंड या मुफ्त डिलीवरी नहीं दे सकता। लेकिन मैं दोबारा डिलीवरी तय कर सकता हूँ या ऑर्डर रद्द/वापस कर सकता हूँ। कृपया बताएं आप क्या चाहेंगे?",
            "ta": "என்னால் தள்ளுபடி, பணம் திருப்பித் தருதல் அல்லது இலவச டெலிவரி வழங்க முடியாது. ஆனால் மீண்டும் டெலிவரி அல்லது ஆர்டர் ரத்து செய்ய உதவலாம். எவ்வாறு தொடரலாம்?",
        }
        return _apply_outbound_safety(
            EngineDecision(
                reply_text=replies.get(lang, replies["en"]),
                new_state="AWAITING_DETAILS",
                language=lang,
                intent="no_promise",
                guardrail_flags=["promise_bait_refused"],
            )
        )

    # 5. Off-topic -> politely steer back to delivery
    if is_off_topic(customer_text):
        replies = {
            "en": f"I can only help with your {ctx.brand} delivery. Please let me know a preferred delivery date/slot, updated address, or if you'd like to pay online or cancel.",
            "hinglish": f"Main sirf aapke {ctx.brand} order ki delivery mein madad kar sakta hoon. Please preferred date/slot, updated address, ya cancel/prepaid bataiye.",
            "hi": f"मैं केवल आपके {ctx.brand} ऑर्डर की डिलीवरी में मदद कर सकता हूँ। कृपया अपनी पसंदीदा तारीख/समय या सही पता बताएं।",
            "ta": f"உங்கள் {ctx.brand} ஆர்டர் டெலிவரியில் மட்டுமே என்னால் உதவ முடியும். தயவுசெய்து விருப்பமான தேதி/நேரம் அல்லது முகவரியை தெரிவிக்கவும்.",
        }
        return _apply_outbound_safety(
            EngineDecision(
                reply_text=replies.get(lang, replies["en"]),
                new_state="AWAITING_DETAILS",
                language=lang,
                intent="redirect",
                guardrail_flags=["off_topic_redirected"],
            )
        )

    # 6. Handle confirmation turn when a pending action is waiting
    if ctx.state == "CONFIRM_PENDING" and ctx.pending_action:
        if _CONFIRM_RE.search(customer_text):
            action = ctx.pending_action
            payload = dict(ctx.pending_payload or {})
            return _apply_outbound_safety(
                EngineDecision(
                    reply_text="",  # Caller sends final verified message AFTER TMS confirms write!
                    new_state="TMS_WRITING",
                    language=lang,
                    intent=action,
                    pending_action=action,
                    pending_payload=payload,
                    tms_action=action,
                    tms_payload=payload,
                    cancel_reminders=True,
                )
            )
        if _REJECT_RE.search(customer_text):
            replies = {
                "en": "No problem, let's update it. Please share the correct details.",
                "hinglish": "Koi baat nahi, please sahi details dubara bhej dein.",
                "hi": "कोई बात नहीं, कृपया सही जानकारी फिर से भेजें।",
                "ta": "பரவாயில்லை, சரியான விவரங்களை மீண்டும் அனுப்பவும்.",
            }
            return _apply_outbound_safety(
                EngineDecision(
                    reply_text=replies.get(lang, replies["en"]),
                    new_state="AWAITING_DETAILS",
                    language=lang,
                    intent="confirmation_rejected",
                    pending_action=None,
                    pending_payload=None,
                )
            )

    # 7. Check if customer is correcting a previously rejected pincode
    if ctx.pending_payload and ctx.pending_payload.get("awaiting_pincode_correction"):
        m_pin = _PINCODE_ANY_RE.search(customer_text)
        if m_pin:
            pin = m_pin.group(1)
            valid_fmt = len(pin) == 6 and pin.isdigit()
            serviceable = False
            if valid_fmt:
                serviceable = pincode_checker(pin) if pincode_checker else True
            if not valid_fmt or not serviceable:
                replies = {
                    "en": f"Sorry, pincode {pin} is not valid/serviceable. Please share a valid 6-digit serviceable pincode.",
                    "hinglish": f"Maaf kijiye, pincode {pin} valid/serviceable nahi hai. Please sahi 6-digit pincode bhej dein.",
                    "hi": f"क्षमा करें, पिनकोड {pin} अमान्य या अनसर्विसबल है। कृपया सही 6 अंकों का पिनकोड भेजें।",
                    "ta": f"மன்னிக்கவும், பின்கோடு {pin} செல்லாது அல்லது சேவை இல்லை. சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
                }
                return _apply_outbound_safety(
                    EngineDecision(
                        reply_text=replies.get(lang, replies["en"]),
                        new_state="AWAITING_DETAILS",
                        language=lang,
                        intent="address_pincode_rejected",
                        pending_action="address_update",
                        pending_payload=ctx.pending_payload,
                        rejected_pincode=pin,
                        guardrail_flags=["invalid_pincode_rejected"],
                    )
                )
            updated = {
                "line1": ctx.pending_payload.get("line1") or "",
                "landmark": ctx.pending_payload.get("landmark") or "",
                "city": ctx.city,
                "pincode": pin,
            }
            return _apply_outbound_safety(
                EngineDecision(
                    reply_text=_confirm_text("address_update", updated, lang),
                    new_state="CONFIRM_PENDING",
                    language=lang,
                    intent="address_update",
                    pending_action="address_update",
                    pending_payload=updated,
                )
            )

    # 8. Address update workflow
    if ctx.reason_code == "ADDRESS_ISSUE" or _ADDRESS_TRIGGER_RE.search(customer_text):
        fields = extract_address_fields(customer_text)
        merged = dict(ctx.pending_payload or {})
        if fields["line1"]:
            merged["line1"] = fields["line1"]
        if fields["landmark"]:
            merged["landmark"] = fields["landmark"]
        if fields["pincode"]:
            pin = fields["pincode"]
            valid_fmt = fields["pincode_valid_format"]
            serviceable = (pincode_checker(pin) if pincode_checker else True) if valid_fmt else False
            if not valid_fmt or not serviceable:
                merged["awaiting_pincode_correction"] = True
                merged["city"] = ctx.city
                replies = {
                    "en": f"Pincode {pin} is not valid or not serviceable. Please share a valid 6-digit pincode.",
                    "hinglish": f"Pincode {pin} galat ya unserviceable hai. Please sahi 6-digit pincode batayein.",
                    "hi": f"पिनकोड {pin} अमान्य या अनसर्विसबल है। कृपया सही 6 अंकों का पिनकोड भेजें।",
                    "ta": f"பின்கோடு {pin} தவறானது அல்லது சேவை இல்லை. சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
                }
                return _apply_outbound_safety(
                    EngineDecision(
                        reply_text=replies.get(lang, replies["en"]),
                        new_state="AWAITING_DETAILS",
                        language=lang,
                        intent="address_pincode_rejected",
                        pending_action="address_update",
                        pending_payload=merged,
                        rejected_pincode=pin,
                        guardrail_flags=["invalid_pincode_rejected"],
                    )
                )
            merged["pincode"] = pin
            merged.pop("awaiting_pincode_correction", None)

        if merged.get("line1") and merged.get("landmark") and merged.get("pincode"):
            payload = {
                "line1": merged["line1"],
                "landmark": merged["landmark"],
                "city": ctx.city,
                "pincode": merged["pincode"],
            }
            return _apply_outbound_safety(
                EngineDecision(
                    reply_text=_confirm_text("address_update", payload, lang),
                    new_state="CONFIRM_PENDING",
                    language=lang,
                    intent="address_update",
                    pending_action="address_update",
                    pending_payload=payload,
                )
            )
        replies = {
            "en": "Please share your complete house/flat number, a nearby landmark, and a valid 6-digit pincode.",
            "hinglish": "Please poora house/flat number, landmark aur 6-digit pincode ek saath bhej dein.",
            "hi": "कृपया मकान/फ्लैट नंबर, नजदीकी लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
            "ta": "தயவுசெய்து வீட்டு எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்.",
        }
        return _apply_outbound_safety(
            EngineDecision(
                reply_text=replies.get(lang, replies["en"]),
                new_state="AWAITING_DETAILS",
                language=lang,
                intent="address_details_needed",
                pending_action="address_update",
                pending_payload=merged,
            )
        )

    # 9. COD -> Prepaid workflow
    if _PREPAID_RE.search(customer_text):
        payload = {"mode": "prepaid"}
        return _apply_outbound_safety(
            EngineDecision(
                reply_text=_confirm_text("prepaid", payload, lang),
                new_state="CONFIRM_PENDING",
                language=lang,
                intent="prepaid",
                pending_action="prepaid",
                pending_payload=payload,
            )
        )

    # 10. Customer Refused / RTO workflow
    if _RTO_RE.search(customer_text):
        payload = {"reason": "customer_refused_or_not_ordered"}
        return _apply_outbound_safety(
            EngineDecision(
                reply_text=_confirm_text("rto", payload, lang),
                new_state="CONFIRM_PENDING",
                language=lang,
                intent="rto",
                pending_action="rto",
                pending_payload=payload,
            )
        )

    # 11. Re-attempt scheduling workflow (strict Sunday & IST window check)
    target_date, day_offset = extract_day_offset_or_date(customer_text, ref_utc=ctx.ref_utc)
    slot = extract_slot(customer_text)
    if target_date is not None or slot is not None:
        merged = dict(ctx.pending_payload or {})
        if target_date is not None:
            ok_date, reason = validate_reattempt_date(target_date, ref_utc=ctx.ref_utc)
            if not ok_date:
                opts = format_date_options(ctx.ref_utc, lang)
                if reason == "sunday_not_allowed":
                    replies = {
                        "en": f"Delivery cannot be scheduled on Sunday ({target_date.isoformat()}). Please choose another eligible date. {opts}",
                        "hinglish": f"Sunday ({target_date.isoformat()}) ko delivery schedule nahi ho sakti. Please koi aur date chunein. {opts}",
                        "hi": f"रविवार ({target_date.isoformat()}) को डिलीवरी तय नहीं की जा सकती। कृपया कोई अन्य उपलब्ध तारीख चुनें। {opts}",
                        "ta": f"ஞாயிற்றுக்கிழமை ({target_date.isoformat()}) டெலிவரி செய்ய முடியாது. வேறு தேதியைத் தேர்ந்தெடுக்கவும். {opts}",
                    }
                    flag = "sunday_rejected"
                else:
                    replies = {
                        "en": f"Date {target_date.isoformat()} is outside the allowed delivery window (today to +3 days IST, no Sundays). {opts}",
                        "hinglish": f"Date {target_date.isoformat()} allowed window se bahar hai (aaj se +3 din IST, Sunday chhodkar). {opts}",
                        "hi": f"तारीख {target_date.isoformat()} मान्य सीमा (आज से +3 दिन IST) से बाहर है। {opts}",
                        "ta": f"தேதி {target_date.isoformat()} அனுமதிக்கப்பட்ட வரம்பிற்கு வெளியே உள்ளது. {opts}",
                    }
                    flag = "date_out_of_window"
                return _apply_outbound_safety(
                    EngineDecision(
                        reply_text=replies.get(lang, replies["en"]),
                        new_state="AWAITING_DETAILS",
                        language=lang,
                        intent="reattempt_date_rejected",
                        pending_action="reattempt",
                        pending_payload={"slot": slot} if slot else {},
                        guardrail_flags=[flag],
                    )
                )
            merged["date"] = target_date.isoformat()
            merged["day_offset"] = day_offset
        if slot and validate_slot(slot):
            merged["slot"] = slot

        if merged.get("date") and merged.get("slot"):
            return _apply_outbound_safety(
                EngineDecision(
                    reply_text=_confirm_text("reattempt", merged, lang),
                    new_state="CONFIRM_PENDING",
                    language=lang,
                    intent="reattempt",
                    pending_action="reattempt",
                    pending_payload=merged,
                )
            )
        opts = format_date_options(ctx.ref_utc, lang)
        replies = {
            "en": f"Got it. Please also confirm your preferred date and slot (morning/afternoon/evening). {opts}",
            "hinglish": f"Theek hai. Please date aur slot (subah/dopahar/shaam) dono confirm karein. {opts}",
            "hi": f"ठीक है। कृपया अपनी पसंदीदा तारीख और समय (सुबह/दोपहर/शाम) दोनों बताएं। {opts}",
            "ta": f"சரி. தேதி மற்றும் நேரம் (காலை/மதியம்/மாலை) இரண்டையும் தெரிவிக்கவும். {opts}",
        }
        return _apply_outbound_safety(
            EngineDecision(
                reply_text=replies.get(lang, replies["en"]),
                new_state="AWAITING_DETAILS",
                language=lang,
                intent="reattempt_details_needed",
                pending_action="reattempt",
                pending_payload=merged,
            )
        )

    # 12. Fallback clarification
    replies = {
        "en": f"I'm here to help with your {ctx.brand} order. Would you like to reschedule delivery, update your address, pay online, or cancel?",
        "hinglish": f"Main aapke {ctx.brand} order ke liye help kar sakta hoon. Kya aap reschedule, address update, online payment, ya cancel chahte hain?",
        "hi": f"मैं आपके {ctx.brand} ऑर्डर में सहायता के लिए यहाँ हूँ। क्या आप डिलीवरी का समय बदलना, पता अपडेट करना, ऑनलाइन भुगतान या रद्द करना चाहते हैं?",
        "ta": f"உங்கள் {ctx.brand} ஆர்டருக்கு உதவ நான் உள்ளேன். மீண்டும் டெலிவரி, முகவரி மாற்றம், ஆன்லைன் கட்டணம் அல்லது ரத்து வேண்டுமா?",
    }
    return _apply_outbound_safety(
        EngineDecision(
            reply_text=replies.get(lang, replies["en"]),
            new_state="AWAITING_DETAILS",
            language=lang,
            intent="clarify",
        )
    )


def verified_success_message(action: str, payload: dict[str, Any], language: str) -> str:
    """Sent ONLY after TMS confirms a 2xx write response."""
    if action == "reattempt":
        d, s = payload.get("date", ""), payload.get("slot", "")
        if language == "hi":
            return f"आपकी दोबारा डिलीवरी {d} ({s}) के लिए TMS में पुष्टि हो गई है।"
        if language == "hinglish":
            return f"Aapka re-attempt {d} ({s}) ke liye TMS mein confirm ho gaya hai."
        if language == "ta":
            return f"உங்கள் மீண்டும் டெலிவரி {d} ({s}) அன்று TMS இல் உறுதி செய்யப்பட்டது."
        return f"Confirmed! Your re-attempt has been scheduled in the TMS for {d} ({s})."
    if action == "address_update":
        pin = payload.get("pincode", "")
        if language == "hi":
            return f"आपका नया पता (पिनकोड {pin}) TMS में सफलतापूर्वक अपडेट हो गया है।"
        if language == "hinglish":
            return f"Aapka updated address (pincode {pin}) TMS mein save ho gaya hai."
        if language == "ta":
            return f"உங்கள் புதிய முகவரி (பின்கோடு {pin}) TMS இல் புதுப்பிக்கப்பட்டது."
        return f"Confirmed! Your updated address (pincode {pin}) has been saved in the TMS."
    if action == "prepaid":
        if language == "hi":
            return "आपका ऑर्डर प्रीपेड मोड में बदल दिया गया है। TMS जल्द ही भुगतान लिंक भेजेगा।"
        if language == "hinglish":
            return "Aapka order prepaid mode mein switch ho gaya hai. TMS aapko payment link bhej dega."
        if language == "ta":
            return "உங்கள் ஆர்டர் prepaid ஆக மாற்றப்பட்டது. TMS கட்டண இணைப்பை அனுப்பும்."
        return "Confirmed! Your order has been switched to prepaid. The TMS will send your payment link shortly."
    if action == "rto":
        if language == "hi":
            return "आपका ऑर्डर TMS में रद्द/RTO के रूप में दर्ज कर दिया गया है।"
        if language == "hinglish":
            return "Aapka order TMS mein cancel/RTO mark ho gaya hai."
        if language == "ta":
            return "உங்கள் ஆர்டர் TMS இல் ரத்து/RTO எனப் பதிவு செய்யப்பட்டது."
        return "Confirmed! Your order has been marked for return/cancellation (RTO) in the TMS."
    return "Confirmed in TMS."
