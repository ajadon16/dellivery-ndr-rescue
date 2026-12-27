# Architecture — Dellivery NDR Rescue

This document describes the architecture actually implemented in `ajadon16/dellivery-ndr-rescue` as verified in the repository source code.

---

## 1. System Overview

**Dellivery NDR Rescue** is a logistics Non-Delivery Report (NDR) recovery platform built for Indian e-commerce last-mile operations. When a shipment delivery attempt fails, the platform ingests the NDR event from the Transport Management System (TMS), initiates multilingual customer outreach (English, Hinglish, Hindi in Devanagari, and Tamil in Tamil script), collects and validates structured recovery preferences, obtains explicit customer confirmation, and writes verified recovery actions back to the TMS.

The platform handles all five NDR failure categories:
- `CUSTOMER_NOT_REACHABLE`
- `ADDRESS_ISSUE`
- `COD_NOT_READY`
- `FUTURE_DELIVERY_REQUESTED`
- `CUSTOMER_REFUSED`

### Deterministic-First Recovery Approach
The core conversation and action-execution engine (`backend/app/engine.py`, `backend/app/guardrails.py`, `backend/app/scheduling.py`) is **100% deterministic-first** and operates with zero external LLM dependency (`LLM_PROVIDER=none` by default). An external LLM key is neither required nor allowed to authorize shipment mutations. Every customer turn passes through:
1. Context-aware language detection (`en`, `hinglish`, `hi`, `ta`).
2. Hard safety guardrails (`STOP` opt-out, abuse polite-close, promise-bait refusal, off-topic redirect, and outbound promise scanning).
3. Brand-isolated policy checks (`BrandPolicy`).
4. Explicit date/slot/address/pincode validation against TMS rules (`Asia/Kolkata` IST window, Sunday rejection, 6-digit pincode format & serviceability).
5. Two-step confirmation (`CONFIRM_PENDING` -> explicit confirmation -> idempotent TMS write).

---

## 2. Architecture Diagram

```mermaid
flowchart TB
    subgraph External["External Services"]
        TMS["Dellivery TMS API\n(d2fx6o52qv8n2b.cloudfront.net)"]
        Twilio["Optional: Twilio Programmable Voice\n(Separate from Web Chat)"]
        EvalHarnessClient["External Evaluator Client"]
    end

    subgraph FrontendContainer["Frontend Container (Port 3000 -> 80)"]
        Nginx["Nginx Reverse Proxy\n(/api/, /webhooks/, /health, /ready)"]
        ReactUI["React + TypeScript + Vite\nOperations Console & Local Chat Simulator\n(Not a real WhatsApp integration)"]
        Nginx --> ReactUI
    end

    subgraph BackendContainer["Backend Container (Port 8001 -> 8000)"]
        API["FastAPI Application\n(main.py, routes_closure.py, auth.py)"]
        EvalAPI["Evaluator API\n(routes_eval_api.py)"]
        Ingest["NDR Ingestion\n(Webhooks + Poll Cursor)"]
        Service["Recovery Orchestrator\n(service.py, brands.py)"]
        Engine["Deterministic Conversation Engine\n(engine.py, scheduling.py)"]
        Guard["Guardrails & PII Protection\n(guardrails.py, security.py)"]
        TMSClient["TMS Client\n(Idempotency-Key, Retries, Rate Limiter)"]
        VoiceMod["Optional Voice Adapter\n(voice.py)"]

        API --> Service
        API --> Ingest
        EvalAPI --> Service
        EvalAPI --> TMSClient
        Ingest --> Service
        Service --> Engine
        Service --> Guard
        Engine --> Guard
        Service --> TMSClient
        Service --> VoiceMod
    end

    subgraph WorkerContainer["Worker Container (python -m app.worker)"]
        Worker["Background Worker Loop\n(Outreach, Reminders, Crash Recovery,\nReconciliation, Retries)"]
    end

    subgraph DataStores["Data & Coordination"]
        PG[("PostgreSQL 16\n(Port 5432)\n13 Tables")]
        Redis[("Redis 7\n(Port 6379)\nDistributed TMS Rate Limit")]
    end

    Nginx -->|"/api/*, /webhooks/*, /health, /ready"| API
    Nginx -->|"/api/eval/conversations*"| EvalAPI
    EvalHarnessClient -->|"POST /api/eval/conversations*"| EvalAPI

    TMS -->|"POST /webhooks/tms"| Ingest
    TMSClient -->|"GET /v1/ndr, /v1/shipments, /v1/pincodes\nPOST /v1/shipments/{awb}/*"| TMS
    TMSClient --> Redis

    Service --> PG
    Ingest --> PG
    EvalAPI --> PG

    Worker --> PG
    Worker --> Redis
    Worker -->|"Poll & Reconcile / Retry"| TMSClient

    VoiceMod -.->|"Optional HTTP Basic Auth"| Twilio
    Twilio -.->|"POST /webhooks/voice/*"| API
```

