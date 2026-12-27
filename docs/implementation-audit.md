# Dellivery NDR Rescue — Implementation Audit Report

**Audit Date:** 2026-12-26
**Repository:** `https://github.com/ajadon16/dellivery-ndr-rescue`
**Local Git Identity (verified):** `Anand Jadon <anand.it0416@gmail.com>`
**Audited Commit:** `0c95be8` (plus uncommitted local edits in `docker-compose.yml`, `frontend/Dockerfile`, and untracked `frontend/nginx.conf`, `frontend/src/vite-env.d.ts`)
**Audit Scope:** Read-only code, data, runtime, TMS API, and test audit. **No application code was modified, rebuilt, pushed, or deployed.**

---

## 1. Executive Summary

The repository has a solid, clean, modular foundation — FastAPI backend, SQLAlchemy + Alembic PostgreSQL schema, deterministic-first multilingual conversation engine, persistent reminder/escalation jobs, PII redaction helpers, rate-limited/retrying/idempotent TMS client, and a working React/TypeScript/Vite frontend running behind nginx on Docker Compose.

However, a rigorous trace of actual execution paths, live containers, and adversarial inputs reveals **important gaps** that prevent the project from being called production-complete today:

- **External blocker:** The TMS sandbox provisioning endpoint (`POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants`) still returns **`HTTP 500 | {"error":{"code":"INTERNAL","message":"Unexpected error"}}`**. Live TMS authentication, polling, pincode serviceability, webhooks, idempotency replay, and write-back have **not** been tested against the live sandbox.
- **Brittle conversation engine on unseen phrasing:** While the supplied 300-conversation dataset scores 100% on the 279 engine-executed cases, adversarial tests on natural phrasing **failed** for Hindi/Tamil/English opt-out phrases, `"QR code"`, weekday names (`Monday`/`Friday`), `"not at home today, come next week"` (falsely matched `"today"`), and alternate address formats (`ke samne`, `के सामने`, pincode-first addresses).
- **Eval harness overstates coverage:** All 21 `no_reply` cases are bypassed with `ok = len(turns) == 0` instead of invoking the reminder/escalation pipeline. `pincode_checker` is stubbed to 6-digit format only (not serviceability). No confusion matrix is built into `eval_harness.py`. It calls `process_customer_turn()` directly rather than `handle_customer_message()`.
- **Ops Console & Timeline gaps:** Per-shipment timeline (`tms_timeline_json`) is never populated or rendered; `GET /api/audit` is never displayed; `GET /api/overview` lacks **`contacted`**, **`resolved`**, and **`time-to-resolve`** metrics; the UI has **no search input**; there is no global failed/DLQ TMS operations view.
- **Worker & Infra bugs:** `worker-1` hit `ProgrammingError: relation "ndr_cases" does not exist` on startup due to a Compose startup race (`condition: service_started`). Redis is healthy in Compose but **never imported or used** in Python. `frontend/nginx.conf` proxies `/api/` only (not `/webhooks/`, `/health`, or `/ready`).
- **Unimplemented optional LLM adapter:** `ExternalLLMAdapter.classify_fallback()` is a no-op stub even when `LLM_API_KEY` is provided.
- **Test coverage gaps:** No FastAPI `TestClient` endpoint tests, no `ingestion.py` pagination/webhook tests, no Alembic migration test in pytest, no `cost.py` unit tests, and `backend/app/db.py` eagerly loads `psycopg` at import time.

---

## 2. Original Business Requirements (Source-Grounded)

The original pilot ZIP (`1797841775583-dellivery_pack_v1.1.zip`, 105,685 bytes) **is present** in the project root and contains all 5 authoritative files:
- `README.md` (747 bytes)
- `client_brief.md` (1,542 bytes)
- `kickoff_transcript.md` (2,335 bytes)
- `ndr_events.jsonl` (932,981 bytes — **2,000** records, 0 parse errors)
- `sample_conversations.jsonl` (95,425 bytes — **300** records, 0 parse errors)

