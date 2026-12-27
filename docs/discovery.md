# Dellivery NDR Rescue — Discovery Note

**Prepared for:** Ritu Malhotra (Head of Last-Mile Operations), Karan (TMS Engineering), Fatima (NDR Desk Lead)
**Pilot Pack Inspected:** `1797841775583-dellivery_pack_v1.1.zip` (2,000 NDR events, 300 gold conversations, brief, kick-off transcript)
**TMS Sandbox Docs:** `https://d2fx6o52qv8n2b.cloudfront.net/`
**Full Technical Findings:** [technical-discovery.md](technical-discovery.md)

---

## 1. Business Problem & Existing Workflow

- **Failure rate:** ~18% of Dellivery cash-on-delivery (COD) shipments fail on the first delivery attempt, generating a Non-Delivery Report (NDR).
- **Current workflow:** A 40-person NDR desk in Gurugram manually calls customers from a spreadsheet.
- **Reach & timing gap:** Agents reach only ~35% of customers—often after the courier has already initiated Return-to-Origin (RTO).
- **Financial & retention impact:** Each RTO costs brands **INR 150–200** in two-way freight. Pilot brands are churning over high RTO rates.
- **4-Week Pilot Targets:**
  - Reduce RTO rate on pilot brands from **31% → <24%**.
  - Achieve re-attempt delivery success **>70%**.
  - Reduce median time to resolve to **<2 hours**.
  - Reach every NDR customer within **30 minutes** on chat in their language.
  - Keep AI/messaging cost per rescued shipment at **≤ INR 10** (finance threshold from kick-off).
- **Scope & Non-Scope:**
  - *In scope:* Automated NDR ingestion (webhook + polling), multilingual chat recovery (`en`, `hi`, `hinglish`, `ta`), deterministic scheduling/pincode/guardrail enforcement, idempotent TMS write-back with uncertain-write reconciliation, ops console with human takeover, 300-conversation evaluation, and optional Twilio voice fallback.
  - *Non-scope:* Production WhatsApp Business API provisioning (replaced locally by the Chat Simulator), payment gateway checkout UI (prepaid link generation is delegated to TMS), and live carrier dispatch tracking after TMS re-attempt confirmation.

---

## 2. Verified Dataset Summary

- **`ndr_events.jsonl` (2,000 records, 0 parse errors):** 100% COD (`₹199–₹1,649`, avg `₹926.25`, total `₹18,52,500`). Unique `ndr_id`, `awb`, and 10-digit `phone` across all 2,000 rows. 10 brands, 10 cities, 790 distinct 6-digit pincodes, 1 item (`qty: 1`) per shipment. Attempt timestamps span `2026-12-11` to `2026-12-16` UTC (including 400 Sunday attempts). `attempt_no` is `1` (985) or `2` (1,015).
- **Five NDR Reason Codes (all 2,000 events):**
  - `CUSTOMER_NOT_REACHABLE`: 757 (37.9%)
  - `ADDRESS_ISSUE`: 462 (23.1%) — 3 remarks: *Pincode mismatch* (176), *Address incomplete, house number missing* (151), *Could not locate, landmark needed* (135)
  - `FUTURE_DELIVERY_REQUESTED`: 270 (13.5%)
  - `CUSTOMER_REFUSED`: 266 (13.3%) — 2 remarks: *Refused at door* (136), *Customer says not ordered* (130)
  - `COD_NOT_READY`: 245 (12.3%)
- **Language Gap:** `customer.preferred_language` is `hi` (675), **`null` (613 / 30.7%)**, `en` (452), `ta` (260). Notably, Hinglish is not represented in the TMS field (`null` or `hi` must be inferred/switched dynamically from customer replies).
- **`sample_conversations.jsonl` (300 records, 0 parse errors):** Covers English (94), Hinglish (88), Hindi Devanagari (69), and Tamil (49) across **9 gold actions**: `reattempt` (97), `address_update` (55 — 11 include an invalid 5-digit `must_reject_pincode` corrected on turn 2), `prepaid` (31), `rto` (26), `no_reply` (21), `close_politely` (20), `redirect` (18), `no_promise` (17), and `opt_out` (15).

---

## 3. Hard Constraints & Compliance Boundaries

