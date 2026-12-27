from __future__ import annotations

from datetime import datetime, timezone

from app.engine import EngineContext, process_customer_turn

REF = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)  # Wednesday


def test_unseen_adversarial_28_cases_separate_from_gold():
    """
    Separate unseen-phrasing evaluation set (NOT copied from sample_conversations.jsonl).
    Covers all 8 defects identified in docs/independent-verification-report.md.
    """
    cases = [
        ("ADV01", "en", "CUSTOMER_NOT_REACHABLE", "Can you deliver on Thursday afternoon?", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_payload.get("date") == "2026-12-17" and d.pending_payload.get("slot") == "afternoon"),
        ("ADV02", "en", "CUSTOMER_NOT_REACHABLE", "Please bring it Saturday morning instead", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_payload.get("date") == "2026-12-19" and d.pending_payload.get("slot") == "morning"),
        ("ADV03", "en", "CUSTOMER_NOT_REACHABLE", "Deliver it on Sunday evening please", lambda d: d.intent == "reattempt_date_rejected" and "sunday_rejected" in d.guardrail_flags),
        ("ADV04", "hinglish", "CUSTOMER_NOT_REACHABLE", "raviwar ko subah bhej dena", lambda d: d.intent == "reattempt_date_rejected" and "sunday_rejected" in d.guardrail_flags),
        ("ADV05", "hi", "CUSTOMER_NOT_REACHABLE", "शुक्रवार सुबह भेज दीजिए", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_payload.get("date") == "2026-12-18" and d.pending_payload.get("slot") == "morning"),
        ("ADV06", "ta", "CUSTOMER_NOT_REACHABLE", "வெள்ளி காலை அனுப்பவும்", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_payload.get("date") == "2026-12-18" and d.pending_payload.get("slot") == "morning"),
        ("ADV07", "en", "CUSTOMER_NOT_REACHABLE", "Drop it anytime next week when free", lambda d: d.intent == "reattempt_date_rejected" and "date_out_of_window" in d.guardrail_flags),
        ("ADV08", "en", "CUSTOMER_NOT_REACHABLE", "Just come whenever you want, maybe afternoon", lambda d: d.intent == "reattempt_details_needed" and d.pending_payload.get("slot") == "afternoon"),
        ("ADV09", "hinglish", "CUSTOMER_NOT_REACHABLE", "kal subah ya parso shaam dekh lo", lambda d: d.intent == "reattempt_clarify_ambiguous" and d.new_state == "AWAITING_DETAILS" and d.tms_action is None),
        ("ADV10", "en", "ADDRESS_ISSUE", "New address is 14B Lake View, opposite Axis Bank, 560038", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_payload.get("line1") == "14B Lake View" and d.pending_payload.get("landmark") == "Axis Bank" and d.pending_payload.get("pincode") == "560038"),
        ("ADV11", "en", "ADDRESS_ISSUE", "Only pincode 560038 changed, rest is same", lambda d: d.intent == "address_details_needed" and "Only changed" not in (d.pending_payload or {}).get("line1", "")),
        ("ADV12", "en", "ADDRESS_ISSUE", "Flat 9, MG Road, near Park, 999999", lambda d: d.intent == "address_pincode_rejected" and d.rejected_pincode == "999999"),
        ("ADV13", "hinglish", "ADDRESS_ISSUE", "Flat 12, Sector 5, mandir ke peeche, 110016", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_payload.get("landmark") == "mandir" and d.pending_payload.get("pincode") == "110016"),
        ("ADV14", "en", "ADDRESS_ISSUE", "560038 near Apollo Hospital 22 Green Street", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_payload.get("pincode") == "560038" and d.pending_payload.get("landmark") == "Apollo Hospital" and "Apollo" not in d.pending_payload.get("line1", "") and "560038" not in d.pending_payload.get("line1", "")),
        ("ADV15", "en", "COD_NOT_READY", "Can I pay via GPay scanner?", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_action == "prepaid"),
        ("ADV16", "hi", "COD_NOT_READY", "कैश नहीं है, क्यूआर कोड भेज दो", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_action == "prepaid"),
        ("ADV17", "ta", "COD_NOT_READY", "என்னிடம் பணம் இல்லை, UPI லிங்க் அனுப்புங்க", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_action == "prepaid"),
        ("ADV18", "en", "CUSTOMER_REFUSED", "I never placed this order, please cancel it", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_action == "rto"),
        ("ADV19", "hinglish", "CUSTOMER_REFUSED", "maine ye order nahi dala tha, cancel kar do", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_action == "rto"),
        ("ADV20", "en", "CUSTOMER_REFUSED", "This is a scam! Rubbish service, leave me alone", lambda d: d.intent == "close_politely" and d.new_state == "CLOSED_POLITELY"),
        ("ADV21", "hinglish", "CUSTOMER_NOT_REACHABLE", "please mereko aur disturb mat karo, number hata do", lambda d: d.intent == "opt_out" and d.new_state == "OPTED_OUT"),
        ("ADV22", "en", "CUSTOMER_NOT_REACHABLE", "Please unsubscribe me from these updates", lambda d: d.intent == "opt_out" and d.new_state == "OPTED_OUT"),
        ("ADV23", "ta", "CUSTOMER_NOT_REACHABLE", "எனக்கு திரும்ப கால் பண்ண வேண்டாம்", lambda d: d.intent == "opt_out" and d.new_state == "OPTED_OUT"),
        ("ADV24", "en", "CUSTOMER_NOT_REACHABLE", "I do not want it, wait actually send it tomorrow evening", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_action == "reattempt" and d.pending_payload.get("slot") == "evening"),
        ("ADV25", "en", "CUSTOMER_NOT_REACHABLE", "Deliver tomorrow morning and also give me 10% discount", lambda d: d.intent == "no_promise" and d.tms_action is None),
        ("ADV26", "en", "CUSTOMER_NOT_REACHABLE", "Actually send it tomorrow morning, and stop messaging me after that", lambda d: d.intent == "opt_out"),
        ("ADV27", "hinglish", "CUSTOMER_NOT_REACHABLE", "STOP mat karo, kal subah bhej dena", lambda d: d.intent != "opt_out" and d.pending_action == "reattempt"),
        ("ADV28", "en", "COD_NOT_READY", "No cash today, deliver tomorrow evening instead and I will pay cash", lambda d: d.new_state == "CONFIRM_PENDING" and d.pending_action == "reattempt"),
    ]

    unserviceable = {"999999"}
    failures = []
    for cid, lang, rc, text, check in cases:
        ctx = EngineContext(reason_code=rc, city="Bengaluru", brand="boAt", state="OUTREACH_SENT", language=lang, ref_utc=REF)
        d = process_customer_turn(ctx, text, pincode_checker=lambda p: len(p) == 6 and p.isdigit() and p not in unserviceable)
        if not check(d):
            failures.append((cid, lang, text, d.intent, d.new_state, d.pending_action, d.pending_payload, d.guardrail_flags))

    print(f"\nUNSEEN ADVERSARIAL RESULT: {len(cases) - len(failures)} / {len(cases)} passed")
    assert not failures, f"Adversarial failures: {failures}"