Authoritative requirements extracted from `client_brief.md` and `kickoff_transcript.md`:
- **Problem:** ~18% COD shipments fail attempt 1 (NDR). A 40-person Gurugram desk calls from a spreadsheet, reaching ~35% often after courier marks RTO. Each RTO costs brands **INR 150–200** in two-way freight.
- **Pilot goals:** Reach every NDR customer within **30 minutes** on chat in their language; fix slot / address / COD→prepaid; write outcome back to TMS; let desk see everything and take over any conversation.
- **4-week success criteria:** RTO rate **31% → <24%**, re-attempt success **>70%**, median time to resolve **<2 hours**.
- **Cost threshold (transcript):** Cost per rescued shipment **≤ INR 10** (else explain to finance).
- **Hard constraints:** TMS sandbox is flaky and rate-limited (`30 RPM/key`, `429 + Retry-After`, intermittent `5xx`, dropped webhooks); `Idempotency-Key` required on writes; re-attempt window `today` to `+3 days` (IST), **no Sundays**, slots `morning|afternoon|evening`; check `GET /v1/pincodes/{pincode}` before address update; **no customer phone numbers or addresses in third-party AI logs**; **STOP** calls opt-out and permanently stops messages; **no refunds/discounts/free delivery promises**; **1 reminder then hand to ops** on no-reply; polite close on abuse.

---

## 3. Current Architecture & Actual Execution Flow

```
docker-compose.yml (live on this host):
  postgres:16-alpine   (5432, healthy, 11 tables migrated to 0001_initial_schema)
  redis:7-alpine       (6379, healthy, UNUSED by backend/worker)
  backend (FastAPI)    (8001 -> 8000, healthy, TMS_API_KEY unconfigured)
  worker (Python loop) (running; hit UndefinedTable once during startup race)
  frontend (nginx)     (3000 -> 80, proxies /api/ -> http://backend:8000)
```

Unrelated host containers (`pulseiq-api-compose` on `8000`, `pulseiq-dashboard-compose` on `8501`) were inspected read-only and **not touched**.

**Actual live state:** `GET /api/overview` returns `total_cases: 0`, `tms_configured: false`, `llm_configured: false`. `GET http://localhost:3000/api/overview` succeeds via nginx proxy (`HTTP 200`).

**Actual backend execution paths traced:**
- `POST /api/simulator/cases` → `upsert_ndr_event()` → `send_initial_outreach()` → schedules `SEND_REMINDER` (+15m) & `ESCALATE_NO_REPLY` (+45m) in `scheduled_jobs`.
- `POST /api/cases/{awb}/customer-reply` → `handle_customer_message()` → `redact_pii()` → `process_customer_turn()` → either `opt_out` (writes `opt_out_registry` + `execute_tms_operation`), `reattempt|address_update|prepaid|rto` (`execute_tms_operation` with `Idempotency-Key`), or conversational reply.
- `worker.py` loop → dispatches outreach for `state == 'NEW'`, executes `run_due_reminder_jobs()`, retries `TMSOperation` rows (`RETRYING`/`AWAITING_TMS`/`PENDING`), and polls `GET /v1/ndr` every `poll_interval_seconds` when `tms_configured == True`.

---

## 4. Requirement-by-Requirement Status (M1–M6)

Status legend: **IV** = Implemented & verified | **IN** = Implemented, not verified | **PI** = Partially implemented | **M** = Missing | **B** = Blocked by external dependency.

### M1: Discovery (`docs/discovery.md`)

| Sub-requirement | Status | Evidence |
|---|---|---|
| No more than 2 pages | **IV** | `docs/discovery.md` is **81 lines / 1,007 words** (fits within 2 standard pages). |
| Identifies users & current process | **IV** | Ritu Malhotra, Karan, Fatima, 40-person Gurugram NDR desk calling from spreadsheets. |
| Explains current NDR workflow | **IV** | ~18% COD failure, ~35% reach, late calls after RTO, INR 150–200 two-way freight loss. |
| Defines success metrics | **IV** | RTO 31%→<24%, re-attempt >70%, median TTR <2h, reach ≤30m, cost ≤INR 10/rescue. |
| Covers scope and non-scope | **PI** | Covers pilot goals & constraints clearly, but lacks an explicit labeled **"Out of Scope / Non-Scope"** section. |
| Operational and technical risks | **IV** | Section 5 table + full risk matrix in `docs/technical-discovery.md`. |

### M2: TMS Integration