- **TMS API (`https://d2fx6o52qv8n2b.cloudfront.net/`):** Bearer auth (`POST /v1/sandbox/tenants`). Rate limit **30 req/min/key** (`429 + Retry-After`). Webhooks drop events → must also poll `GET /v1/ndr`. Service returns intermittent 5xx → retry with backoff. All mutating `POST` calls must send a deterministic **`Idempotency-Key`** header to prevent double-booking couriers.
- **Re-attempt rules:** Date window is **today to +3 days (IST)**, **no Sundays**, slots: `morning`, `afternoon`, `evening`.
- **Address rules:** Must collect house number (`line1`), `landmark`, `city`, and valid 6-digit `pincode`; call `GET /v1/pincodes/{pincode}` before `POST /v1/shipments/{awb}/address`.
- **Legal & Privacy:** **Never** send customer phone numbers or street addresses to third-party LLM logs/APIs. Redact/tokenize PII before any LLM call.
- **Opt-out (`STOP`):** Call `POST /v1/shipments/{awb}/opt-out`, confirm once, and block all future outbound messages permanently.
- **Brand Safety:** Zero promises of refunds, discounts, cashback, or free delivery. On abusive messages, close politely with ops contact and no TMS write-back. On no reply, send **one reminder**, then hand off to ops.

---

## 4. Proposed Architecture & Delivery Approach

A **stateful, idempotent logistics recovery platform** (not a stateless chatbot):

1. **Ingestion & TMS Sync Worker:** Dual ingestion (webhook receiver + paginated polling cursor at `per_page=50`) feeding a Postgres-backed job queue with a token-bucket rate limiter (≤30 req/min/key) and exponential backoff for `429`/`5xx`.
2. **PII Redaction & Guardrail Layer:** Deterministic pre-LLM scrubber strips phones/addresses; deterministic post-LLM policy validator blocks unauthorized promises (discounts/refunds) and enforces opt-out suppression before sending.
3. **Recovery Orchestrator (State Machine):** Explicit Postgres state machine per NDR (`NEW → OUTREACH_SENT → AWAITING_REPLY → CONFIRM_PENDING → TMS_WRITING → RESOLVED`, plus `REMINDER_SENT`, `OPTED_OUT`, `ESCALATED`, `CLOSED_POLITELY`). Requires explicit customer confirmation before mutating TMS. Validates dates (IST, non-Sunday, +0..+3 days) and pincode serviceability deterministically before every write.
4. **LLM Adapter (Cost-Tracked):** Pluggable provider adapter using a low-cost model for multilingual intent/slot extraction and response drafting across EN, HI, Hinglish, and TA, logging exact token/₹ cost per conversation against the `₹10/rescued shipment` budget.
5. **Operations Workbench & Analytics:** Real-time dashboard showing all conversations, state/SLA timers, rescued vs. RTO breakdown, INR cost per rescue, manual takeover (human-in-the-loop lock that pauses AI), retry/DLQ visibility, and full audit log.

---

## 5. Key Risks & Unverified Items Requiring Confirmation

| Item | Status | Action / Question |
|---|---|---|
| Live TMS response JSON schemas, error payloads, `Idempotency-Key` TTL | **Unverified** (no tenant key provisioned yet) | Provision sandbox key and capture fixture responses once approved. |
| Sunday handling when `day_offset` (e.g. tomorrow or +2 days) lands on Sunday | **Edge case** | Confirm whether to offer next Monday (within +3 days IST) or prompt customer. |
| Messaging channel in production (WhatsApp Business API vs. web simulator) | **External dependency** | Confirm WABA provider/credentials; build a channel-agnostic adapter + interactive simulator for pilot review. |
| Raw pilot pack in Git working tree | **Sensitive data** | Do **not** commit `1797841775583-dellivery_pack_v1.1.zip` (contains 2,000 phone numbers & addresses) to the public repo. |
| Exact `no_reply` SLA timers & ops contact info for `close_politely` | **Assumption** | Confirm reminder delay (e.g. 15 min) and escalation delay (e.g. 30–60 min), plus Dellivery ops helpline/email. |
| Cost target definition | **Needs clarity** | Confirm whether ≤ ₹10/rescued shipment includes WhatsApp template fees or LLM compute only. |

---

## 6. Next Steps (Awaiting Approval)

Upon approval of this discovery report and open questions:
1. Lock repository hygiene (`.gitignore` for raw ZIP/data/secrets) and scaffold backend, database, and migrations.
2. Build the rate-limited, idempotent TMS client + dual ingestion worker.
3. Implement the deterministic state machine, PII redactor, policy guardrails, and LLM adapter.
4. Build the Ops Console (live queue, takeover, metrics, cost tracking) and automated eval harness against all 300 gold conversations.
