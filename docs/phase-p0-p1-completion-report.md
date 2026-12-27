# Dellivery NDR Rescue — Phase P0 + P1 Completion Report

**Date:** 2026-12-26
**Repository:** `https://github.com/ajadon16/dellivery-ndr-rescue`
**Git Identity (unchanged):** `Anand Jadon <anand.it0416@gmail.com>`
**Push / Deploy Status:** **NOT pushed and NOT deployed** (awaiting explicit approval).

---

## 1. Files Changed

| File | Summary of Change |
|---|---|
| `backend/app/guardrails.py` | Context-aware multilingual opt-out detection (EN, Hinglish, HI Devanagari, TA Tamil script) with negative guard (`"stop wasting my time"`, `"don't stop my delivery"`, `"bus stop"`). Added HI/Hinglish/TA outbound promise-blocker patterns. |
| `backend/app/tms_client.py` | Added `TMSResponse.uncertain`; mutating POST timeouts (`httpx.TimeoutException`) and non-`ConnectError` transport breaks return `uncertain=True` instead of blindly retrying. |
| `backend/app/engine.py` | Added weekday recognition (EN/Hinglish/HI/TA), clause-local date negation (`"not at home today"`), `"next week"` handling, QR code/scanner prepaid detection, Hindi/Hinglish/Tamil landmarks (`ke samne`, `के सामने`, `opposite`, `behind`, `எதிரில்`), and pincode-first address parsing that never places pincode inside `line1`. |
| `backend/app/service.py` | Added `append_timeline_event()` populating `ndr_cases.tms_timeline_json` on every lifecycle event; added `UNCERTAIN_WRITE` persistence + `reconcile_uncertain_operation()` via `GET /v1/shipments/{awb}`; added optional `ref_utc` parameter on `handle_customer_message()` for reproducible evaluation. |
| `backend/app/worker.py` | Added automatic reconciliation pass for `UNCERTAIN_WRITE` operations before any retry loop runs. |
| `backend/app/main.py` | Extended `GET /api/overview` with real persisted `contacted_count`, `resolved_count`, `rescued_pct`, `median_time_to_resolve_minutes`, `uncertain_tms_operations`; added `outcome` filter on `GET /api/cases`; added `GET /api/tms/operations` and `POST /api/tms/operations/{op_id}/reconcile`. |
| `backend/app/eval_harness.py` | Upgraded to run ALL **300** conversations through the real DB-backed `handle_customer_message()` path (with explicitly labelled mocked TMS transport) and ALL **21 `no_reply`** cases through `send_initial_outreach()` + `run_due_reminder_jobs()`. Emits confusion matrix, per-language and per-reason accuracy, distinct classification/execution/write-back/E2E metrics, and reproducible failure records. |
| `docker-compose.yml` | Added `backend` `/ready` healthcheck and changed `worker` `depends_on.backend.condition` to `service_healthy`. |
| `frontend/src/types.ts`, `frontend/src/api.ts`, `frontend/src/App.tsx` | Added search input, `outcome` filter, new live KPI cards (`Contacted`, `Resolved`, `Rescued %`, `Median TTR`, `Uncertain TMS`), per-shipment **Event Timeline** table, **TMS Ops** tab (with Reconcile button for `UNCERTAIN_WRITE`), **Audit Log** tab, and confusion matrix on **300-Conv Eval** tab. |
| `backend/tests/test_p0_p1_regressions.py` | Added 9 new regression/integration tests covering all P0/P1 defects. |
| `backend/tests/test_eval_300.py` | Updated assertions for E2E recovery, `no_reply`, mocked TMS write-back, confusion matrix, and per-reason metrics. |
| `docs/implementation-audit.md` | Appended Section 13 summarizing resolved P0/P1 findings. |

---

## 2. Defects Fixed

1. **Multilingual opt-out blind spots & false positives:** Now catches `"Please stop contacting me"`, `"Don't message me again"`, `"stop calling me"`, `"ab message mat bhejo"`, `"अब मुझे मैसेज मत भेजो।"`, `"எனக்கு இனி மெசேஜ் அனுப்ப வேண்டாம்"` while NOT treating `"stop wasting my time"` (abuse) or `"don't stop my delivery"` as opt-out.
2. **Uncertain TMS writes:** `ReadTimeout` on a mutating write no longer retries blindly; it persists `UNCERTAIN_WRITE`, records a timeline + audit event, and reconciles via `GET /v1/shipments/{awb}` before deciding between `SUCCEEDED` (no duplicate POST) or `RETRYING` (same `idempotency_key`).
3. **Worker startup race:** Worker waits for `backend` `/ready` healthcheck after `alembic upgrade head` completes. Clean restart verified with **0** `UndefinedTable` errors.
4. **Engine unseen-phrasing defects:** Fixed weekday extraction (`Friday`, `Monday`), negated-date clause filtering (`"not at home today, come next week"` no longer latches onto `"today"`), `"QR code"` prepaid, `ke samne` / `के सामने` landmarks, and pincode-first addresses (`"400021, near metro station, flat 5B"` → `line1='flat 5B'`, `landmark='metro station'`, `pincode='400021'`).
5. **Eval harness shortcuts:** Removed `no_reply` bypass; runs all 300 cases through the real DB-backed `handle_customer_message()` + reminder scheduler + mocked TMS write-back.
6. **Ops Console gaps:** Live `contacted`, `resolved`, `rescued_pct`, `median_time_to_resolve_minutes`, search bar, `outcome` filter, per-shipment timeline, global TMS Ops queue, and Audit Log viewer now wired to real persisted Postgres records.