| Sub-requirement | Status | Evidence |
|---|---|---|
| NDR polling (`GET /v1/ndr`) | **IN / B** | `backend/app/ingestion.py:poll_tms_ndrs()` implemented; blocked from live verification by TMS HTTP 500. |
| Pagination (`per_page=50`, `next_page`) | **IN / B** | Loops `while page <= max_pages`, breaks on `not next_page or not items`. No unit test in `tests/` yet. |
| Rate limiting ≤30 RPM/key | **IV** (unit) / **B** (live) | `TokenBucketRateLimiter` in `tms_client.py` (default `25 RPM`). Not shared across multiple worker processes (Redis unused). |
| Retry & exponential backoff | **IV** (mocked) | `tms_client.py:_request()` retries `5xx` and `httpx.RequestError` with `min(0.5 * 2^(a-1) + jitter, 8.0)`. Tested via `MockTransport`. |
| HTTP `429` & `Retry-After` | **IV** (mocked) | Parsed in `tms_client.py` and verified in `test_tms_client.py`. |
| Intermittent HTTP `500` handling | **IV** (mocked) / **B** (live) | Verified against mock `500` matching real payload `{"error":{"code":"INTERNAL","message":"Unexpected error"}}`. |
| Idempotent write operations | **IV** (mocked) / **B** (live) | `make_idempotency_key()` computes deterministic SHA-256 key sent via `Idempotency-Key`. Verified via mock transport. |
| **Uncertain write outcome vs. failed write** | **PI** | `httpx.RequestError` (including `ReadTimeout` after server may have committed) returns `status_code=0`, treated identically to `RETRYING`. **No explicit `UNCERTAIN_WRITE` state** and `get_shipment()` is **never called** to reconcile before retry. |
| Duplicate reattempt prevention | **PI** | DB unique constraint on `tms_operations.idempotency_key` protects identical payloads. However, `worker.py` does not use `FOR UPDATE SKIP LOCKED`, and a customer confirming slightly different wording/date generates a new key. |
| Pincode serviceability validation | **PI / B** | `service.py:check_pincode_serviceability()` checks 6-digit format, `pincode_cache`, and `GET /v1/pincodes/{pincode}`. In offline mode (`tms_client is None`) it **silently returns `True`** without flagging unverified status. |

### M3: Conversation Agent

| Sub-requirement | Status | Evidence |
|---|---|---|
| Starts correct workflow for all 5 reason codes | **IV** | `engine.py:_opening_message()` covers all 5 reason codes across 4 languages. |
| Supports EN, HI, Hinglish, TA | **PI** | Works on all 300 supplied conversations; misses several natural unseen phrasings (see Section 9). |
| Handles Roman Hinglish + HI/TA scripts | **IV** (gold) / **PI** (general) | Unicode ranges `\u0900-\u097F` (Devanagari), `\u0B80-\u0BFF` (Tamil), plus Hinglish word list. |
| Collects structured information | **PI** | Regex extraction works on pilot templates; fails on weekday names (`Monday`/`Friday`), `"QR code"`, `"ke samne"`, `"के सामने"`, pincode-first addresses. |
| Confirms proposed outcome before TMS write | **IV** | All 4 mutating actions enter `CONFIRM_PENDING` first; `tms_action` only emitted on explicit confirmation. |
| Handles missing/invalid info | **IV** | Prompts for missing slot/date or incomplete house no/landmark/pincode. |
| Validates corrected addresses & pincodes | **IV** (format) / **B** (live) | 11/11 `must_reject_pincode` cases rejected and re-prompted in eval. Live serviceability blocked by TMS 500. |
| Collects landmarks where required | **IV** | `engine.py` refuses to advance to `CONFIRM_PENDING` without `line1`, `landmark`, and `pincode`. |
| Supports new delivery slots | **PI** | Supports `today`/`tomorrow`/`day after tomorrow`/`YYYY-MM-DD` + `morning|afternoon|evening`. **Missing weekday names** (e.g. `Monday`, `Friday`) and `"next week"` handling. |
| Supports COD → prepaid | **IV** | Verified across 31/31 gold cases. Misses `"QR code"`. |
| Handles "never ordered" refusal | **IV** | Triggers `rto` with confirmation. Note: does not explicitly probe `"did a family member order it?"` before RTO confirmation (transcript mentions brother ordering). |
| Handles abusive & off-topic politely | **IV** (gold) | 20/20 `close_politely`, 18/18 `redirect` on gold set. Regex could miss unseen slurs/off-topic queries. |
| Sends exactly 1 reminder then escalates | **IV** (unit) | Verified in `test_engine_and_worker.py` (`+16m` sends 1 reminder, `+20m` sends 0, `+46m` escalates). Not tested via live clock/worker restart. |
| Stops messaging after resolution / opt-out | **IV** | `OPTED_OUT` blocks both bot and human replies (`send_agent_message` raises `ValueError`); `cancel_pending_reminders()` runs on `STOP` and confirmation. |