> **Note:** The Operations Console includes a **Chat Simulator** tab (`POST /api/simulator/cases` and `POST /api/cases/{awb}/customer-reply`) for local interactive testing. It is **not** a production WhatsApp Business API integration.

---

## 3. Service Responsibilities

Defined in `docker-compose.yml`:

| Service | Image / Build | Host Port -> Container Port | Responsibilities |
| :--- | :--- | :--- | :--- |
| **`frontend`** | `./frontend` (`Dockerfile` + `frontend/nginx.conf`) | `3000:80` | Serves the compiled React + TypeScript + Vite SPA. Proxies `/api/` (with `300s` read/send timeouts), `/webhooks/`, `/health`, and `/ready` to `http://backend:8000`. |
| **`backend`** | `./backend` (`alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000`) | `8001:8000` | Runs Alembic DB migrations on startup, serves REST APIs, webhook receivers, mandatory evaluator endpoints, and OpenAPI docs (`/docs`). Healthcheck polls `GET http://127.0.0.1:8000/ready`. Mounts `./data/raw:/app/data/raw:ro` for evaluation datasets. |
| **`worker`** | `./backend` (`python -m app.worker`) | None exposed | Starts only after `postgres`, `redis`, and `backend` are healthy. Polls TMS for open NDRs (`POLL_INTERVAL_SECONDS=60`), dispatches initial outreach for `NEW` cases, executes persisted reminder/escalation jobs (`WORKER_TICK_SECONDS=10`), recovers stale `PROCESSING` operations, reconciles `UNCERTAIN_WRITE` operations, and retries transient TMS failures. |
| **`postgres`** | `postgres:16-alpine` | `5432:5432` | Durable relational persistence for cases, messages, TMS operations, scheduled jobs, pincode cache, opt-outs, costs, audit logs, brands, voice calls, and evaluator conversations. Uses persistent volume `pgdata`. |
| **`redis`** | `redis:7-alpine` | `6379:6379` | Shared distributed fixed-window rate-limit counter (`dlv:tms_rl:*`) used by `RedisRateLimiter` across `backend` and `worker` processes to stay within the TMS 30 RPM quota. Degrades gracefully to local `TokenBucketRateLimiter` if Redis is unreachable. |

---

## 4. Request and Data Flows

### 4.1 NDR Ingestion
- **Polling (`backend/app/ingestion.py`):** `poll_tms_ndrs()` fetches `GET /v1/ndr?status=open&page=N&per_page=50` across pages (up to `max_pages=50`), tracking `last_page` and `last_synced_at` in `ingest_cursors`.
- **Webhooks (`backend/app/main.py`):** `POST /webhooks/tms` accepts `ndr.created` events containing `ndr_id` and `awb`.
- **Idempotent Upsert (`upsert_ndr_event` in `backend/app/service.py`):** Deduplicates on `ndr_id`. Hashes the phone number (`SHA-256` with `SECRET_KEY` salt), masks display name and phone last-4 digits, checks `opt_out_registry` before setting initial state (`OPTED_OUT` if already opted out, else `NEW`), appends an immutable event to `tms_timeline_json`, and writes an `AuditLog` entry.