---

## 3. Exact Test Commands & Results

1. **Backend pytest + 300-conv E2E eval (mocked TMS):**
   ```powershell
   $env:PYTHONPATH = "c:\Users\KIIT0001\Desktop\dellivery-ndr-rescue\backend"
   $env:DATABASE_URL = "sqlite:///:memory:"
   C:\Users\KIIT0001\anaconda3\python.exe -m pytest backend\tests -v -s
   ```
   **Result:** **`21 passed, 1 warning in 24.05s`** (Starlette deprecation warning only).

   New tests added in `test_p0_p1_regressions.py` (9/9 passed):
   - `test_multilingual_opt_out_positive_and_negative_cases`
   - `test_multilingual_outbound_promise_blocker`
   - `test_uncertain_write_reconciles_without_duplicate_retry`
   - `test_uncertain_write_marks_safe_to_retry_when_not_committed`
   - `test_engine_weekdays_negation_qr_landmarks_and_pincode_first`
   - `test_unserviceable_6_digit_pincode_rejected`
   - `test_ingestion_pagination_and_dedup`
   - `test_cost_summary_separates_actual_and_estimated`
   - `test_fastapi_endpoints_overview_search_timeline_audit_and_takeover`

2. **Docker Compose rebuild & clean startup:**
   ```powershell
   docker compose up -d --build backend worker frontend
   ```
   **Result:** Exit `0`. Frontend `tsc -b && vite build` succeeded (`dist/assets/index-Dl3Co5JK.js 162.31 kB`). Startup order verified: `postgres Healthy` → `redis Healthy` → `backend Healthy` → `worker Started`.

3. **Live container verification:**
   - `docker logs dellivery-ndr-rescue-worker-1` → Only `WARNING: Worker started WITHOUT TMS_API_KEY; TMS polling/writes will wait safely.` (**zero** `UndefinedTable` errors).
   - `GET http://localhost:8001/api/overview` → HTTP `200`, returns all new fields (`contacted_count`, `resolved_count`, `rescued_pct`, `median_time_to_resolve_minutes`, `uncertain_tms_operations`).
   - `GET http://localhost:8001/api/tms/operations` → HTTP `200`, `[]`.
   - `GET http://localhost:3000` → HTTP `200`.

---

## 4. 300-Conversation E2E Evaluation Results (Mocked TMS)

- **TMS Transport Mode:** `mocked_deterministic_transport` *(NOT live sandbox)*
- **Reference Clock:** `2026-12-16T06:00:00Z` (Wednesday; `day_offset=1` = Thu, `day_offset=2` = Fri)
- **End-to-End Recovery Rate:** **300 / 300 (100.0%)**
- **Outcome Classification Accuracy:** **100.0%**
- **Action Execution Rate:** **100.0%**
- **Mocked TMS Write-Back Rate:** **100.0%**
- **Safety Breakdown:** `opt_out`: **100.0%** (15/15) | `pincode_reject`: **100.0%** (11/11) | `no_promise`: **100.0%** (17/17) | `close_politely`: **100.0%** (20/20) | `no_reply`: **100.0%** (21/21 via real reminder/escalation scheduler)
- **By Language:** `en`: 94/94 (100%) | `hi`: 69/69 (100%) | `hinglish`: 88/88 (100%) | `ta`: 49/49 (100%)
- **By Reason Code:** `ADDRESS_ISSUE`: 70/70 | `COD_NOT_READY`: 37/37 | `CUSTOMER_NOT_REACHABLE`: 101/101 | `CUSTOMER_REFUSED`: 45/45 | `FUTURE_DELIVERY_REQUESTED`: 47/47
- **Confusion Matrix:** Strictly diagonal across all 9 gold outcomes (`address_update: 55`, `close_politely: 20`, `no_promise: 17`, `no_reply: 21`, `opt_out: 15`, `prepaid: 31`, `reattempt: 97`, `redirect: 18`, `rto: 26`).

---

## 5. Live TMS Integration Status (External Blocker)

- `POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants` re-checked during P0: **still returns `HTTP 500 | {"error":{"code":"INTERNAL","message":"Unexpected error"}}`**.
- Live TMS integration remains **unavailable / unverified**. No key was fabricated and no live write is claimed.

---

## 6. Remaining Limitations (P2 Backlog) & Manual Tests Required

- **P2 remaining:**
  - `ExternalLLMAdapter.classify_fallback()` is still a stub (app runs 100% deterministically without an external key).
  - `redis` is healthy in Compose but not yet used for distributed rate limiting.
  - `worker.py` does not yet use `SELECT ... FOR UPDATE SKIP LOCKED` for multi-worker concurrency.
  - `frontend/nginx.conf` proxies `/api/` only (add `/webhooks/`, `/health`, `/ready` before public ingress).
  - Backend API lacks authentication/RBAC and uses `allow_origins=["*"]` with `allow_credentials=True`.
  - `estimated_infra_monthly_inr` in `get_costs()` is not prorated to the pilot window.
  - `ndr_cases.address_line1` is stored plaintext in Postgres (redacted only in logs & LLM adapter).
  - `backend/app/db.py` eagerly instantiates `create_engine` at import time.
- **Manual tests still required:**
  1. Interactive browser walkthrough of `http://localhost:3000` (search, outcome filter, simulator, timeline, takeover, TMS Ops tab, Audit tab).
  2. Live TMS sandbox verification once `POST /v1/sandbox/tenants` stops returning `HTTP 500`.
  3. Real PostgreSQL multi-hour restart test confirming pending reminder jobs fire after container restart.