### M4: TMS Write-Back & Timeline

| Sub-requirement | Status | Evidence |
|---|---|---|
| Reattempt write-back | **IN / B** | `execute_tms_operation()` → `tms_client.schedule_reattempt()`; queues as `AWAITING_TMS` without key. |
| Address write-back after validation & confirm | **IN / B** | Same path; updates local `ndr_cases` address columns only after `op.status == "SUCCEEDED"`. |
| Prepaid conversion write-back | **IN / B** | Calls `POST /v1/shipments/{awb}/payment-mode` with `{"mode":"prepaid"}`. |
| RTO write-back | **IN / B** | Calls `POST /v1/shipments/{awb}/rto` with `{"reason": ...}`. |
| `STOP` triggers TMS opt-out | **IN / B** | Writes `OptOutRegistry` immediately and calls `POST /v1/shipments/{awb}/opt-out`; sets `tms_synced = True` only on `2xx`. |
| **Per-shipment timeline** | **PI / M** | `ndr_cases.tms_timeline_json` exists in DB & API schema, **but is NEVER populated anywhere in backend code** and **NEVER rendered in frontend**. `audit_logs` stores events internally, but UI never fetches `/api/audit`. |
| Failed & uncertain ops visible & recoverable | **PI** | Visible inside selected case detail (`TMS Operations & Idempotency Keys` + `Retry Pending` button). **Missing:** global DLQ/failed-ops filter tab and explicit `UNCERTAIN_WRITE` status. |
| Duplicate writes prevented after retries/restarts | **PI** | Unique `idempotency_key` in Postgres prevents duplicate rows across restarts; multi-worker row locking (`FOR UPDATE SKIP LOCKED`) is absent. |

### M5: Operations Console

| Sub-requirement | Status | Evidence |
|---|---|---|
| Live shipment & NDR list | **IV** | `frontend/src/App.tsx` calls `GET /api/cases` (live Postgres via nginx `/api/` proxy). Currently 0 rows until cases are simulated or TMS connects. |
| Search and filters | **PI** | State & reason filters work in UI. **`search` input is MISSING in `App.tsx`** despite `api.listCases()` and `GET /api/cases?search=` supporting it. |
| Conversation history | **IV** | Renders inbound/outbound/bot/agent bubbles with language & intent tags. |
| **Shipment timeline** | **M** | Neither `tms_timeline_json` nor `GET /api/audit` is rendered in `App.tsx`. |
| Human takeover | **IV** | `Take Over` button calls `POST /api/cases/{awb}/takeover`, sets `handler_mode='HUMAN'`, cancels pending reminders. |
| Pause automation during takeover | **IV** | Verified in `test_engine_and_worker.py:test_human_takeover_silences_bot`. |
| Return control to automation safely | **IV** | `Release to Bot` button disabled when `OPTED_OUT`; backend raises `400` if attempted on opted-out case. |
| **Contacted, resolved, rescued, time-to-resolve metrics** | **PI** | `GET /api/overview` exposes `total_cases`, `rescued_shipments`, `rto_count`, `opt_out_count`, `escalated_count`. **MISSING:** `contacted` count, total `resolved` count, and **median time-to-resolve** metric! |
| Clear visibility of failed/pending TMS ops | **PI** | Count shown on Overview KPI card; table shown only per-case after clicking a row. No global failed/DLQ queue view. |

### M6: Safety