### 4.2 Initial Customer Outreach
- Triggered by the background worker (`run_worker_tick`) for `NEW` cases in `BOT` mode, or synchronously on `POST /webhooks/tms`, `POST /api/simulator/cases`, and `POST /api/eval/conversations`.
- `send_initial_outreach()` verifies `state == "NEW"`, `handler_mode != "HUMAN"`, and absence from `opt_out_registry`.
- Resolves language via `BrandPolicy.resolve_language()` (preserving `preferred_language` if supported by the brand), prepends brand-specific `custom_messages` if configured, saves an outbound `Message`, transitions case to `OUTREACH_SENT`, records estimated communication cost, and schedules persistent `SEND_REMINDER` (+15m) and `ESCALATE_NO_REPLY` (+45m) rows in `scheduled_jobs`.

### 4.3 Multilingual Customer Response
- `handle_customer_message()` redacts PII (`redact_pii`) before storing the inbound `Message` and updates `last_customer_reply_at`.
- `process_customer_turn()` (`backend/app/engine.py`) detects language (`ta` via Tamil Unicode `\u0B80-\u0BFF`, `hi` via Devanagari `\u0900-\u097F`, `hinglish` via Roman Hindi markers, or fallback `en`).
- Evaluates priority order: `OPTED_OUT` / `HUMAN` guard -> `is_opt_out` -> `is_abusive` -> `is_promise_bait` -> `is_off_topic` -> pending confirmation (`_CONFIRM_RE` / `_REJECT_RE`) -> `RTO` / refusal -> `PREPAID` / QR conversion -> `ADDRESS_ISSUE` / address & pincode extraction -> `reattempt` date/slot extraction -> clarification fallback.
- Before executing or proposing any recovery action, `service.py` checks `BrandPolicy.allows_action()`. Prohibited actions (e.g., `prepaid` for `Bewakoof`, `rto` for `Wakefit`) are blocked and escalated to ops.

### 4.4 Delivery Re-attempt Confirmation
- `extract_day_offset_or_date()` and `extract_slot()` parse ISO dates, relative offsets (`today`/`aaj`, `tomorrow`/`kal`, `day after tomorrow`/`parso`, `next week`), weekdays in EN/Hinglish/HI/TA, and time slots (`morning`, `afternoon`, `evening`) while ignoring negated clauses (`"not at home today, come next week"`).
- Ambiguous multi-option replies (`has_ambiguous_multi_date_or_slot`) prompt the customer to choose one date and slot.
- `validate_reattempt_date()` (`backend/app/scheduling.py`) enforces `Asia/Kolkata` (IST) rules: rejects past dates, explicitly rejects Sundays (`sunday_not_allowed`), and rejects dates beyond `today + 3 days` (`beyond_window`) without silently altering the customer's date.
- Once both valid date and slot are present, the engine transitions the case to `CONFIRM_PENDING` with `pending_action="reattempt"` and `pending_payload={"date": ..., "slot": ...}`.
- Only an explicit match on `_CONFIRM_RE` triggers a TMS write. A match on `_REJECT_RE` clears `pending_action`/`pending_payload`, returns the case to `AWAITING_DETAILS`, and calls `cancel_unexecuted_tms_operations()` to cancel any queued `PENDING`, `AWAITING_TMS`, or `RETRYING` operations.

### 4.5 TMS Write-Back and Reconciliation
- `execute_tms_operation()` computes a deterministic `idempotency_key` (`dlv-{action}-{sha256[:32]}` over `ndr_id:action:canonical_payload`) and creates/reuses a `TMSOperation` row.
- If `TMS_API_KEY` is unconfigured (`tms_client is None`), the operation is safely queued as `AWAITING_TMS` without fabricating success.
- On `2xx`: marks `TMSOperation.status = "SUCCEEDED"`, transitions case to `RESOLVED` (except `opt_out`), and sends `verified_success_message()`.
- On timeout or interrupted mutating transport (`TMSResponse.uncertain = True`): marks `TMSOperation.status = "UNCERTAIN_WRITE"` (never blindly retried or marked successful) and schedules reconciliation.
- On `429` / `5xx` / `0`: marks `RETRYING` with exponential backoff (`min(30 * 2^attempt, 600)`s) up to 5 attempts, then moves to `DLQ` and `ESCALATED`.
- On other `4xx`: marks `FAILED` and `ESCALATED`.
- `reconcile_uncertain_operation()` calls `GET /v1/shipments/{awb}` and inspects `_shipment_confirms_operation()`:
  - Confirmed present -> `SUCCEEDED` + `RESOLVED` (no duplicate POST).
  - Confirmed absent -> `RETRYING` using the exact same `idempotency_key`.
  - Inconclusive -> stays `UNCERTAIN_WRITE` for operator review.

