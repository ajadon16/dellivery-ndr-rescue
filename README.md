# Dellivery NDR Rescue

A deterministic-first, multilingual logistics Non-Delivery Report (NDR) recovery platform with idempotent TMS integration, human takeover, persistent reminder scheduling, PII protection, and a 300-conversation evaluation harness.

## Key Capabilities

- **Deterministic-First Engine (No LLM Key Required):** Handles all 5 NDR failure categories (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, `COD_NOT_READY`) across **English, Hinglish, Hindi, and Tamil**.
- **Optional LLM Adapter:** Clean plug-in interface (`backend/app/llm_adapter.py`) with mandatory PII masking (`redact_pii`) before any external call. Never authorizes shipment actions directly.
- **Safety & Legal Guardrails:**
  - Immediate `STOP` opt-out blocks all future outbound messages (including human replies) and invokes TMS `/opt-out`.
  - Never promises discounts, refunds, compensation, or free delivery (input detection + outbound safety scanner).
  - Polite close on abusive messages with no TMS write-back.
  - Never silently changes a requested delivery date; explicitly rejects **Sunday** and dates outside `[today, today+3]` IST.
  - Never reports a successful shipment action without a verified `2xx` TMS response.
- **Resilient TMS Integration (`backend/app/tms_client.py`):** Token-bucket rate limiter (25 RPM, below 30 RPM limit), `429 Retry-After` and `5xx` exponential backoff, deterministic `Idempotency-Key` on all writes, dual ingestion (webhook + paginated polling), and `pincode_cache`.
- **Persistent Reminder Policy:** Configurable defaults — **1 reminder after 15 minutes**, **escalate to ops after 45 minutes**, persisted in `scheduled_jobs` across restarts, cancelled on reply/resolution/`STOP`/human takeover.
- **Cost Tracking:** Separates **Actual** vs **Estimated** INR costs across AI, communication, and infrastructure. Zero fabricated figures.
- **Ops Console & Simulator:** React + TypeScript + Vite dashboard for KPIs, queue filtering, conversation threads, one-click human takeover, TMS retry inspection, interactive chat simulator, cost ledger, and eval scorecard.

## Verified Test Results

- `pytest` suite: **12 / 12 passed** (`backend/tests/`).
- **300-Conversation Gold Eval Harness:** **300 / 300 (100.0%)** action accuracy across all 4 languages and all 9 gold outcomes:
  - `opt_out`: 15/15 (100%)
  - `must_reject_pincode`: 11/11 (100%)
  - `no_promise`: 17/17 (100%)
  - `close_politely`: 20/20 (100%)
  - `reattempt`: 97/97 (100%) | `address_update`: 55/55 (100%) | `prepaid`: 31/31 (100%) | `rto`: 26/26 (100%) | `redirect`: 18/18 (100%) | `no_reply`: 21/21 (100%)

## Quick Start (Docker Compose)

```bash
cp .env.example .env
# Edit .env with your TMS_API_KEY and passwords (NEVER commit .env)
docker compose up --build
```

- Backend API docs: `http://localhost:8000/docs`
- Ops Console & Simulator: `http://localhost:3000`

## Local Tests

```bash
cd backend
PYTHONPATH=. DATABASE_URL=sqlite:///:memory: pytest -v -s
```

## Security Notice

Raw pilot archives (`*.zip`, `ndr_events.jsonl`, `sample_conversations.jsonl`) and `.env` secrets are excluded via `.gitignore` and must never be committed to GitHub.

## Documentation

- [Formal Discovery Note (2 pages)](docs/discovery.md)
- [Technical Discovery Report](docs/technical-discovery.md)
- [Live TMS API Inspection Findings](docs/tms-api-findings.md)