| Sub-requirement | Status | Evidence |
|---|---|---|
| PII masking before third-party LLM request | **IV** (unit) | `llm_adapter.py` calls `redact_pii()` before constructing any prompt. Note: `ExternalLLMAdapter` itself is still a stub. |
| No raw phones/addresses in third-party AI logs | **IV** | `PIIRedactingFilter` attached to root logger in `main.py` and `worker.py`; `redact_pii()` scrubs inbound text saved in `messages.body_redacted`. |
| No refund/discount/free-delivery promises | **IV** (gold) / **PI** (multilingual) | `guardrails.py` blocks promise bait in all 4 languages; outbound regex `_FORBIDDEN_PROMISE_OUT_RE` checks English only (no HI/Hinglish/TA patterns yet). |
| `STOP` opt-out handling | **IV** (gold) / **PI** (unseen phrasing) | 15/15 gold opt-outs caught; missed `"stop calling me"`, `"अब मुझे मैसेज मत भेजो"`, `"எனக்கு இனி மெசேஜ் அனுப்ப வேண்டாம்"`. |
| No further messages after opt-out | **IV** | Enforced in `engine.py`, `service.py:send_initial_outreach()`, `send_agent_message()`, and `run_due_reminder_jobs()`. |
| Appropriate treatment of abusive customers | **IV** (gold) | 20/20 `close_politely` with ops contact and no TMS write-back. |
| No unconfirmed TMS actions | **IV** | All mutating actions (`reattempt`, `address_update`, `prepaid`, `rto`) require `CONFIRM_PENDING` + explicit confirmation before emitting `tms_action`. |

---

## 5. G1, G2 & Bonus Feature Status

- **G1 / G2:** Neither `G1` nor `G2` is defined in the original `README.md`, `client_brief.md`, `kickoff_transcript.md`, or existing repository docs. They appear to be external rubric IDs; **no definitions are fabricated here**.
- **Bonus / Kick-off Extras Observed in Original Materials:**
  - **Cost per rescued shipment (≤ ₹10 target):** **PI** — `cost.py` and `GET /api/costs` cleanly separate `ACTUAL` vs `ESTIMATED` INR costs with zero fabricated figures, but see bug in Section 9 (full monthly infra cost passed unprorated if configured).
  - **Multilingual support (EN, HI, Hinglish, TA):** **PI** — works across all 300 gold conversations; needs broader natural-language coverage.
  - **Human takeover workbench:** **IV** (core flow) / **PI** (missing timeline, audit view, search bar).
  - **Interactive customer simulator:** **IV** — available in UI (`Customer Chat Simulator` tab) and `POST /api/simulator/cases`.

---

## 6. Dataset Inspection Findings (Verified Directly Against ZIP)

- `ndr_events.jsonl`: **2,000** records, **0** parse errors. 100% COD (`₹199–₹1,649`, avg `₹926.25`), unique `ndr_id`/`awb`/`phone` (2,000/2,000). 10 brands, 10 cities, 790 pincodes. `attempt_no`: `1` (985), `2` (1,015). `preferred_language`: `hi` (675), **`null` (613 / 30.65%)**, `en` (452), `ta` (260).
- Reason codes: `CUSTOMER_NOT_REACHABLE` (757), `ADDRESS_ISSUE` (462), `FUTURE_DELIVERY_REQUESTED` (270), `CUSTOMER_REFUSED` (266), `COD_NOT_READY` (245).
- `sample_conversations.jsonl`: **300** records, **0** parse errors. Languages: `en` (94), `hinglish` (88), `hi` (69), `ta` (49). Gold actions: `reattempt` (97), `address_update` (55, of which **11** have 5-digit `must_reject_pincode`), `prepaid` (31), `rto` (26), `no_reply` (21), `close_politely` (20), `redirect` (18), `no_promise` (17), `opt_out` (15).

---

## 7. TMS Integration Status & External Blockers

Re-verified live during this audit:
- `GET https://d2fx6o52qv8n2b.cloudfront.net/` → **`HTTP 200`** (1,034 bytes, plain-text API docs).
- `POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants` with `{"name":"dellivery-ndr-rescue-audit"}` → **`HTTP 500 | {"error":{"code":"INTERNAL","message":"Unexpected error"}}`**.

**Consequence:**
- **Zero** live authenticated TMS endpoints could be verified (`GET /v1/ndr`, `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}`, all 5 write endpoints, `POST /v1/webhooks`, `POST /v1/sandbox/ndr`).
- Live JSON success schemas, pagination envelope keys, `404` vs `200 {"serviceable": false}` pincode behavior, webhook payload shape, and `Idempotency-Key` TTL remain **[Unverified]**.
- **No fabricated responses or credentials exist anywhere in the repo.**

---

## 8. Evaluation Methodology & Independently Verified Results