### 4.6 Reminder and Human Escalation
- `run_due_reminder_jobs()` queries `scheduled_jobs` where `status == "PENDING"` and `run_at <= now`.
- Any pending job is cancelled if the customer has replied (`last_customer_reply_at` is set), the case is in `RESOLVED` / `OPTED_OUT` / `CLOSED_POLITELY` / `ESCALATED`, or `handler_mode == "HUMAN"`.
- `SEND_REMINDER` sends at most **1** reminder (`reminder_count < 1`), sets `state = "REMINDER_SENT"`, and marks the job `DONE`.
- `ESCALATE_NO_REPLY` sets `state = "ESCALATED"`, `outcome = "no_reply_escalated"`, and if the brand has `voice_enabled=True` and `active=True`, triggers `trigger_outbound_voice_call()` (optional Twilio fallback).
- Ops agents can take over via `POST /api/cases/{awb}/takeover` (`handler_mode = "HUMAN"`, cancels pending reminders), send messages via `POST /api/cases/{awb}/agent-message`, or return control via `POST /api/cases/{awb}/release` (blocked if `OPTED_OUT`).

### 4.7 STOP / Opt-Out
- `is_opt_out()` (`backend/app/guardrails.py`) matches explicit opt-out phrases in EN, Hinglish, HI, and TA while excluding false positives like `"stop wasting my time"` (classified as abuse) or `"don't stop delivery"`.
- `handle_customer_message()` immediately sets `case.state = "OPTED_OUT"`, `case.outcome = "opt_out"`, clears pending actions, cancels all pending `ScheduledJob` rows, inserts `phone_hash` into `opt_out_registry`, and calls `execute_tms_operation(..., "opt_out", ...)`.
- Subsequent automated messages, human `send_agent_message()` calls (HTTP 403), `release_to_bot()` (HTTP 400), and `trigger_outbound_voice_call()` (`BLOCKED_OPT_OUT`) are blocked.

