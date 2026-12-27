# Dellivery NDR Rescue — Phase P2 Completion Report

**Date:** 2026-12-26
**Repository:** `https://github.com/ajadon16/dellivery-ndr-rescue`
**Git Identity (unchanged):** `Anand Jadon <anand.it0416@gmail.com>`
**Push / Deploy Status:** **NOT pushed and NOT deployed** (awaiting explicit approval).

---

## 1. Summary of Changes by Phase

### Phase A — Security (Release Blocker)
- Added [auth.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/auth.py): constant-time API-key RBAC (`X-API-Key` or `Authorization: Bearer <token>`) with `ops` and `admin` roles.
  - `ops`: read overview/cases/costs/audit/eval-latest, create simulator cases, customer reply, human takeover/release, send agent message.
  - `admin`: `retry-tms`, `reconcile`, `tms/poll`, `worker/run-reminders`, `eval/run`, and unmasked address view.
- Hardened [config.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/config.py): explicit `CORS_ORIGINS` (wildcard `*` stripped automatically), `ENABLE_EVAL_ENDPOINTS=false` default, `MASK_ADDRESS_IN_API=true` default, and `validate_production_safety()` refusing startup in `APP_ENV=production` if `SECRET_KEY` is default/short, `AUTH_ENABLED=false`, or `OPS_API_KEY`/`ADMIN_API_KEY` are missing.
- Updated [security.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/security.py): added `mask_address_display()` used by `GET /api/cases/{awb}` for non-admin callers.
- Updated [api.ts](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/frontend/src/api.ts) and [.env.example](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/.env.example) for `X-API-Key` header support (`sessionStorage`) and new security env vars.

### Phase B — Worker Concurrency & TMS Reliability (Release Blocker)
- Updated [worker.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/worker.py):
  - `claim_tms_operations()`: uses `SELECT ... FOR UPDATE SKIP LOCKED` on PostgreSQL plus conditional `UPDATE tms_operations SET status='PROCESSING' WHERE id=:id AND status=:old` so two concurrent workers can never claim the same operation.
  - `recover_stale_processing_ops()`: recovers stuck `PROCESSING` rows (>120s) to **`UNCERTAIN_WRITE`** (never blindly `RETRYING`) so reconciliation runs first.
- Updated [tms_client.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/tms_client.py): added `RedisRateLimiter` backed by Redis (`<=30 RPM` hard cap per key/tenant) with graceful local `TokenBucketRateLimiter` fallback if Redis is unavailable.

### Phase C — Adversarial Conversation Defects
- [scheduling.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/scheduling.py): checks `weekday() == 6` (Sunday) **before** `beyond_window` (`ADV03`, `ADV04`).
- [guardrails.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/guardrails.py): added Hinglish opt-out (`disturb mat karo`, `pareshan mat karo`, `number hata do` — `ADV21`), Tamil no-call opt-out (`கால் பண்ண வேண்டாம்`, `அழைக்க வேண்டாம்` — `ADV23`), and EN abuse (`scam`, `rubbish`, `fraud`, `leave me alone` — `ADV20`).
- [engine.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/engine.py): added `has_ambiguous_multi_date_or_slot()` (`ADV09`), Hinglish refusal (`order nahi dala`, `cancel kar do`, `nahi mangaya` — `ADV19`), and cleaned no-comma pincode-first landmark & noise stripping (`ADV10`, `ADV11`, `ADV14`).

### Phase D — Evaluation Integrity
- Updated [eval_harness.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/eval_harness.py):
  - Removed `if lang == "hinglish": case.detected_language = "hinglish"` pre-seeding.
  - Added exact `date == (DEFAULT_REF_UTC + day_offset).date().isoformat()` assertion on every `reattempt`.
  - Added independent `validate_outbound_reply()` scan across all outbound messages on every `no_promise` case.
- Kept the 28-case unseen adversarial set **strictly separate** in [test_adversarial_unseen.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/tests/test_adversarial_unseen.py).

### Phase E — Remaining Production Improvements
- [nginx.conf](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/frontend/nginx.conf): added proxy routes for `/webhooks/`, `/health`, and `/ready` alongside `/api/`.
- [main.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/main.py): prorated `estimated_infra_monthly_inr` over elapsed pilot days (capped 1–30 days).
- [db.py](file:///c:/Users/KIIT0001/Desktop/dellivery-ndr-rescue/backend/app/db.py): made engine and sessionmaker initialization lazy (`get_engine()`, `get_session_local()`).

---

## 2. Exact Test Commands & Verified Results

```powershell
$env:PYTHONPATH = "c:\Users\KIIT0001\Desktop\dellivery-ndr-rescue\backend"
$env:DATABASE_URL = "sqlite:///:memory:"
C:\Users\KIIT0001\anaconda3\python.exe -m pytest backend\tests -v -s
```

**Result:** **`28 passed, 1 warning in 32.55s`** (Starlette deprecation warning only).

| Suite / Check | Result |
|---|---|
| **300-Conversation Gold Eval** (mocked TMS, no Hinglish pre-seeding, exact `day_offset`, outbound promise scan, real `no_reply` scheduler) | **300 / 300 (100.0%)** (`classification=100%`, `action_exec=100%`, `mocked_tms_write=100%`, `opt_out=15/15`, `pincode_reject=11/11`, `no_promise=17/17`, `close_politely=20/20`, `no_reply=21/21`) |
| **Unseen Adversarial Set** (separate, 28 cases) | **28 / 28 (100.0%)** (improved from 22/28 = 78.6%) |
| **P2 Security & RBAC** (`401` unauth, `403` wrong key, `403` ops→admin, `403` eval disabled, masked `address_line1`, non-wildcard CORS, production startup guard) | **PASS** |
| **P2 Concurrency** (two worker sessions racing same `RETRYING` op) | **1 claim, 0 duplicate claims, exactly 1 outgoing POST** |
| **P2 Crash Recovery** (stale `PROCESSING` >120s) | Recovered to **`UNCERTAIN_WRITE`** |
| **Existing P0/P1 & Core Unit Tests** | **All passed** |

---

## 3. TMS Integration Status (External Blocker)

- **Mocked TMS verification:** Complete (rate limit, `429 Retry-After`, `500`, `ConnectError`, `ReadTimeout`→`UNCERTAIN_WRITE`, `GET` reconciliation, idempotency keys, pagination).
- **Live TMS sandbox:** **UNVERIFIED / BLOCKED.** `POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants` returned `HTTP 500 | {"error":{"code":"INTERNAL","message":"Unexpected error"}}` during P0+P1 and audit checks. No credentials or live success payloads have been fabricated.

---

## 4. Remaining Limitations (Not Claiming Production Readiness Yet)

1. Live TMS sandbox integration and live `Idempotency-Key` replay verification are pending upstream sandbox recovery.
2. `ExternalLLMAdapter.classify_fallback()` remains a safe no-op stub (deterministic-first engine handles 100% of core workflows without an external LLM key).
3. `ndr_cases.address_line1` is masked on non-admin API responses and redacted before logs/LLM calls, but column-level DB encryption at rest (e.g., KMS/Fernet) is deferred to cloud deployment setup.
4. No Git push or cloud deployment has been performed; awaiting explicit approval.