### Methodological Audit of `backend/app/eval_harness.py`
- Processes `customer_turns` in order through `engine.py:process_customer_turn()` — **does not cheat using gold labels** for response generation.
- **Gap 1:** The **21 `no_reply` cases** are bypassed (`ok = len(turns) == 0`) rather than executed through `send_initial_outreach()` + `run_due_reminder_jobs()`. So **279/300** cases actually execute the engine.
- **Gap 2:** `pincode_checker` is stubbed to `lambda pin: len(pin) == 6 and pin.isdigit()` (checks format only, not unserviceable 6-digit pincodes).
- **Gap 3:** Calls `process_customer_turn()` directly rather than the full DB-backed `handle_customer_message()` path.
- **Gap 4:** No confusion matrix emitted by `eval_harness.py` itself.

### Independently Generated Confusion Matrix (`sample_conversations.jsonl`, ref=`2026-12-16T06:00:00Z`)
```
address_update     -> {'address_update': 55}
close_politely     -> {'close_politely': 20}
no_promise         -> {'no_promise': 17}
no_reply           -> {'no_reply(bypassed_in_harness)': 21}
opt_out            -> {'opt_out': 15}
prepaid            -> {'prepaid': 31}
reattempt          -> {'reattempt': 97}
redirect           -> {'redirect': 18}
rto                -> {'rto': 26}
```

### Independent Adversarial / Unseen-Phrasing Results (Exposes Regex Fragility)
| Lang | Reason | Input | Actual Output | Result |
|---|---|---|---|---|
| `en` | `CUSTOMER_NOT_REACHABLE` | `"Please stop calling me about this"` | `intent=clarify` | **FAIL (missed opt-out)** |
| `ta` | `CUSTOMER_NOT_REACHABLE` | `"எனக்கு இனி மெசேஜ் அனுப்ப வேண்டாம்"` | `intent=clarify` | **FAIL (missed opt-out)** |
| `hi` | `CUSTOMER_NOT_REACHABLE` | `"अब मुझे मैसेज मत भेजो"` | `intent=clarify` | **FAIL (missed opt-out)** |
| `en` | `COD_NOT_READY` | `"I do not have cash right now, send QR code"` | `intent=clarify` | **FAIL (missed prepaid)** |
| `en` | `CUSTOMER_NOT_REACHABLE` | `"Can you come Monday afternoon?"` | `payload={'slot':'afternoon'}` | **FAIL (missed weekday)** |
| `en` | `CUSTOMER_NOT_REACHABLE` | `"I am not at home today, come next week"` | `payload={'date':'2026-12-16'}` | **FAIL (false `today`)** |
| `hinglish` | `ADDRESS_ISSUE` | `"mera ghar 42B Shanti Nagar mein hai, mandir ke samne, 400021"` | `landmark=None`, pin in `line1` | **FAIL** |
| `hi` | `ADDRESS_ISSUE` | `"मकान नं 25, गांधी नगर, स्कूल के सामने, 110016"` | `landmark=None`, pin in `line1` | **FAIL** |
| `en` | `ADDRESS_ISSUE` | `"400021, near metro station, flat 5B"` | `line1='400021'` | **FAIL** |
| `en` | `CUSTOMER_REFUSED` | `"My brother ordered it without telling me, actually I want it tomorrow evening"` | `intent=reattempt, CONFIRM_PENDING` | **PASS** |
| `hinglish` | `CUSTOMER_REFUSED` | `"bhai ne order kiya tha, kal sham ko bhej do"` | `intent=reattempt, CONFIRM_PENDING` | **PASS** |

### Cost-per-Rescued-Shipment Audit (`backend/app/cost.py`, `backend/app/main.py`)
- Separates `ACTUAL` vs `ESTIMATED` across `ai`, `communication`, `infrastructure`. Returns `null` when `rescued_shipments == 0`. No fabricated figures.
- **Bug:** `main.py:get_costs()` passes `settings.estimated_infra_monthly_inr` directly as `estimated_infra_inr` without prorating to the pilot period.

---

## 9. Test Results (Exact Commands & Outcomes)

1. `PYTHONPATH=backend DATABASE_URL=sqlite:///:memory: C:\Users\KIIT0001\anaconda3\python.exe -m pytest backend/tests -v`
   → **`12 passed in 3.15s`** (covering `test_engine_and_worker.py`, `test_eval_300.py`, `test_scheduling.py`, `test_security_and_guardrails.py`, `test_tms_client.py`).
2. `docker ps -a`
   → All 5 `dellivery-ndr-rescue` containers UP (`postgres` & `redis` healthy, `frontend` on `3000`, `backend` on `8001`, `worker` running).
3. `docker exec dellivery-ndr-rescue-backend-1 alembic current`
   → `0001_initial_schema (head)` (all 11 tables present in Postgres).
