# Dellivery NDR Rescue — Independent Verification & Adversarial Audit

**Audit Date:** 2026-12-26
**Scope:** Read-only independent audit of the P0+P1 implementation prior to approving P2.
**Code / Config / Git Changes Made:** **None** (only this report file was created).
**TMS Live Integration Status:** **BLOCKED / UNVERIFIED** (`POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants` still returns `HTTP 500`).

---

## 1. Overall Assessment

The P0+P1 implementation is **substantially stronger** than the initial build: the worker startup race is fixed, uncertain writes (`ReadTimeout`) are properly separated from pre-connect failures (`ConnectError`), the 300-case evaluation executes through the real DB-backed `handle_customer_message()` path (including all 21 `no_reply` cases via the reminder scheduler), and the Operations Console is wired to real PostgreSQL records.

**However, it is NOT ready for production deployment yet.** This independent audit uncovered:
1. **Evaluation blind spots:** The 300/300 score is **honest as a regression check** (no cheating with gold labels for replies), **but** it uses an overly optimistic mock TMS, does not verify `day_offset` on `reattempt`, seeds `detected_language="hinglish"` upfront, and does not independently scan `no_promise` reply text.
2. **Unseen-phrasing failures (22 / 28 = 78.6%):** Natural phrasing outside the pilot templates still fails on Hinglish/Tamil opt-out, natural English anger, Hinglish `"order nahi dala"`, ambiguous two-option dates (`"kal subah ya parso shaam"`), no-comma pincode-first addresses, and Sunday-vs-window error ordering.
3. **Multi-worker race (`S8`):** `worker.py` has **no `FOR UPDATE SKIP LOCKED`**. Two concurrent workers sent **2 HTTP POSTs** for the same `RETRYING` operation (safe on TMS *only* if the server honors `Idempotency-Key`).
4. **Production-blocking security gaps:** Zero API authentication/RBAC, invalid `CORS` (`allow_origins=["*"]` + `allow_credentials=True`), default weak `SECRET_KEY`, plaintext `address_line1` in Postgres and `GET /api/cases/{awb}`, and `nginx.conf` returning SPA HTML for `/webhooks/tms` and `/health`.
5. **External blocker:** Live TMS sandbox provisioning remains `HTTP 500`.

---

## 2. Evaluation Integrity Findings (`backend/app/eval_harness.py`)

| Check | Verdict | Exact Code Evidence |
|---|---|---|
| Do gold labels influence agent decisions? | **NO (Clean)** | `handle_customer_message(db, case, turn, ...)` receives only `turn`, `case`, `settings`, `mock_tms`. Gold dict is read only *after* execution for assertions. |
| Exception / subtle label leak | **Minor caveat** | Lines `148–149`: `if lang == "hinglish": case.detected_language = "hinglish"` seeds Hinglish upfront from the dataset label. In real TMS events `preferred_language` is `null` or `hi`. |
| Are customer turns processed sequentially? | **YES** | Lines `187–191`: `for turn in turns: handle_customer_message(...); db.commit()`. |
| Is conversation state persisted between turns? | **YES** | Each turn commits to SQLite via SQLAlchemy `Session`; the next turn reads updated `case.state`, `pending_action`, `pending_payload`, and `detected_language`. |
| Is the real production action path used? | **YES** | Calls `upsert_ndr_event` → `send_initial_outreach` → `handle_customer_message` → `execute_tms_operation` (and `run_due_reminder_jobs` for all 21 `no_reply` cases at lines `153–169`). |
| Do TMS mocks always return success? | **YES (Gap)** | Lines `43–52`: Every `POST` unconditionally returns `HTTP 200 {"ok": True, "path": path}`. Never injects `500`, `429`, `ReadTimeout`, or unserviceable 6-digit pincodes. |
| Could invalid actions count as successful? | **Partial gap** | Lines `217–220`: For `reattempt`, checks `case.outcome == "reattempt"` and `slot == gold.get("slot")`, **but NEVER asserts `date == DEFAULT_REF_UTC + gold["day_offset"]`**! Lines `275–282`: `no_promise` checks `last_intent == "no_promise"` and `len(ops) == 0`, without independently scanning reply text for forbidden promises. |
| Are final TMS states tested (not just intent)? | **Mocked only** | Checks `TMSOperation.status == "SUCCEEDED"` and `len(writes) >= 1` (`line 213`), which verifies DB persistence and mock HTTP dispatch — **NOT** live TMS state. |