### 4.8 Evaluator API Conversation Lifecycle
Implemented in `backend/app/routes_eval_api.py` (using `EvalConversation`):
1. `POST /api/eval/conversations` receives `{"awb", "tms_api_key"}`:
   - Calls TMS (`list_ndrs` / `get_shipment`) with the supplied `tms_api_key` and strict AWB matching (`_extract_ndr_event` returns `None` unless the record's AWB strictly matches). Returns `401` on invalid key, `404` if AWB is absent.
   - Calls `upsert_ndr_event` and `send_initial_outreach` (or loads the first outbound `BOT` message if already started).
   - Computes deterministic `conversation_id` (`conv-{sha256(awb:key_hash)[:20]}`).
   - Encrypts `tms_api_key` using AES-256-GCM (`encrypt_secret` with AAD `f"{conv_id}:{awb}"`) and stores `tms_key_ciphertext` + `tms_key_hash` in `eval_conversations` (with an optional in-memory cache `_EVAL_TMS_KEYS`).
   - Returns `{"conversation_id": ..., "messages": [{"text": ...}]}`.
2. `POST /api/eval/conversations/{id}/messages` receives `{"text"}`:
   - Resolves `EvalConversation` and locks the matching `NDRCase` row (`SELECT ... FOR UPDATE` on PostgreSQL).
   - Decrypts `tms_key_ciphertext` (and transparently upgrades legacy `v1:` rows to `v2:`).
   - Runs `handle_customer_message()` using a `TMSClient` initialized with that conversation's decrypted `tms_api_key`.
   - Extracts **only** outbound `Message` instances created in `db.new` during the current request transaction to prevent cross-request message leakage, commits, and returns `{"messages": [{"text": ...}]}`.

---

## 5. Data Model

All 13 tables are defined in `backend/app/models.py` and managed via Alembic migrations (`backend/alembic/versions/0001` through `0005`).

```mermaid
erDiagram
    ndr_cases ||--o{ messages : "ndr_case_id (CASCADE)"
    ndr_cases |o--o{ tms_operations : "ndr_case_id (SET NULL)"
    ndr_cases ||--o{ scheduled_jobs : "ndr_case_id (CASCADE)"
    ndr_cases |o--o{ cost_entries : "ndr_case_id (SET NULL)"
    ndr_cases ||--o{ voice_calls : "ndr_case_id (CASCADE)"
    ndr_cases ||--o{ eval_conversations : "ndr_case_id (CASCADE)"

    ndr_cases {
        int id PK
        string ndr_id UK
        string awb UK
        string brand
        string reason_code
        string phone_hash
        string state
        string handler_mode
        string pending_action
        json pending_payload
        string outcome
        json tms_timeline_json
    }

    messages {
        int id PK
        int ndr_case_id FK
        string direction
        string sender
        string language
        text body_redacted
        string intent
        json guardrail_flags
        float cost_inr
    }

    tms_operations {
        int id PK
        int ndr_case_id FK
        string awb
        string operation_type
        string idempotency_key UK
        json request_payload
        int response_status
        int attempt_count
        string status
        datetime next_retry_at
    }

    scheduled_jobs {
        int id PK
        int ndr_case_id FK
        string job_type
        datetime run_at
        string status
        string cancelled_reason
    }

    cost_entries {
        int id PK
        int ndr_case_id FK
        string category
        string cost_type
        float amount_inr
    }

    voice_calls {
        int id PK
        int ndr_case_id FK
        string awb
        string provider_call_sid
        string idempotency_key UK
        string status
        string customer_response
    }

    eval_conversations {
        int id PK
        string conversation_id UK
        int ndr_case_id FK
        string awb
        string tms_key_hash
        text tms_key_ciphertext
    }

    pincode_cache {
        string pincode PK
        bool serviceable
        string city
        json raw_response
    }

    opt_out_registry {
        string phone_hash PK
        string awb
        string reason
        bool tms_synced
    }

    audit_logs {
        int id PK
        string entity_type
        string entity_id
        string actor
        string action
        json metadata_json
    }

    ingest_cursors {
        string source PK
        int last_page
        datetime last_synced_at
    }

    eval_runs {
        int id PK
        int total_cases
        int passed_cases
        float action_accuracy
        json summary_json
    }

    brand_configs {
        int id PK
        string brand_name UK
        string tone
        json allowed_actions_json
        json supported_languages_json
        bool voice_enabled
    }
```

Standalone tables without foreign-key constraints (`pincode_cache`, `opt_out_registry`, `audit_logs`, `ingest_cursors`, `eval_runs`, `brand_configs`) are associated logically by `pincode`, `phone_hash`, `entity_id`, `source`, or `brand_name`.

---

## 6. Reliability and Safety

- **TMS Rate Limiting:** `TMSClient` caps `rate_limit_per_minute` at `<= 30` (default `25`). Uses `RedisRateLimiter` (`dlv:tms_rl:<sha256_prefix>:<minute_bucket>`) to coordinate across processes, with automatic fallback to an in-process thread-safe `TokenBucketRateLimiter`.
- **Retry & Exponential Backoff:** `GET` requests retry on `TimeoutException` / `RequestError` / `429` / `5xx` (up to `max_retries=4`). `429` respects `Retry-After` (clamped to `0.2s–30.0s`). `5xx` uses `min(0.5 * 2^(attempt-1) + jitter, 8.0)` seconds.
- **Idempotency-Key:** Every mutating `POST` to `/v1/shipments/{awb}/*` sends `Idempotency-Key: dlv-{action}-{sha256[:32]}` generated deterministically from `(ndr_id, action, canonical_payload)` and persisted on `tms_operations.idempotency_key` (`UNIQUE`).
- **Uncertain-Write Reconciliation:** Mutating `POST` timeouts (`httpx.TimeoutException`) or non-`ConnectError` transport breaks return `uncertain=True` without retrying. The operation is persisted as `UNCERTAIN_WRITE`, and `reconcile_uncertain_operation()` queries `GET /v1/shipments/{awb}` before any retry is permitted.
- **Explicit Confirmation & Cancellation Safety:** Shipment-changing actions (`reattempt`, `address_update`, `prepaid`, `rto`) transition to `CONFIRM_PENDING` and never execute until `_CONFIRM_RE` matches. Rejecting a confirmation (`_REJECT_RE`) cancels unexecuted (`PENDING`, `AWAITING_TMS`, `RETRYING`) operations via `cancel_unexecuted_tms_operations()`, and `is_operation_superseded()` blocks stale retries in both `worker.py` and `/api/cases/{awb}/retry-tms`.
- **Sunday & Date-Window Validation:** `scheduling.py` validates against `Asia/Kolkata` (`today` to `today + 3 days`), strictly rejects Sundays (`weekday() == 6`), and never silently substitutes a different date.
- **Opt-Out Handling:** `opt_out_registry` persists `phone_hash` globally across NDRs; `STOP` cancels scheduled jobs, blocks automated and manual chat/voice outreach, and queues/executes TMS `POST /v1/shipments/{awb}/opt-out`.
- **PII Redaction & Masking:** `security.py` provides `hash_phone()`, `mask_phone_display()`, `mask_name_display()`, `mask_address_display()` (applied for non-admin API callers when `MASK_ADDRESS_IN_API=true`), `redact_pii()`, and `PIIRedactingFilter` attached to root loggers in both `main.py` and `worker.py`.
- **Encrypted Evaluator TMS Key Storage:** `encrypt_secret()` / `decrypt_secret()` use **AES-256-GCM** (`cryptography.hazmat.primitives.ciphers.aead.AESGCM`) with a 256-bit key derived from `SECRET_KEY` via **HKDF-SHA256**, a fresh 12-byte random nonce per encryption, `v2:` versioned ciphertext, and AAD binding to `conversation_id:awb` (with controlled `v1:` legacy upgrade on read). Plaintext keys are never persisted in PostgreSQL, Redis, or logs.
- **Brand Isolation:** `BrandConfig` / `get_brand_policy()` enforces per-brand `tone`, `allowed_actions_json`, `supported_languages_json`, `custom_messages_json`, `restrictions_json`, and `voice_enabled` without cross-brand inheritance.
- **Worker Concurrency Controls:** `claim_tms_operations()` uses `SELECT ... FOR UPDATE SKIP LOCKED` on PostgreSQL plus an atomic `UPDATE ... WHERE id = :id AND status = :old_status` guard to prevent duplicate execution across concurrent workers. `recover_stale_processing_ops()` converts `PROCESSING` rows older than `120s` into `UNCERTAIN_WRITE` for reconciliation rather than blind retry.
- **Production Startup Guard:** `Settings.validate_production_safety()` refuses startup in `APP_ENV=production` if `SECRET_KEY` is a default or `< 24` chars, if `AUTH_ENABLED=false`, or if `OPS_API_KEY` / `ADMIN_API_KEY` are unset.

---

## 7. Technology Choices and Trade-Offs

| Choice | Rationale & Trade-Off |
| :--- | :--- |
| **Deterministic-first engine (no required LLM)** | Guarantees predictable policy compliance (no hallucinated refunds/discounts, strict IST date/Sunday rules, exact confirmation gates) at zero token cost and low latency. Trade-off: phrasing outside regex/grammar rules falls back to structured clarification rather than open-ended LLM generation unless an optional LLM adapter is configured. |
| **PostgreSQL for durable state** | Provides ACID transactions, row-level locking (`FOR UPDATE SKIP LOCKED`), unique idempotency constraints, and persistent `scheduled_jobs` / `tms_operations` across restarts. |
| **Redis for rate-limit coordination** | Shares the 30 RPM TMS API quota across `backend` and `worker` containers via lightweight atomic `INCR`/`EXPIRE` buckets, with automatic in-memory fallback if Redis is down. |
| **Separate background worker** | Decouples long-running polling, timed reminders/escalations, and uncertain-write reconciliation loops from HTTP request latency, while ensuring migrations complete first via `backend` healthcheck dependency. |
| **Docker Compose** | Provides a reproducible 5-container local topology (`postgres`, `redis`, `backend`, `worker`, `frontend`) with one-command startup. |
| **Optional Twilio voice integration** | Keeps the core platform operational without paid telephony credentials while supporting real TwiML/DTMF fallback after chat non-response when configured. |

**Verified vs. Design Claims:**
- **Automated backend test suite (measured):** `81 passed, 0 failed` (with 1 Starlette `httpx` deprecation warning) inside the rebuilt `backend` container (`PYTHONPATH=/app DATABASE_URL=sqlite:///:memory: pytest tests -v`).
- **300-conversation evaluation harness (measured with mocked TMS):** `300 / 300 (100.0%)` using `eval_harness.py` with mocked deterministic TMS transport (`tms_mode: "mocked_deterministic_transport"`).
- **Live TMS sandbox check (single verified example):** One real sandbox re-attempt write-back has been independently verified for AWB `DLV089F101383`; this is a single verified sandbox example and does not constitute live verification of all TMS operations.

---

## 8. API and Integration Boundaries

### 8.1 Operations, Simulator, Brand, Voice & Webhook Routes
Auth roles (`backend/app/auth.py`): when `AUTH_ENABLED=true`, `require_ops` accepts `ops` or `admin` (`X-API-Key` or `Authorization: Bearer`); `require_admin` accepts `admin` only.

| Method & Path | Auth | Purpose |
| :--- | :--- | :--- |
| `GET /health` | Public | Health & runtime policy summary (`tms_configured`, `llm_configured`, reminder timings) |
| `GET /ready` | Public | Readiness check querying `NDRCase` count in DB |
| `GET /api/overview` | `ops` | Live KPI counts, rescued %, median TTR, and pending/uncertain TMS op counts |
| `GET /api/costs` | `ops` | Actual vs. estimated INR cost ledger and cost per rescued shipment |
| `GET /api/cases` | `ops` | Filterable/searchable NDR case queue (`state`, `reason_code`, `outcome`, `language`, `handler_mode`, `search`) |
| `GET /api/cases/{awb}` | `ops` | Case detail, messages, TMS ops, scheduled jobs, timeline (masks `address_line1` for non-admin if enabled) |
| `POST /api/cases/{awb}/customer-reply` | `ops` | Submit customer reply through production `handle_customer_message` |
| `POST /api/cases/{awb}/takeover` | `ops` | Switch case to `HUMAN` handler mode and cancel pending reminders |
| `POST /api/cases/{awb}/release` | `ops` | Return case to `BOT` mode (rejects `OPTED_OUT` with 400) |
| `POST /api/cases/{awb}/agent-message` | `ops` | Send human operator message (blocked with 403 if `OPTED_OUT`) |
| `POST /api/cases/{awb}/retry-tms` | `admin` | Retry eligible pending/failed TMS ops (skips cancelled/superseded ops) |
| `POST /api/simulator/cases` | `ops` | Create local simulated NDR case + trigger initial outreach |
| `GET /api/tms/operations` | `ops` | List persisted TMS operations (filterable by `status`) |
| `POST /api/tms/operations/{op_id}/reconcile` | `admin` | Trigger `GET /v1/shipments/{awb}` reconciliation for an `UNCERTAIN_WRITE` op |
| `POST /api/tms/poll` | `admin` | Manually trigger paginated `GET /v1/ndr` poll |
| `POST /api/worker/run-reminders` | `admin` | Manually execute due reminder/escalation jobs |
| `GET /api/brands` | `ops` | List isolated brand configurations (auto-seeds defaults if empty) |
| `POST /api/brands` | `admin` | Create or update a brand configuration |
| `PUT /api/brands/{brand_name}` | `admin` | Update an existing brand configuration |
| `POST /api/brands/{brand_name}/deactivate` | `admin` | Mark brand inactive and disable voice |
| `GET /api/voice/calls` | `ops` | List persisted `voice_calls` records |
| `POST /api/cases/{awb}/voice-call` | `admin` | Trigger an idempotent outbound voice call (respects opt-out and brand settings) |
| `GET /api/audit` | `ops` | List recent `audit_logs` |
| `GET /api/eval/latest` | `ops` | Return latest persisted `EvalRun` |
| `POST /api/eval/run` | `admin` | Run 300-conversation gold evaluation (`ENABLE_EVAL_ENDPOINTS=true` required) |
| `POST /webhooks/tms` | Webhook | Receive TMS `ndr.created` events |
| `POST /webhooks/voice/twiml/{awb}` | Webhook | Return TwiML `<Gather>`/`<Say>` XML for Twilio |
| `POST /webhooks/voice/status` | Webhook | Record Twilio call status and DTMF (`1`/`2`/`9`) outcome |

### 8.2 Mandatory Evaluator API (`backend/app/routes_eval_api.py`)
- **`POST /api/eval/conversations`**
  - Request: `{"awb": "SHIPMENT_AWB", "tms_api_key": "CUSTOMER_TMS_API_KEY"}`
  - Response: `{"conversation_id": "conv-<20-hex>", "messages": [{"text": "..."}]}`
- **`POST /api/eval/conversations/{conversation_id}/messages`**
  - Request: `{"text": "I would like delivery tomorrow afternoon"}`
  - Response: `{"messages": [{"text": "..."}]}`

### 8.3 External TMS Client Boundary (`backend/app/tms_client.py`)
Targets `TMS_BASE_URL` (default `https://d2fx6o52qv8n2b.cloudfront.net`) with `Authorization: Bearer <key>` and `Idempotency-Key` on writes:
- Reads: `GET /v1/ndr`, `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}`
- Writes: `POST /v1/shipments/{awb}/reattempt`, `POST /v1/shipments/{awb}/address`, `POST /v1/shipments/{awb}/payment-mode`, `POST /v1/shipments/{awb}/rto`, `POST /v1/shipments/{awb}/opt-out`, `POST /v1/webhooks`, `POST /v1/sandbox/ndr`

---

## 9. Limitations and External Dependencies

- **Local Chat Simulator vs. WhatsApp:** The frontend Chat Simulator is a local testing interface backed by `/api/simulator/cases` and `/api/cases/{awb}/customer-reply`; it is **not** connected to a production WhatsApp Business API provider.
- **Optional Voice Integration (Twilio):** `TwilioVoiceProvider` and TwiML/status webhooks are implemented and verified with mocked HTTP transport, but require external `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`, and a reachable `VOICE_WEBHOOK_BASE_URL`; live Twilio calls have **not** been verified with real credentials.
- **Mocked 300-Conversation Evaluation:** The `300/300` evaluation result uses deterministic mocked TMS transport (`mocked_deterministic_transport`) and does **not** represent 300 live TMS API updates.
- **External TMS Sandbox Dependency:** Live TMS polling, pincode serviceability, and write-backs depend on the external TMS sandbox (`https://d2fx6o52qv8n2b.cloudfront.net`) availability and valid tenant credentials (`TMS_API_KEY`). Only a single live sandbox re-attempt write-back (`AWB DLV089F101383`) has been independently verified; not all TMS write endpoints have been live-tested.
- **Local Deployment Scope:** The system is verified in local Docker Compose; no public cloud deployment or production TLS/ingress setup is claimed here.

---

## 10. Local Deployment

1. **Configure Environment:** Create `.env` in the repository root (never commit `.env` or real keys) with `SECRET_KEY`, `TMS_API_KEY` (if testing live TMS), `ENABLE_EVAL_ENDPOINTS=true` (if running `/api/eval/run`), and optional `AUTH_ENABLED` / `OPS_API_KEY` / `ADMIN_API_KEY` / Twilio variables.
2. **Start All Services:**
   ```bash
   docker compose up -d --build
   ```
3. **Verify Service Endpoints:**
   - **Operations Console & Chat Simulator:** `http://localhost:3000`
   - **Backend API & Swagger Docs:** `http://localhost:8001/docs`
   - **Health / Readiness:** `http://localhost:3000/health` and `http://localhost:3000/ready` (proxied from `backend:8000`)
   - **PostgreSQL / Redis (host-mapped):** `localhost:5432` and `localhost:6379`
