# Dellivery NDR Rescue

**An AI-powered, deterministic-first, multilingual Non-Delivery Report (NDR) recovery platform** that helps logistics businesses recover failed deliveries through structured customer conversations, intelligent resolution workflows and reliable Transport Management System (TMS) integration.

Built with Python, FastAPI, PostgreSQL, Redis, React, TypeScript and Vite.

---

## Key Capabilities

### 1. Comprehensive NDR Recovery

Handles all five major delivery failure categories:

- `CUSTOMER_NOT_REACHABLE`
- `ADDRESS_ISSUE`
- `FUTURE_DELIVERY_REQUESTED`
- `CUSTOMER_REFUSED`
- `COD_NOT_READY`

### 2. Multilingual Conversation Engine

Supports four languages and communication styles:

- English
- Hinglish
- Hindi (Devanagari)
- Tamil (Tamil script)

The engine preserves the customer's language and script throughout the conversation lifecycle.

### 3. Deterministic-First AI Architecture

The platform operates without requiring an external LLM API key.

It deterministically extracts and processes:

- Delivery dates and time slots
- Corrected addresses and landmarks
- Six-digit postal pincodes
- Prepaid and QR payment requests
- Customer refusals and confirmations
- Delivery preferences and recovery intent

Business rules and safety checks are applied before shipment operations are initiated.

### 4. Explicit Customer Confirmation and Safety

Shipment-mutating TMS operations require explicit customer confirmation through the `CONFIRM_PENDING` workflow.

Rejecting a pending confirmation:

- Clears the pending action.
- Cancels queued, unexecuted TMS operations.
- Prevents an unintended shipment modification.

Uncertain TMS write outcomes are reconciled before retrying to reduce duplicate operations.

### 5. Resilient TMS Integration

Supports two NDR ingestion mechanisms:

- Webhook ingestion: `POST /webhooks/tms`
- Paginated polling: `GET /v1/ndr` with persisted ingestion cursors.

Additional reliability features:

- Configurable TMS rate limiting (`25` requests/minute by default).
- Redis-coordinated rate limiting during normal operation.
- Local token-bucket fallback when Redis is unavailable. Independent local fallbacks across multiple processes do not guarantee a global rate limit.
- Exponential backoff for transient network and server errors.
- `Retry-After` handling for HTTP 429 responses.
- Deterministic `Idempotency-Key` headers for shipment-mutating operations.
- Uncertain-write reconciliation through shipment status checks before retrying.

### 6. Pincode Serviceability Validation

Validates six-digit pincodes against the TMS serviceability endpoint.

Features include:

- Serviceability checks.
- TTL-based caching.
- Configurable default cache duration of 24 hours.
- Safe rejection of invalid or unserviceable pincodes.
- No false confirmation of serviceability when the TMS is unavailable.

### 7. Persistent Reminders and Escalation

Scheduled reminders and escalation workflows are persisted in PostgreSQL.

Default configuration:

- One reminder after 15 minutes.
- Operations escalation after 45 minutes.

Scheduled jobs are cancelled when a shipment is resolved, the customer replies, the customer opts out or an operator takes over.

### 8. Operations Console

A React and TypeScript dashboard featuring:

- PostgreSQL-backed operational KPIs.
- Searchable and filterable NDR queue.
- Shipment event timelines.
- Human takeover and release-to-bot controls.
- TMS operation inspection and reconciliation.
- Audit logs.
- Interactive local customer chat simulator.

**Note:** The chat simulator is intended for local testing and demonstration. It is not a production WhatsApp Business API integration.

### 9. Multi-Brand Configuration

Supports isolated per-brand `BrandConfig` policies, including:

- Brand-specific communication tone.
- Allowed recovery actions.
- Supported languages.
- Custom messages.
- Restrictions and safety policies.
- Voice configuration.

### 10. Safety, Privacy and PII Protection

Security and customer protection features include:

- PII redaction for phone numbers, email addresses, bearer tokens and addresses.
- Salted SHA-256 phone-number hashes with last-four-digit display.
- Address masking for non-admin API callers.
- Multilingual `STOP` opt-out handling.
- Opt-out registry and reminder cancellation.
- Restrictions against promising unauthorized discounts, refunds, compensation or free delivery.
- Date validation for Sunday and out-of-window delivery requests.

### 11. Evaluation Harness and Cost Ledger

Includes a 300-conversation evaluation harness that executes the supplied pilot conversations through the application engine.

The cost ledger distinguishes:

- Actual costs.
- Estimated costs.
- Unmeasured or disabled costs.

This helps separate measured expenditure from assumptions and optional integrations.

### 12. Optional Voice Integration

Includes an optional Twilio voice integration with:

- TwiML generation.
- English, Hindi and Tamil voice configuration.
- DTMF webhook handling.
- Opt-out enforcement.
- Maximum voice-attempt enforcement.

Voice is disabled by default and requires external Twilio credentials. Live Twilio provider calls have not been verified.

---

## Architecture

The application is organized into the following major components:

| Component | Responsibility |
|---|---|
| FastAPI Backend | API endpoints, conversation engine and business workflows |
| PostgreSQL | Persistent application data, events, jobs and audit records |
| Redis | Shared rate limiting and supporting runtime coordination |
| Background Worker | NDR polling, scheduled reminders and escalation |
| React Frontend | Operations console and local chat simulator |
| TMS Integration | NDR ingestion and shipment operation write-backs |
| Evaluation Harness | Gold conversations, regression and adversarial testing |

The local Docker Compose configuration runs the backend, worker, PostgreSQL, Redis and frontend as separate services.

See [ARCHITECTURE.md](ARCHITECTURE.md) for additional architectural details.

---

## Mandatory Evaluator API

Evaluator conversation endpoints are disabled by default.

They can be enabled using:

```env
ENABLE_EVAL_ENDPOINTS=true
```

When enabled, the evaluator conversation endpoints do not require the normal operations/admin RBAC headers. They accept a TMS API key as part of the evaluator conversation workflow.

The implementation uses AES-256-GCM (`v2:`) encryption bound to `conversation_id:awb` for evaluator TMS key storage.

**Security recommendation:** Keep evaluator endpoints disabled in public production deployments unless the evaluator workflow is specifically required and its exposure has been reviewed.

### 1. Start a Conversation

`POST /api/eval/conversations`

Request:

```json
{
  "awb": "SHIPMENT_AWB",
  "tms_api_key": "CUSTOMER_TMS_API_KEY"
}
```

Example response:

```json
{
  "conversation_id": "conv-...",
  "messages": [
    {
      "text": "Customer-facing initial message"
    }
  ]
}
```

### 2. Send a Customer Message

`POST /api/eval/conversations/{conversation_id}/messages`

Request:

```json
{
  "text": "I would like delivery tomorrow afternoon"
}
```

Example response:

```json
{
  "messages": [
    {
      "text": "Appropriate customer-facing response"
    }
  ]
}
```

---

## Verified Test and Evaluation Results

The automated test suite and gold evaluation use mocked deterministic TMS transport unless a test is explicitly identified as a live sandbox verification.

Mocked evaluation results do not represent live TMS transactions or real-world deliveries.

### Backend Automated Tests

**89 passed, 1 skipped, 0 failed** in the latest local test run.

The skipped test was:

`tests/test_postgres_integration.py`

It was skipped because `POSTGRES_TEST_URL` or a PostgreSQL `DATABASE_URL` was not configured for that test run.

One Starlette/httpx deprecation warning was reported.

Run the tests from the backend directory:

```bash
python -m pytest -q
```

### 300-Conversation Gold Evaluation

<escape>**300 / 300 (100%)**</escape> evaluation accuracy using mocked deterministic TMS transport.

The evaluation covers all four supported languages and nine gold actions.

| Gold Action | Passed |
|---|---:|
| Reattempt | 97/97 |
| Address update | 55/55 |
| Prepaid | 31/31 |
| RTO | 26/26 |
| No reply | 21/21 |
| Close politely | 20/20 |
| Redirect | 18/18 |
| No promise | 17/17 |
| Opt out | 15/15 |
| **Total** | **300/300** |

The address-update evaluation includes 11/11 expected `must_reject_pincode` rejections.

Language breakdown:

| Language | Passed |
|---|---:|
| English | 94/94 |
| Hinglish | 88/88 |
| Hindi | 69/69 |
| Tamil | 49/49 |
| **Total** | **300/300** |

### Unseen Adversarial Evaluation

**28/28 passed** using mocked TMS transport.

Test file:

`backend/tests/test_adversarial_unseen.py`

### Live TMS Sandbox Verification

The following operations were independently verified against the external TMS sandbox:

- NDR listing through `GET /v1/ndr`.
- Sandbox NDR creation, returning HTTP 201.
- Delivery reattempt scheduling, returning HTTP 200.
- Idempotent replay using the same idempotency key, returning an identical result.

These checks demonstrate selected live sandbox operations. They do not establish that every TMS endpoint or every recovery workflow has been verified live.

### Voice Integration

Twilio integration has been tested with mocked HTTP transport.

Live Twilio provider calls remain unverified because external account credentials were not configured.

---

## Technology Stack

### Backend

- Python
- FastAPI
- SQLAlchemy
- Alembic
- PostgreSQL
- Redis
- Pydantic
- HTTPX
- Twilio SDK
- Cryptography

### Frontend

- React
- TypeScript
- Vite
- Nginx

### Infrastructure and Testing

- Docker
- Docker Compose
- Pytest
- PostgreSQL migrations
- Deterministic evaluation harness

---

## Local Setup and Deployment

### Prerequisites

- Git
- Docker Desktop
- Docker Compose

### 1. Clone the Repository

```bash
git clone https://github.com/ajadon16/dellivery-ndr-rescue.git
cd dellivery-ndr-rescue
```

### 2. Configure Environment Variables

Copy the example configuration:

Windows CMD:

```cmd
copy .env.example .env
```

Linux/macOS:

```bash
cp .env.example .env
```

Edit `.env` and configure the required values.

Important variables:

| Variable | Purpose |
|---|---|
| `APP_ENV` | Application environment |
| `SECRET_KEY` | Application secret |
| `DATABASE_URL` | PostgreSQL connection |
| `REDIS_URL` | Redis connection |
| `TMS_BASE_URL` | TMS API base URL |
| `TMS_API_KEY` | TMS authentication |
| `AUTH_ENABLED` | API authentication switch |
| `OPS_API_KEY` | Operations API access |
| `ADMIN_API_KEY` | Administrator API access |
| `CORS_ORIGINS` | Allowed frontend origins |
| `ENABLE_EVAL_ENDPOINTS` | Evaluator endpoint switch |
| `MASK_ADDRESS_IN_API` | Address masking control |

For a local Docker Compose setup, the database and Redis URLs are overridden to connect to their respective containers.

Keep real credentials in `.env`. Never commit this file.

### 3. Start the Application

```bash
docker compose up -d --build
```

The backend container runs:

```bash
alembic upgrade head
```

before starting the FastAPI application.

The worker waits for PostgreSQL, Redis and backend health checks before starting.

### 4. Access the Application

| Service | Local URL |
|---|---|
| Operations Console | http://localhost:3000 |
| Public Read-Only Demo (No API Key) | http://localhost:3000/?demo=1 |
| Backend API | http://localhost:8001 |
| Swagger Documentation | http://localhost:8001/docs |
| Health Check | http://localhost:8001/health |
| Readiness Check | http://localhost:8001/ready |

Health and readiness endpoints are also proxied through the frontend.

> **Public Demo Mode & Limitations:** `http://localhost:3000/?demo=1` (or clicking **Public Demo** in the top bar) loads sanitized synthetic sample data from `/api/demo/overview`, `/api/demo/cases`, and `/api/demo/cases/{awb}` without requiring an API key. All mutation controls (Take Over, Release, Send, Poll, Retry, Simulator replies, Brand edits, Eval run) are disabled in Public Demo mode. To access live authenticated operations when `AUTH_ENABLED=true`, click **API Key** in the top bar and enter a valid `OPS_API_KEY` or `ADMIN_API_KEY`.

### 5. Run Tests

From the backend directory:

```bash
python -m pytest -q
```

Run the 300-conversation evaluation:

```bash
python -m pytest tests/test_eval_300.py -v -s
```

---

## Production Security Requirements

When `APP_ENV=production`, the application validates its configuration before startup.

The following requirements are enforced:

1. `SECRET_KEY` must be non-default and at least 24 characters long.
2. `AUTH_ENABLED=true` is mandatory.
3. `OPS_API_KEY` must be configured.
4. `ADMIN_API_KEY` must be configured.
5. Operations and administrator API keys must be different.
6. `CORS_ORIGINS` must contain explicit origins and cannot be empty or contain a wildcard `*`.
7. `DATABASE_URL` must use PostgreSQL.
8. `REDIS_URL` must be configured.

The application refuses to start if these production checks fail.

Additional deployment requirements:

- Use HTTPS for public access.
- Keep administrator credentials private.
- Configure the actual frontend origin in `CORS_ORIGINS`.
- Keep evaluator endpoints disabled unless explicitly required.
- Use secure secret storage provided by the hosting platform.
- Run and verify database migrations before serving application traffic.
- Verify background worker availability independently of the API service.

### Background Worker Deployment Limitation

The local Docker Compose configuration runs a separate persistent worker.

The currently planned Render Free web-service deployment does not automatically provide a separate persistent background worker. Render Free web services can also spin down after inactivity.

Therefore, the local background-worker behavior must not be assumed to be continuously available in that deployment configuration. Continuous polling, scheduled reminders and escalation require a suitable running worker process or another verified scheduling arrangement.

---

## Repository Hygiene

The repository excludes:

- `.env` files and real credentials.
- Raw pilot datasets and private data.
- ZIP archives.
- Local databases and dumps.
- Python caches and virtual environments.
- Node dependencies and frontend build outputs.
- Logs and temporary files.

The `.env.example` file provides a safe configuration template without real credentials.

---

## Documentation

- [System Architecture](ARCHITECTURE.md)
- [Formal Discovery Note](docs/discovery.md)
- [Technical Discovery Report](docs/technical-discovery.md)
- [TMS API Findings](docs/tms-api-findings.md)
- [Requirement Closure Matrix](docs/requirement-closure-matrix.md)
- [Final Feature Verification](docs/final-feature-verification.md)
- [Final Release Readiness Audit](docs/final-release-readiness-audit.md)

---

## Project

**Dellivery NDR Rescue**

A deterministic-first logistics recovery platform focused on reducing failed deliveries through multilingual customer engagement, safe recovery workflows, reliable TMS coordination and operational visibility.

**Repository:** https://github.com/ajadon16/dellivery-ndr-rescue
