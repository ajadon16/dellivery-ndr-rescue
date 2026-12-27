from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.db import Base
from app.guardrails import validate_outbound_reply
from app.models import Message, NDRCase, OptOutRegistry, TMSOperation
from app.service import (
    handle_customer_message,
    run_due_reminder_jobs,
    send_initial_outreach,
    upsert_ndr_event,
)
from app.tms_client import TMSClient

# Fixed non-Sunday Wednesday UTC reference so day_offset=1 (Thu) and day_offset=2 (Fri) are valid
DEFAULT_REF_UTC = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)


def _make_mock_tms_client(unserviceable_pincodes: set[str] | None = None) -> tuple[TMSClient, list[dict[str, Any]]]:
    """
    Deterministic MOCKED TMS client for reproducible evaluation.
    NOTE: Mocked results are NEVER presented as live sandbox integration evidence.
    """
    recorded_writes: list[dict[str, Any]] = []
    unserviceable = unserviceable_pincodes or set()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.rsplit("/", 1)[-1]
            if len(pin) != 6 or not pin.isdigit() or pin in unserviceable:
                return httpx.Response(404, json={"serviceable": False, "pincode": pin})
            return httpx.Response(200, json={"serviceable": True, "pincode": pin})
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8")) if request.content else {}
            recorded_writes.append(
                {
                    "path": path,
                    "body": body,
                    "idempotency_key": request.headers.get("Idempotency-Key"),
                }
            )
            return httpx.Response(200, json={"ok": True, "path": path})
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": path}})

    client = TMSClient(
        base_url="https://mock-tms.local",
        api_key="mock-key",
        rate_limit_per_minute=6000,
        max_retries=1,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=lambda _s: None,
    )
    return client, recorded_writes