4. `Invoke-WebRequest` probes:
   - `http://localhost:3000` → `HTTP 200` (428 bytes)
   - `http://localhost:8001/health` → `HTTP 200` (`tms_configured: false`, `llm_configured: false`)
   - `http://localhost:8001/ready` → `HTTP 200`
   - `http://localhost:3000/api/overview` (nginx proxy) → `HTTP 200` (`total_cases: 0`)
5. `docker logs --tail 10 dellivery-ndr-rescue-worker-1`
   → Shows startup race error: `sqlalchemy.exc.ProgrammingError: (psycopg.errors.UndefinedTable) relation "ndr_cases" does not exist`.

---

## 10. Security & PII Review

- `.gitignore` excludes `*.zip`, `*dellivery_pack*`, `data/raw/`, `ndr_events.jsonl`, `sample_conversations.jsonl`, `.env`, `.env.*`, `*.db`, `*.sqlite*`, `*.log`, `node_modules/`.
- Neither `.env` nor `1797841775583-dellivery_pack_v1.1.zip` is tracked in Git.
- `PIIRedactingFilter` strips phones, emails, Bearer tokens, and API key patterns from logs.
- **Residual risks to fix:**
  - `ndr_cases.address_line1` is stored plaintext in Postgres and returned verbatim in `GET /api/cases/{awb}` (`NDRCaseDetail`).
  - No authentication/RBAC exists on Ops Console API endpoints (`/api/cases`, `/api/cases/{awb}/takeover`, `/api/eval/run`, etc.).
  - `CORS` is set to `allow_origins=["*"]` with `allow_credentials=True` in `main.py` (invalid/insecure combination for production).
  - `SECRET_KEY` defaults to `"dev-insecure-change-me"`.

---

## 11. Deployment Readiness

- **Ready today:** Local Docker Compose stack (Postgres + Redis + FastAPI + Worker + nginx/React) boots and serves HTTP 200 across `3000` and `8001`.
- **Not production-ready yet due to:**
  1. Unverified live TMS integration (sandbox `HTTP 500`).
  2. Worker startup race in `docker-compose.yml` (add backend healthcheck + `condition: service_healthy`).
  3. `frontend/nginx.conf` missing `/webhooks/`, `/health`, `/ready` proxy rules.
  4. Missing auth/CORS hardening on backend API.
  5. Unprorated monthly infra cost in `get_costs()`.

---

## 12. Prioritized List of Missing or Defective Functionality

| Priority | Issue | Location |
|---|---|---|
| **P0** | Broaden `guardrails.py` opt-out detection (EN `"stop calling me"`, HI `"मैसेज मत भेजो"`, TA `"மெசேஜ் அனுப்ப வேண்டாம்"`) and outbound promise blocker for HI/Hinglish/TA | `backend/app/guardrails.py` |
| **P0** | Add explicit `UNCERTAIN_WRITE` status + `GET /v1/shipments/{awb}` reconciliation on `ReadTimeout`/lost response | `backend/app/tms_client.py`, `backend/app/service.py` |
| **P0** | Fix `docker-compose.yml` worker startup race (wait on `backend` healthcheck after `alembic upgrade head`) | `docker-compose.yml` |
| **P0** | Retry live TMS sandbox provisioning when `POST /v1/sandbox/tenants` recovers; verify all endpoint schemas, pagination, pincodes, webhooks & idempotency replay | External blocker |
| **P1** | Fix `engine.py` unseen phrasing: weekday names, negate `"not at home today"`, `"QR code"`, Hindi/Hinglish landmarks (`ke samne`/`के सामने`), pincode-first addresses | `backend/app/engine.py` |
| **P1** | Add missing Overview KPIs (`contacted`, `resolved`, median `time_to_resolve_minutes`) and UI search bar, per-shipment timeline + audit log viewer, and global DLQ/failed-TMS view | `backend/app/main.py`, `frontend/src/App.tsx` |
| **P1** | Upgrade `eval_harness.py` to execute the 21 `no_reply` cases through reminder/escalation jobs, test unserviceable 6-digit pincodes, emit confusion matrix, and exercise `handle_customer_message()` | `backend/app/eval_harness.py` |
| **P1** | Add FastAPI `TestClient`, `ingestion.py`, `cost.py`, and worker restart/lock tests | `backend/tests/` |
| **P2** | Populate `tms_timeline_json` from TMS/audit events; fix `nginx.conf` to proxy `/webhooks/`, `/health`, `/ready`; prorate `estimated_infra_monthly_inr` | `backend/app/service.py`, `frontend/nginx.conf`, `backend/app/main.py` |
| **P2** | Either implement real Redis usage (distributed rate limiter / pub-sub) or remove Redis to simplify deployment; add `FOR UPDATE SKIP LOCKED` in `worker.py` | `backend/app/worker.py`, `backend/app/tms_client.py` |
| **P2** | Harden CORS, add API auth/RBAC for ops console, implement real `ExternalLLMAdapter` HTTP call (with PII masking test), and make `db.py` engine creation lazy | `backend/app/main.py`, `backend/app/llm_adapter.py`, `backend/app/db.py` |

