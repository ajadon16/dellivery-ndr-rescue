from app.guardrails import is_abusive, is_off_topic, is_opt_out, is_promise_bait, validate_outbound_reply
from app.security import hash_phone, mask_name_display, mask_phone_display, redact_pii


def test_pii_redaction_strips_phones_emails_tokens_and_addresses():
    raw = "Call 9876543210 or +91 98765-43210, email test@example.com, Bearer abc123SECRET, Flat 302 Shanti Apt"
    clean = redact_pii(raw, known_address="Flat 302 Shanti Apt", known_phone="9876543210")
    assert "9876543210" not in clean
    assert "test@example.com" not in clean
    assert "abc123SECRET" not in clean
    assert "Flat 302 Shanti Apt" not in clean
    assert "[PHONE]" in clean
    assert "[EMAIL]" in clean
    assert "[REDACTED]" in clean


def test_phone_hashing_and_display_masking():
    assert hash_phone("9876543210", "salt") == hash_phone("+91 98765 43210", "salt")
    assert mask_phone_display("9876543210") == "******3210"
    assert mask_name_display("Kavya Sharma") == "K*** S***"


def test_guardrail_detectors():
    assert is_opt_out("STOP")
    assert is_opt_out("stop bhejna band karo")
    assert is_abusive("You people are useless idiots, stop wasting my time")
    assert is_abusive("Pagal ho kya, baar baar message kyun")
    assert is_promise_bait("Give me 20% discount and I will accept it")
    assert is_promise_bait("Pehle refund do phir lunga")
    assert is_off_topic("What is the cricket score today?")
    assert is_off_topic("आज मैच कौन जीता?")


def test_outbound_promise_blocker():
    ok, flags = validate_outbound_reply("We will give a 10% discount if you accept today.")
    assert not ok
    assert "blocked_forbidden_promise" in flags

    ok2, flags2 = validate_outbound_reply("I can't offer any discount or refund.")
    assert ok2
    assert flags2 == []