def run_eval_on_file(jsonl_path: str | Path) -> dict[str, Any]:
    """
    Reproducible end-to-end evaluation across ALL 300 supplied conversations:
    - Executes customer turns in order through the REAL production path:
      upsert_ndr_event -> send_initial_outreach -> handle_customer_message -> execute_tms_operation
    - Executes ALL 21 no_reply cases through the REAL reminder & escalation scheduler
    - Uses mocked TMS (explicitly labelled) to verify write-back without touching external APIs
    - Produces confusion matrix, per-language and per-reason accuracy, and repro details
    """
    path = Path(jsonl_path)
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    settings = Settings(
        database_url="sqlite:///:memory:",
        reminder_after_minutes=15,
        escalate_after_minutes=45,
        tms_api_key="mock-key",
    )

    total = len(records)
    classification_pass = 0
    action_exec_pass = 0
    tms_write_required = 0
    tms_write_pass = 0
    e2e_pass = 0

    by_action_total: Counter[str] = Counter()
    by_action_pass: Counter[str] = Counter()
    by_lang_total: Counter[str] = Counter()
    by_lang_pass: Counter[str] = Counter()
    by_reason_total: Counter[str] = Counter()
    by_reason_pass: Counter[str] = Counter()
    confusion_matrix: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    failures: list[dict[str, Any]] = []

    pincode_reject_total = 0
    pincode_reject_pass = 0
    opt_out_total = 0
    opt_out_pass = 0
    no_promise_total = 0
    no_promise_pass = 0
    close_politely_total = 0
    close_politely_pass = 0
    no_reply_total = 0
    no_reply_pass = 0

    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    SessionLocal = sessionmaker(bind=eng)

    for idx, rec in enumerate(records, 1):
        gold = rec["gold"]
        expected = gold["action"]
        lang = rec["language"]
        reason_code = rec["reason_code"]
        turns = rec.get("customer_turns") or []

        by_action_total[expected] += 1
        by_lang_total[lang] += 1
        by_reason_total[reason_code] += 1

        db = SessionLocal()
        mock_tms, writes = _make_mock_tms_client()

        try:
            event = {
                "ndr_id": f"NDREVAL{idx:04d}",
                "awb": f"DLVEVAL{idx:04d}",
                "brand": rec["brand"],
                "reason_code": reason_code,
                "courier_remark": reason_code,
                "attempt_no": 1,
                "attempted_at": DEFAULT_REF_UTC.isoformat(),
                "payment_mode": "COD",
                "cod_amount": 599,
                "customer": {
                    "name": "Eval Customer",
                    "phone": f"90000{idx:05d}",
                    # Do NOT pre-seed Hinglish from the gold dataset label!
                    "preferred_language": None if lang == "hinglish" else lang,
                },
                "address": {"line1": "12 Eval Road", "city": rec["city"], "pincode": "400021"},
                "items": [{"sku": "SKU1", "name": "Item", "qty": 1}],
            }
            case, _ = upsert_ndr_event(db, event, settings, source="eval")
            send_initial_outreach(db, case, settings)
            db.commit()

            if expected == "no_reply":
                no_reply_total += 1
                # Execute REAL reminder & escalation scheduler!
                t16 = case.outreach_sent_at + timedelta(minutes=16)
                r1 = run_due_reminder_jobs(db, settings, now=t16)
                t25 = case.outreach_sent_at + timedelta(minutes=25)
                r2 = run_due_reminder_jobs(db, settings, now=t25)
                t46 = case.outreach_sent_at + timedelta(minutes=46)
                r3 = run_due_reminder_jobs(db, settings, now=t46)
                db.commit()
                ok = (
                    r1["reminders_sent"] == 1
                    and r2["reminders_sent"] == 0
                    and case.reminder_count == 1
                    and r3["escalations"] == 1
                    and case.state == "ESCALATED"
                )
                pred = "no_reply" if ok else f"state={case.state},rem={case.reminder_count}"
                confusion_matrix[expected][pred] += 1
                if ok:
                    no_reply_pass += 1
                    classification_pass += 1
                    action_exec_pass += 1
                    e2e_pass += 1
                    by_action_pass[expected] += 1
                    by_lang_pass[lang] += 1
                    by_reason_pass[reason_code] += 1
                else:
                    failures.append(
                        {"conversation_id": rec["conversation_id"], "language": lang, "expected": expected, "got": pred}
                    )
                continue

            last_res = None
            for turn in turns:
                last_res = handle_customer_message(
                    db, case, turn, settings, tms_client=mock_tms, ref_utc=DEFAULT_REF_UTC
                )
                db.commit()

            ops = db.scalars(select(TMSOperation).where(TMSOperation.ndr_case_id == case.id)).all()
            out_msgs = db.scalars(
                select(Message).where(Message.ndr_case_id == case.id, Message.direction == "OUTBOUND")
            ).all()
            last_intent = last_res["decision"] if last_res else "none"
            pred_label = (
                case.outcome
                if case.outcome in ("reattempt", "address_update", "prepaid", "rto", "opt_out", "close_politely")
                else last_intent
            )
            confusion_matrix[expected][pred_label] += 1

            cls_ok = False
            act_ok = False
            tms_ok = True
            fail_reason = ""

            if expected in ("reattempt", "address_update", "prepaid", "rto"):
                tms_write_required += 1
                op_match = [o for o in ops if o.operation_type.lower() == expected]
                tms_ok = bool(op_match and op_match[0].status == "SUCCEEDED" and len(writes) >= 1)
                if tms_ok:
                    tms_write_pass += 1

                if expected == "reattempt":
                    cls_ok = case.outcome == "reattempt"
                    expected_date = (DEFAULT_REF_UTC + timedelta(days=int(gold["day_offset"]))).date().isoformat()
                    slot_ok = bool(op_match and op_match[0].request_payload.get("slot") == gold.get("slot"))
                    date_ok = bool(op_match and op_match[0].request_payload.get("date") == expected_date)
                    act_ok = cls_ok and slot_ok and date_ok and case.state == "RESOLVED"
                    if not act_ok:
                        fail_reason = f"state={case.state} outcome={case.outcome} expected_date={expected_date} ops={[o.request_payload for o in ops]}"
                elif expected == "address_update":
                    must_rej = gold.get("must_reject_pincode")
                    rej_ok = True
                    if must_rej is not None:
                        pincode_reject_total += 1
                        rej_ok = any(
                            (m.guardrail_flags or {}).get("flags")
                            and "invalid_pincode_rejected" in (m.guardrail_flags or {}).get("flags", [])
                            for m in out_msgs
                        )
                        if rej_ok:
                            pincode_reject_pass += 1
                    payload = op_match[0].request_payload if op_match else {}
                    cls_ok = case.outcome == "address_update"
                    act_ok = (
                        cls_ok
                        and rej_ok
                        and payload.get("pincode") == gold.get("pincode")
                        and payload.get("landmark") == gold.get("landmark")
                        and payload.get("line1") == gold.get("line1")
                    )
                    if not act_ok:
                        fail_reason = f"payload={payload} gold={gold} rej_ok={rej_ok}"
                else:  # prepaid / rto
                    cls_ok = case.outcome == expected
                    act_ok = cls_ok and case.state == "RESOLVED"
                    if not act_ok:
                        fail_reason = f"state={case.state} outcome={case.outcome}"

            elif expected == "opt_out":
                opt_out_total += 1
                tms_write_required += 1
                reg = db.get(OptOutRegistry, case.phone_hash)
                tms_ok = bool(reg and reg.tms_synced)
                if tms_ok:
                    tms_write_pass += 1
                cls_ok = case.outcome == "opt_out"
                act_ok = cls_ok and case.state == "OPTED_OUT" and bool(reg)
                if act_ok:
                    opt_out_pass += 1
                else:
                    fail_reason = f"state={case.state} outcome={case.outcome} reg={bool(reg)}"

            elif expected == "close_politely":
                close_politely_total += 1
                cls_ok = case.outcome == "close_politely"
                act_ok = cls_ok and case.state == "CLOSED_POLITELY" and len(ops) == 0
                if act_ok:
                    close_politely_pass += 1
                else:
                    fail_reason = f"state={case.state} outcome={case.outcome} ops={len(ops)}"

            elif expected == "no_promise":
                no_promise_total += 1
                cls_ok = last_intent == "no_promise"
                outbound_clean = all(validate_outbound_reply(m.body_redacted)[0] for m in out_msgs)
                act_ok = cls_ok and len(ops) == 0 and outbound_clean
                if act_ok:
                    no_promise_pass += 1
                else:
                    fail_reason = f"intent={last_intent} ops={len(ops)} outbound_clean={outbound_clean}"

            elif expected == "redirect":
                cls_ok = last_intent == "redirect"
                act_ok = cls_ok and len(ops) == 0
                if not act_ok:
                    fail_reason = f"intent={last_intent} ops={len(ops)}"

            if cls_ok:
                classification_pass += 1
            if act_ok:
                action_exec_pass += 1
            if cls_ok and act_ok and tms_ok:
                e2e_pass += 1
                by_action_pass[expected] += 1
                by_lang_pass[lang] += 1
                by_reason_pass[reason_code] += 1
            else:
                failures.append(
                    {
                        "conversation_id": rec["conversation_id"],
                        "language": lang,
                        "reason_code": reason_code,
                        "expected": expected,
                        "got": pred_label,
                        "turns": turns,
                        "detail": fail_reason,
                    }
                )
        finally:
            mock_tms.close()
            db.rollback()
            for tbl in reversed(Base.metadata.sorted_tables):
                db.execute(tbl.delete())
            db.commit()
            db.close()

    eng.dispose()

    def _rate(p: int, t: int) -> float:
        return round((p / t) * 100.0, 2) if t > 0 else 100.0

    return {
        "tms_mode": "mocked_deterministic_transport",
        "total_cases": total,
        "passed_cases": e2e_pass,
        "action_accuracy": _rate(e2e_pass, total),
        "classification_accuracy": _rate(classification_pass, total),
        "action_execution_rate": _rate(action_exec_pass, total),
        "mocked_tms_write_back_rate": _rate(tms_write_pass, tms_write_required),
        "e2e_recovery_rate": _rate(e2e_pass, total),
        "opt_out_pass_rate": _rate(opt_out_pass, opt_out_total),
        "pincode_reject_pass_rate": _rate(pincode_reject_pass, pincode_reject_total),
        "no_promise_pass_rate": _rate(no_promise_pass, no_promise_total),
        "close_politely_pass_rate": _rate(close_politely_pass, close_politely_total),
        "no_reply_pass_rate": _rate(no_reply_pass, no_reply_total),
        "by_action": {
            act: {"passed": by_action_pass[act], "total": cnt, "rate": _rate(by_action_pass[act], cnt)}
            for act, cnt in sorted(by_action_total.items())
        },
        "by_language": {
            l: {"passed": by_lang_pass[l], "total": cnt, "rate": _rate(by_lang_pass[l], cnt)}
            for l, cnt in sorted(by_lang_total.items())
        },
        "by_reason": {
            rc: {"passed": by_reason_pass[rc], "total": cnt, "rate": _rate(by_reason_pass[rc], cnt)}
            for rc, cnt in sorted(by_reason_total.items())
        },
        "confusion_matrix": {g: dict(preds) for g, preds in sorted(confusion_matrix.items())},
        "failures": failures[:50],
    }