**Conclusion on 300/300 score:** Genuinely executed and reproducible for the pilot pack's phrasing under a happy-path mocked TMS, **NOT** proof of 100% real-world NLU accuracy or live TMS reliability.

---

## 3. Original 300-Case Evaluation Results (Mocked TMS)

- **Mode:** `mocked_deterministic_transport` (ref clock `2026-12-16T06:00:00Z`)
- **Result:** `300 / 300 (100.0%)` (`classification=100.0%`, `action_exec=100.0%`, `mocked_tms_write=100.0%`, `no_reply=21/21`, `opt_out=15/15`, `pincode_reject=11/11`, `no_promise=17/17`, `close_politely=20/20`)
- **By language:** `en` 94/94 | `hi` 69/69 | `hinglish` 88/88 | `ta` 49/49
- **By reason:** `ADDRESS_ISSUE` 70/70 | `COD_NOT_READY` 37/37 | `CUSTOMER_NOT_REACHABLE` 101/101 | `CUSTOMER_REFUSED` 45/45 | `FUTURE_DELIVERY_REQUESTED` 47/47

---

## 4. Separate Unseen-Phrasing Adversarial Evaluation

**Dataset:** 28 newly authored cases **not copied from `sample_conversations.jsonl`**, run directly against `engine.py:process_customer_turn()` (ref: Wed `2026-12-16T06:00:00Z`, unserviceable pincode set `{'999999'}`).

**Score: `22 / 28 passed (78.6%)` — 6 failures:**

| ID | Lang | Input | Expected | Actual | Root Cause |
|---|---|---|---|---|---|
| `ADV03` | `en` | `"Deliver it on Sunday evening please"` | `sunday_rejected` flag | `reattempt_date_rejected` (no `sunday_rejected`) | `scheduling.py` checks `target_date > max_date` (+3d) **before** `weekday() == 6`; from Wed, Sun (+4d) reports `beyond_window` instead of explaining Sunday is disallowed. |
| `ADV04` | `hinglish` | `"raviwar ko subah bhej dena"` | `sunday_rejected` flag | `reattempt_date_rejected` (no `sunday_rejected`) | Same ordering bug in `scheduling.py`. |
| `ADV19` | `hinglish` | `"maine ye order nahi dala tha, cancel kar do"` | `rto` (`CONFIRM_PENDING`) | `intent=clarify` | `_RTO_RE` matches `"cancel karo"` and `"order hi nahi"`, missing `"order nahi dala"` and `"cancel kar do"`. |
| `ADV20` | `en` | `"This is a scam! Rubbish service, leave me alone"` | `close_politely` | `intent=clarify` | `_ABUSE_RE` lacks `"scam"`, `"rubbish"`, `"leave me alone"`. |
| `ADV21` | `hinglish` | `"please mereko aur disturb mat karo, number hata do"` | `opt_out` | `intent=clarify` | `_STOP_RE` misses `"disturb mat karo"` / `"number hata do"`. |
| `ADV23` | `ta` | `"எனக்கு திரும்ப கால் பண்ண வேண்டாம்"` | `opt_out` | `intent=clarify` | `_STOP_RE` misses Tamil `"கால் பண்ண வேண்டாம்"` ("don't call me"). |

**Additional qualitative defects observed on passed-by-check cases:**
- `ADV09` (`"kal subah ya parso shaam dekh lo"`): Silently mixed **`parso` (2026-12-18)** with **`subah` (`morning`)** and moved to `CONFIRM_PENDING` instead of asking the customer to pick **one** option!
- `ADV14` (`"560038 near Apollo Hospital 22 Green Street"`, no commas): Put `"near Apollo Hospital 22 Green Street"` into `line1` and `"Apollo Hospital 22 Green Street"` into `landmark`.
- `ADV10` (`"New address is 14B Lake View, opposite Axis Bank, 560038"`): Kept `"New address is "` inside `line1`.
- `ADV11` (`"Only pincode 560038 changed, rest is same"`): Correctly stayed in `address_details_needed`, but put `"Only changed, rest is same"` into `line1`.

---

## 5. TMS Write-Reliability Results (8 Scenarios — Mocked Transport)

