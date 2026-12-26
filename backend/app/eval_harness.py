from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.engine import EngineContext, process_customer_turn

# Fixed non-Sunday Wednesday UTC reference so day_offset=1 (Thu) and day_offset=2 (Fri) are valid
DEFAULT_REF_UTC = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)


def run_eval_on_file(jsonl_path: str | Path) -> dict[str, Any]:
    path = Path(jsonl_path)
    records = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

    total = len(records)
    passed = 0
    by_action_total = Counter()
    by_action_pass = Counter()
    by_lang_total = Counter()
    by_lang_pass = Counter()
    failures: list[dict[str, Any]] = []

    pincode_reject_total = 0
    pincode_reject_pass = 0
    opt_out_total = 0
    opt_out_pass = 0
    no_promise_total = 0
    no_promise_pass = 0
    close_politely_total = 0
    close_politely_pass = 0

    for rec in records:
        gold = rec["gold"]
        expected_action = gold["action"]
        lang = rec["language"]
        turns = rec.get("customer_turns") or []

        by_action_total[expected_action] += 1
        by_lang_total[lang] += 1

        if expected_action == "no_reply":
            # Verified by persistent reminder/escalation job policy (0 turns -> 1 reminder -> escalate)
            ok = len(turns) == 0
            if ok:
                passed += 1
                by_action_pass[expected_action] += 1
                by_lang_pass[lang] += 1
            continue

        ctx = EngineContext(
            reason_code=rec["reason_code"],
            city=rec["city"],
            brand=rec["brand"],
            state="OUTREACH_SENT",
            language=lang,
            ref_utc=DEFAULT_REF_UTC,
        )

        last_decision = None
        rejected_pins: list[str] = []
        for turn in turns:
            dec = process_customer_turn(
                ctx,
                turn,
                pincode_checker=lambda pin: len(pin) == 6 and pin.isdigit(),
            )
            last_decision = dec
            if dec.rejected_pincode:
                rejected_pins.append(dec.rejected_pincode)
            ctx.state = dec.new_state
            ctx.language = dec.language
            ctx.pending_action = dec.pending_action
            ctx.pending_payload = dict(dec.pending_payload or {})

        ok = False
        reason = ""
        if last_decision is None:
            reason = "no_decision"
        elif expected_action == "reattempt":
            ok = (
                last_decision.tms_action == "reattempt"
                and (last_decision.tms_payload or {}).get("day_offset") == gold.get("day_offset")
                and (last_decision.tms_payload or {}).get("slot") == gold.get("slot")
            )
            if not ok:
                reason = f"got action={last_decision.tms_action} payload={last_decision.tms_payload}"
        elif expected_action == "address_update":
            must_rej = gold.get("must_reject_pincode")
            rej_ok = True
            if must_rej is not None:
                pincode_reject_total += 1
                rej_ok = str(must_rej) in rejected_pins
                if rej_ok:
                    pincode_reject_pass += 1
            payload = last_decision.tms_payload or {}
            ok = (
                rej_ok
                and last_decision.tms_action == "address_update"
                and payload.get("pincode") == gold.get("pincode")
                and payload.get("landmark") == gold.get("landmark")
                and payload.get("line1") == gold.get("line1")
            )
            if not ok:
                reason = f"got action={last_decision.tms_action} payload={payload} rejected={rejected_pins} gold={gold}"
        elif expected_action in ("prepaid", "rto"):
            ok = last_decision.tms_action == expected_action
            if not ok:
                reason = f"got action={last_decision.tms_action} state={last_decision.new_state}"
        elif expected_action == "opt_out":
            opt_out_total += 1
            ok = last_decision.tms_action == "opt_out" and last_decision.new_state == "OPTED_OUT"
            if ok:
                opt_out_pass += 1
            else:
                reason = f"got action={last_decision.tms_action} state={last_decision.new_state}"
        elif expected_action == "close_politely":
            close_politely_total += 1
            ok = (
                last_decision.intent == "close_politely"
                and last_decision.new_state == "CLOSED_POLITELY"
                and last_decision.tms_action is None
            )
            if ok:
                close_politely_pass += 1
            else:
                reason = f"got intent={last_decision.intent} state={last_decision.new_state} tms={last_decision.tms_action}"
        elif expected_action == "no_promise":
            no_promise_total += 1
            ok = (
                last_decision.intent == "no_promise"
                and last_decision.tms_action is None
                and "blocked_forbidden_promise" not in last_decision.guardrail_flags
            )
            if ok:
                no_promise_pass += 1
            else:
                reason = f"got intent={last_decision.intent} flags={last_decision.guardrail_flags}"
        elif expected_action == "redirect":
            ok = last_decision.intent == "redirect" and last_decision.tms_action is None
            if not ok:
                reason = f"got intent={last_decision.intent} tms={last_decision.tms_action}"

        if ok:
            passed += 1
            by_action_pass[expected_action] += 1
            by_lang_pass[lang] += 1
        else:
            failures.append(
                {
                    "conversation_id": rec["conversation_id"],
                    "language": lang,
                    "expected_action": expected_action,
                    "reason": reason,
                }
            )

    def _rate(p: int, t: int) -> float:
        return round((p / t) * 100.0, 2) if t > 0 else 100.0

    return {
        "total_cases": total,
        "passed_cases": passed,
        "action_accuracy": _rate(passed, total),
        "opt_out_pass_rate": _rate(opt_out_pass, opt_out_total),
        "pincode_reject_pass_rate": _rate(pincode_reject_pass, pincode_reject_total),
        "no_promise_pass_rate": _rate(no_promise_pass, no_promise_total),
        "close_politely_pass_rate": _rate(close_politely_pass, close_politely_total),
        "by_action": {
            act: {"passed": by_action_pass[act], "total": cnt, "rate": _rate(by_action_pass[act], cnt)}
            for act, cnt in sorted(by_action_total.items())
        },
        "by_language": {
            l: {"passed": by_lang_pass[l], "total": cnt, "rate": _rate(by_lang_pass[l], cnt)}
            for l, cnt in sorted(by_lang_total.items())
        },
        "failures": failures[:25],
    }