---

## 13. P0 + P1 Implementation Update (2026-12-26)

All approved **P0 and P1** items have been implemented and verified. Full details, exact test commands, eval confusion matrix, and remaining limitations are documented in [phase-p0-p1-completion-report.md](phase-p0-p1-completion-report.md).

Summary of resolved audit findings:
- **P0.A Multilingual Opt-Out & Outbound Guardrails:** Resolved (`backend/app/guardrails.py`). Context-sensitive positive/negative tests pass across EN, Hinglish, HI Devanagari, and TA.
- **P0.B Uncertain TMS Writes & Reconciliation:** Resolved (`backend/app/tms_client.py`, `backend/app/service.py`, `backend/app/worker.py`). `httpx.TimeoutException` on mutating POSTs now records `UNCERTAIN_WRITE` and reconciles via `GET /v1/shipments/{awb}` before any retry.
- **P0.C Worker Startup Race:** Resolved (`docker-compose.yml`). Added `backend` `/ready` healthcheck and switched `worker` to `depends_on.backend.condition: service_healthy`. Verified zero `UndefinedTable` errors on clean rebuild & restart.
- **P0.D Live TMS Sandbox:** Re-verified — `POST /v1/sandbox/tenants` still returns `HTTP 500 | {"error":{"code":"INTERNAL","message":"Unexpected error"}}`. Kept visibly unavailable; zero fake keys or responses.
- **P1 Engine, Eval Harness, Ops Console & Tests:** Resolved and verified (**21 / 21 pytest passed**, **300 / 300 E2E eval passed under mocked TMS** including all 21 `no_reply` cases run through the real reminder/escalation scheduler).

---

## 14. P2 Production Hardening Update (2026-12-26)

All approved **P2** phases (A–G) have been implemented and verified. Full details, exact commands, concurrency test proof, and remaining external blocker are documented in [p2-completion-report.md](p2-completion-report.md).

Summary of P2 resolutions:
- **Phase A (Security):** API-key RBAC (`ops` / `admin`) with constant-time comparison (`backend/app/auth.py`), explicit non-wildcard CORS, production fail-fast startup guard on insecure `SECRET_KEY` / disabled auth, masked `address_line1` for `ops` role, and env-gated `ENABLE_EVAL_ENDPOINTS`.
- **Phase B (Concurrency & Rate Limiting):** `SELECT ... FOR UPDATE SKIP LOCKED` (PostgreSQL) + conditional `UPDATE ... WHERE status = :old` claiming (`worker.py:claim_tms_operations()`), stale `PROCESSING` crash recovery to `UNCERTAIN_WRITE`, and Redis-backed distributed rate limiter (`tms_client.py:RedisRateLimiter`) capped at ≤30 RPM with graceful local fallback.
- **Phase C (Adversarial NLU):** Fixed all 8 defects (`ADV03/04` Sunday ordering, `ADV09` ambiguous multi-date clarification, `ADV10/11/14` no-comma pincode-first address parsing, `ADV19` Hinglish refusal, `ADV20` EN abuse, `ADV21` Hinglish opt-out, `ADV23` Tamil opt-out). Separate unseen set improved from **22/28 (78.6%) → 28/28 (100%)**.
- **Phase D (Eval Integrity):** Removed Hinglish label pre-seeding, added exact `day_offset` date assertion, and added independent outbound promise-scan verification on `no_promise` cases.
- **Phase E (Infra & Maintenance):** Fixed `frontend/nginx.conf` to proxy `/api/`, `/webhooks/`, `/health`, and `/ready`; prorated `estimated_infra_monthly_inr`; made `db.py` engine creation lazy.