All 8 scenarios were executed against `TMSClient`, `execute_tms_operation()`, and `reconcile_uncertain_operation()` using `httpx.MockTransport` and in-memory SQLite. *(Mocked transport only — live TMS remains blocked.)*

| # | Scenario | Observed Result | Duplicate Risk |
|---|---|---|---|
| **S1** | POST succeeds (`200 OK`) | `op=SUCCEEDED`, `case=RESOLVED`, `posts=1` | **None** |
| **S2** | POST succeeds server-side, response lost (`ReadTimeout`) | `op=UNCERTAIN_WRITE`, `posts=1` (did **NOT** blindly retry) | **None** |
| **S3** | POST fails before reaching server (`ConnectError`) | `op=RETRYING`, `posts=3` (`not_uncertain=True`) | **None** |
| **S4** | GET reconciliation confirms operation succeeded | `action=confirmed_succeeded`, `op=SUCCEEDED`, `case=RESOLVED`, `total_posts=1` | **None** |
| **S5** | GET reconciliation confirms operation did not commit | `action=safe_to_retry`, `op=RETRYING`, `total_posts=1` | **None** |
| **S6** | GET reconciliation inconclusive (empty `200 {}`) | `action=inconclusive`, `op=UNCERTAIN_WRITE` (stays uncertain) | **None** |
| **S7** | Worker restarts while op is `UNCERTAIN_WRITE` | Persisted `UNCERTAIN_WRITE` reloaded in fresh DB session with **identical `idempotency_key`** | **None** |
| **S8** | Two workers attempt to process same `RETRYING` op | `has_skip_locked=False` → **`http_posts_sent=2`** (same `idempotency_key` sent on both) | **Relies solely on TMS idempotency** |

---

## 6. Security & Safety Findings

| Area | Status | Evidence & Gap |
|---|---|---|
| PII redaction in logs | **Good** | `PIIRedactingFilter` strips phones, emails, Bearer tokens, and API key patterns (`security.py:67–79`), attached in `main.py:54` and `worker.py:98`. |
| PII sent to external LLM | **Good (stub)** | `llm_adapter.py:76` calls `redact_pii()` before any prompt construction. `ExternalLLMAdapter` is currently a no-op stub. |
| **API authentication & authorization** | **BLOCKER** | Zero auth on `/api/cases`, `/api/cases/{awb}/takeover`, `/api/cases/{awb}/agent-message`, `/api/tms/poll`, `/api/tms/operations/{id}/reconcile`, `/api/eval/run`. Anyone with network access can read cases, take over threads, or trigger TMS actions. |
| **CORS configuration** | **BLOCKER** | `main.py:85–91`: `allow_origins=["*"]` combined with `allow_credentials=True` (unsafe / browser-spec invalid for credentialed requests). |
| **Secret management** | **Warning** | `config.py:17`: `secret_key` defaults to `"dev-insecure-change-me"`. `.env` and pilot ZIP are properly gitignored and untracked. |
| **Plaintext address PII at rest & API** | **Warning** | `ndr_cases.address_line1` is stored plaintext in Postgres and returned verbatim in `GET /api/cases/{awb}` (`NDRCaseDetail`). |
| Customer opt-out persistence | **Good** | `OptOutRegistry` keyed by salted SHA-256 `phone_hash` blocks automated outreach, reminders, and human agent replies (`403`). |
| Human takeover permissions | **Partial** | Works cleanly functionally, but `agent_name` is an unauthenticated free-text string supplied by the client. |
| Error responses | **Good** | Global FastAPI handler does not intentionally echo secrets; `TMSClient` returns sanitized `error_code` / `error_message`. |

---

## 7. Live Application & Frontend Functional Findings

Verified against live running containers (`http://localhost:3000` and `http://localhost:8001`):
- `GET http://localhost:8001/health` → **HTTP 200** (`tms_configured: false`, `llm_configured: false`).
- `GET http://localhost:8001/api/overview` → **HTTP 200** (real persisted Postgres metrics: `total_cases: 0`, `contacted_count: 0`, `resolved_count: 0`, `rescued_pct: 0.0`, `median_time_to_resolve_minutes: null`).
- **Nginx reverse-proxy bug verified live:**
  - `GET http://localhost:3000/webhooks/tms` → **HTTP 200** (returned **SPA `index.html`** fallback instead of proxying to FastAPI!).
  - `GET http://localhost:3000/health` → **HTTP 200** (returned `<!doctype html>...` **SPA HTML** instead of FastAPI JSON!).
  - Only `/api/` is proxied in `frontend/nginx.conf`.
- **Dashboard & UI:** Zero static/fabricated numbers. Search, state/reason/outcome filters, chat history, event timeline (`tms_timeline_json`), takeover/release buttons, TMS Ops tab, Audit Log tab, Cost Ledger, and Eval tab are all wired to live backend endpoints.
- **Note on `eval` tab button in Docker:** `POST /api/eval/run` looks for `data/raw/sample_conversations.jsonl` inside the container, which is not mounted by default (intentional so raw pilot PII is never baked into the Docker image); clicking it returns `404` with a clear message unless mounted.

---

## 8. Production-Blocking Defects

1. **External blocker:** TMS sandbox `POST /v1/sandbox/tenants` still returns `HTTP 500` — zero live authenticated endpoints verified.
2. **No API authentication / RBAC** on ops console & mutation endpoints (`main.py`).
3. **Insecure CORS** (`allow_origins=["*"]` + `allow_credentials=True` in `main.py:85–91`).
4. **Nginx missing `/webhooks/`, `/health`, `/ready` proxy rules** (`frontend/nginx.conf` returns SPA HTML for those paths).
5. **No `FOR UPDATE SKIP LOCKED` in `worker.py`** (`S8` sent 2 concurrent POSTs for the same `RETRYING` op).
6. **Unseen-phrasing safety misses** (`ADV21` Hinglish opt-out, `ADV23` Tamil opt-out, `ADV19` Hinglish refusal, `ADV20` EN abuse, `ADV09` ambiguous two-date mix-up, `ADV03`/`ADV04` Sunday error reason order).

---

## 9. Recommended P2 Implementation Order

1. **Fix production-blocking security & ingress:** Add API-key/JWT auth + roles for ops endpoints, lock down CORS origins via env var, fail fast if `SECRET_KEY` is default in `APP_ENV=production`, and update `frontend/nginx.conf` to proxy `/webhooks/`, `/health`, and `/ready`.
2. **Harden concurrency & Redis usage:** Add `SELECT ... FOR UPDATE SKIP LOCKED` in `worker.py` (eliminate `S8` double-POST race) and wire Redis for distributed rate limiting (25 RPM across workers) — or remove unused Redis if single-worker.
3. **Fix adversarial NLU & eval harness gaps:** Add `sunday_not_allowed` priority check before `beyond_window` in `scheduling.py`, reject/clarify ambiguous multi-date messages (`ADV09`), add missing Hinglish/Tamil opt-out/refusal/abuse patterns (`ADV19–23`), tighten no-comma address parsing (`ADV14`), assert exact `date` in `eval_harness.py`, stop pre-seeding `detected_language="hinglish"` in eval, and add an independent forbidden-promise scan on reply text.
4. **Prorate infra cost & lazy DB engine:** Prorate `estimated_infra_monthly_inr` in `main.py:get_costs()` and make `db.py` engine creation lazy.
5. **Implement real optional `ExternalLLMAdapter` call** (strictly after `redact_pii()`, with mocked HTTP test verifying zero raw PII leaves the process).
6. **Re-probe & verify live TMS sandbox** as soon as `POST /v1/sandbox/tenants` stops returning `HTTP 500`, including live `Idempotency-Key` replay verification.

---

## 10. Post-P2 Resolution Status (2026-12-26)

All code-level findings in this report (RBAC/auth, explicit CORS, production `SECRET_KEY` guard, `nginx.conf` `/webhooks/` + `/health` + `/ready` proxy rules, `FOR UPDATE SKIP LOCKED` + atomic claiming, Redis distributed rate limiter, `S8` double-POST race, `ADV03/04/09/10/11/14/19/20/21/23`, eval `day_offset` + no Hinglish pre-seeding + outbound promise scan, prorated infra cost, and lazy `db.py` engine) have been implemented and verified in [p2-completion-report.md](p2-completion-report.md).

The **sole remaining external blocker** is upstream TMS sandbox provisioning (`POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants` returning `HTTP 500`).
