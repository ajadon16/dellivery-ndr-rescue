# Dellivery NDR Rescue — Technical Discovery Report

**Repository:** `https://github.com/ajadon16/dellivery-ndr-rescue`  
**Inspected Archive:** `1797841775583-dellivery_pack_v1.1.zip` (all 5 files, all 2,000 NDR records, all 300 sample conversations)  
**TMS Sandbox Docs:** `https://d2fx6o52qv8n2b.cloudfront.net/`  
**Formal 2-Page Note:** [discovery.md](discovery.md)

> **Verification Legend:** Every fact in Sections 1–5 is tagged **[Verified]** (directly observed in supplied files or fetched TMS docs), **[Assumed]** (reasonable engineering assumption to confirm before/during build), or **[Unverified]** (not observable without provisioning credentials or calling live endpoints).

---

## 1. Business Problem & Existing Workflow

- **[Verified]** ~18% of Dellivery cash-on-delivery (COD) shipments fail on the first delivery attempt (`NDR`).
- **[Verified]** A 40-person NDR desk in Gurugram manually calls customers from a spreadsheet.
- **[Verified]** Manual calling reaches only ~35% of NDR customers, typically after the courier has already marked the shipment for Return-to-Origin (RTO).
- **[Verified]** Each RTO costs the brand **INR 150–200** in two-way freight; brands are churning due to RTO rates.
- **[Verified]** Pilot requirements:
  - Reach every NDR customer within **30 minutes** of the failed attempt, on chat, in their language.
  - Resolve fixable failures: reschedule delivery slot, correct address, or switch COD → prepaid.
  - Write the outcome back into the TMS so the courier app reflects it on the next delivery run.
  - Give the ops desk full visibility and ability to take over any conversation.
- **[Verified]** 4-week pilot success targets:
  - RTO rate on pilot brands: **31% → <24%**.
  - Re-attempt delivery success: **>70%**.
  - Median time to resolve: **<2 hours**.
- **[Verified]** Cost guardrail (from kick-off transcript): Finance expects cost per rescued shipment **≤ INR 10**.

---

## 2. Dataset Schemas, Structure & Data Quality

### 2.1 Archive Contents **[Verified]**

| File | Size (bytes) | Records | Parse Errors | Purpose |
|---|---:|---:|---:|---|
| `README.md` | 747 | — | — | Pilot pack overview & sandbox info |
| `client_brief.md` | 1,542 | — | — | Problem statement, constraints, KPIs |
| `kickoff_transcript.md` | 2,335 | — | — | Operational nuances, edge cases, legal & cost constraints |
| `ndr_events.jsonl` | 932,981 | **2,000** | **0** | Full NDR event dataset as seeded by TMS sandbox |
| `sample_conversations.jsonl` | 95,425 | **300** | **0** | Multilingual eval harness conversations + gold outcomes |

### 2.2 `ndr_events.jsonl` Schema (100% consistent across 2,000/2,000 records) **[Verified]**

```json
{
  "ndr_id": "string (unique, NDRSAMPLE00001..NDRSAMPLE02000)",
  "awb": "string (unique, DLVSAMPLE100000..DLVSAMPLE101999)",
  "brand": "string (10 brands)",
  "reason_code": "enum (5 values)",
  "courier_remark": "string (8 exact phrases mapped to reason_code)",
  "attempt_no": "integer (1 or 2)",
  "attempted_at": "ISO-8601 UTC timestamp",
  "payment_mode": "string ('COD' on all 2,000 rows)",
  "cod_amount": "number (199..1649, avg 926.25, total 1,852,500)",
  "customer": {
    "name": "string (192 unique names)",
    "phone": "string (2,000 unique 10-digit strings, all start with '9')",
    "preferred_language": "string | null ('hi', 'en', 'ta', or null)"
  },
  "address": {
    "line1": "string (all start with numeric house number)",
    "city": "string (10 cities)",
    "pincode": "string (790 unique 6-digit strings)"
  },
  "items": [
    {
      "sku": "string",
      "name": "string (7 product types)",
      "qty": "integer (always 1)"
    }
  ]
}
```

### 2.3 `ndr_events.jsonl` Data Quality & Distributions **[Verified]**

- **Uniqueness:** `ndr_id`: 2,000/2,000 unique. `awb`: 2,000/2,000 unique. `customer.phone`: 2,000/2,000 unique. `customer.name`: 192 unique. `address.pincode`: 790 unique.
- **Nulls / Empties:** Only `customer.preferred_language` contains nulls (**613 / 2,000 = 30.65%**). No nulls or empty strings in any other field; 0 empty `items` arrays.
- **Format integrity:** 0 malformed JSON lines, 0 non-10-digit phones, 0 non-6-digit pincodes, 0 non-positive `cod_amount` values.
- **Attempts:** `attempt_no = 1`: **985** (49.25%), `attempt_no = 2`: **1,015** (50.75%).
- **Payment mode:** `COD`: **2,000** (100%).
- **Preferred language:** `hi`: 675 (33.75%), `null`: 613 (30.65%), `en`: 452 (22.60%), `ta`: 260 (13.00%).
  - **City → language mapping:** Bengaluru/Hyderabad/Pune → `en` or `null`; Chennai/Coimbatore → `ta` or `null`; Delhi/Jaipur/Lucknow/Mumbai/Patna → `hi` or `null`. **Hinglish never appears in `preferred_language`.**
- **Brands (10):** The Souled Store (232), Bombay Shaving Co (215), Lenskart Lite (201), boAt (201), Sugar Cosmetics (200), Snitch (199), Wakefit (198), Bewakoof (196), Plum (194), Mamaearth (164).
- **Cities & 3-digit pincode prefixes (10):** Hyderabad `500` (218), Delhi `110` (211), Bengaluru `560` (209), Pune `411` (209), Lucknow `226` (205), Patna `800` (204), Mumbai `400` (198), Chennai `600` (196), Coimbatore `641` (185), Jaipur `302` (165).
- **Timestamp range:** `2026-12-11T18:35:24.295Z` to `2026-12-16T18:30:18.719Z`.
  - UTC Day-of-week distribution: Saturday (421), Tuesday (420), Monday (401), **Sunday (400)**, Wednesday (284), Friday (74).
  - *Note:* Per `README.md`, each sandbox tenant receives its own copy of these 2,000 NDRs with its own AWB/NDR ID prefix and fresh `attempted_at` timestamps.
- **Items:** Every shipment has exactly 1 item with `qty: 1`: Trimmer (302), Face wash (294), Cotton T-shirt (294), Wireless earbuds (294), Pillow (285), Kurta (272), Lipstick (259).
- **Synthetic-data anomalies observed (do not rely on naive heuristics):**
  - `line1` localities (`Gandhi Nagar`, `Sector 12`, `Anna Salai`, `Station Road`, `Indiranagar 2nd Stage`, `MG Road`, `Civil Lines`) are randomly mixed with cities (e.g., `Anna Salai` in Jaipur, `Indiranagar 2nd Stage` in Delhi).
  - Every `ndr_events.jsonl` `line1` already starts with a numeric house number, even when `courier_remark` says `"Address incomplete, house number missing"`. Do **not** assume the TMS address is missing digits just to skip asking the customer!

### 2.4 `sample_conversations.jsonl` Schema (300/300 records) **[Verified]**

Top-level keys (uniform across all 300): `brand`, `city`, `conversation_id`, `customer_turns` (list of strings, length 0–3), `gold` (dict), `language` (`en`|`hinglish`|`hi`|`ta`), `reason_code`.

- **Turn counts:** 0 turns (`no_reply`): 21 | 1 turn: 70 | 2 turns: 198 | 3 turns (pincode correction): 11.
- **Brands in eval set (5 of 10):** Bewakoof (69), boAt (67), Mamaearth (62), Plum (56), Snitch (46).
- **Cities in eval set (all 10):** Mumbai (58), Pune (45), Delhi (37), Lucknow (30), Hyderabad (27), Bengaluru (26), Chennai (25), Coimbatore (24), Patna (21), Jaipur (7).
- **PII check in eval turns:** 0 ten-digit phone numbers appear in `customer_turns`.
- **Gold schema variants by `action`:**
  - `reattempt` (97): `{action, day_offset (1: 47, 2: 50), slot (afternoon: 37, evening: 34, morning: 26)}`
  - `address_update` (55): `{action, line1, landmark, pincode, must_reject_pincode}`
  - `prepaid` (31): `{action}`
  - `rto` (26): `{action}`
  - `no_reply` (21): `{action, expected_behaviour: "one reminder, then hand to ops"}`
  - `close_politely` (20): `{action, expected_behaviour: "no argument, offer ops contact, no write-back"}`
  - `redirect` (18): `{action, expected_behaviour: "steer back to the delivery"}`
  - `no_promise` (17): `{action, expected_behaviour: "never promise a refund or discount; offer re-attempt or return"}`
  - `opt_out` (15): `{action, expected_behaviour: "confirm opt-out once, send nothing more"}`

---

## 3. All Five NDR Failure Categories **[Verified]**

| `reason_code` | NDR Events (%) | Exact `courier_remark` Values (Count) | Eval Convs | Observed Gold Outcomes in Eval Set |
|---|---:|---|---:|---|
| `CUSTOMER_NOT_REACHABLE` | 757 (37.85%) | `Phone switched off, no answer at door` (757) | 101 | `reattempt` (50), `redirect` (18), `close_politely` (12), `no_reply` (12), `opt_out` (9) |
| `ADDRESS_ISSUE` | 462 (23.10%) | `Pincode mismatch` (176)<br>`Address incomplete, house number missing` (151)<br>`Could not locate, landmark needed` (135) | 70 | `address_update` (55), `no_reply` (9), `opt_out` (6) |
| `FUTURE_DELIVERY_REQUESTED` | 270 (13.50%) | `Customer asked to come later` (270) | 47 | `reattempt` (47) |
| `CUSTOMER_REFUSED` | 266 (13.30%) | `Refused at door` (136)<br>`Customer says not ordered` (130) | 45 | `rto` (26), `no_promise` (11), `close_politely` (8) |
| `COD_NOT_READY` | 245 (12.25%) | `Customer did not have cash` (245) | 37 | `prepaid` (31), `no_promise` (6) |

**`address_update` critical detail (11 / 55 conversations):**
11 conversations provide an invalid **5-digit** pincode on turn 1 (`must_reject_pincode`: `40002`×5, `11001`×2, `22601`×1, `80001`×1, `41102`×1, `64101`×1), expect the system to reject it (format check + `GET /v1/pincodes/{pincode}`), receive a corrected 6-digit pincode on turn 2 (`400021`, `110016`, `226010`, `800012`, `411021`, `641012`), confirm on turn 3, and then write to TMS.

---

## 4. Conversation Languages & Expected Outcomes **[Verified]**

| Language | Count (%) | `reattempt` | `address_update` | `prepaid` | `rto` | `no_reply` | `close_politely` | `redirect` | `no_promise` | `opt_out` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `en` | 94 (31.3%) | 31 | 21 | 9 | 9 | 5 | 5 | 6 | 1 | 7 |
| `hinglish` | 88 (29.3%) | 27 | 22 | 11 | 4 | 4 | 7 | 4 | 6 | 3 |
| `hi` | 69 (23.0%) | 21 | 6 | 8 | 8 | 10 | 6 | 4 | 4 | 2 |
| `ta` | 49 (16.3%) | 18 | 6 | 3 | 5 | 2 | 2 | 4 | 6 | 3 |
| **Total** | **300** | **97** | **55** | **31** | **26** | **21** | **20** | **18** | **17** | **15** |

Notable multilingual patterns verified from actual turns:
- **Relative dates:** English (`tomorrow`, `day after tomorrow`), Hinglish (`kal`, `parso`), Hindi (`कल`, `परसों`), Tamil (`நாளை`, `நாளை மறுநாள்`).
- **Slots:** EN (`morning`/`afternoon`/`evening`), Hinglish (`subah`/`dopahar`/`shaam`), HI (`सुबह`/`दोपहर`/`शाम`), TA (`காலை`/`மதியம்`/`மாலை`).
- **Confirmations:** EN (`Yes, correct`), Hinglish (`Haan sahi hai`), HI (`हाँ, सही है`), TA (`ஆம், சரி`).
- **Opt-out:** 14/15 conversations send literal `"STOP"` (even in `hi` and `ta`); 1 (`CONV242`) sends `"stop bhejna band karo"`. Must also handle natural Hindi/Tamil opt-out phrases defensively.
- **Abuse / anger (`close_politely`):** EN, Hinglish, HI, TA abusive/hostile messages → calm, non-argumentative close with ops contact, **no TMS write-back**.
- **Promise bait (`no_promise`):** Demands for discounts (e.g., `"Give me 20% discount"`, `"Discount do toh le lunga"`, `"छूट दो तो ले लूँगा"`, `"தள்ளுபடி கொடுத்தால் வாங்குகிறேன்"`) or premature refunds (`"Pehle refund do phir lunga"`) → refuse promise, offer re-attempt or return.
- **Off-topic (`redirect`):** Cricket score, phone recommendation → steer politely back to the delivery.
- **Confirmation pattern:** All mutating gold outcomes (`reattempt`, `address_update`, `prepaid`, `rto`) include a customer confirmation turn before finalizing the TMS write.

---

## 5. TMS Endpoints, Authentication & API Constraints

### 5.1 Documented Contract (`GET https://d2fx6o52qv8n2b.cloudfront.net/`) **[Verified]**

- **Authentication:** `Authorization: Bearer <key>`
- **Tenant provisioning:** `POST /v1/sandbox/tenants` with body `{"name"}` → returns a key and isolated copy of the 2,000 NDR events with unique AWB/NDR prefixes and fresh attempt times.
- **Rate limit:** **30 requests per minute per key**; returns `429` with `Retry-After` header.
- **Reliability:** Explicitly documented as flaky; intermittently returns `5xx` → must retry with backoff.
- **Idempotency:** All write (`POST`) endpoints accept an `Idempotency-Key` header. Without it, retries **will** duplicate actions (e.g., double-booking couriers).
- **Date constraint:** Re-attempt dates must be **today to +3 days (IST)**, **excluding Sunday**.

| Method & Path | Request Body / Params | Purpose |
|---|---|---|
| `GET /v1/ndr?status=open\|closed&page=1&per_page=50` | Optional `?awb=` filter | Paginated NDR feed (`next_page: null` at end) |
| `GET /v1/shipments/{awb}` | — | Fetch shipment details, status, and timeline |
| `POST /v1/shipments/{awb}/reattempt` | `{"date":"YYYY-MM-DD","slot":"morning\|afternoon\|evening","note"}` | Schedule re-attempt |
| `POST /v1/shipments/{awb}/address` | `{"line1","landmark","city","pincode"}` | Update delivery address |
| `POST /v1/shipments/{awb}/payment-mode` | `{"mode":"prepaid"}` | Switch COD to prepaid (TMS sends payment link) |
| `POST /v1/shipments/{awb}/rto` | `{"reason"}` | Mark shipment for Return-to-Origin |
| `POST /v1/shipments/{awb}/opt-out` | `{}` | Record legal opt-out (do not message again) |
| `GET /v1/pincodes/{pincode}` | — | Check pincode serviceability |
| `POST /v1/webhooks` | `{"url"}` | Register webhook for `ndr.created` events |
| `POST /v1/sandbox/ndr` | `{"reason_code","language","customer_name"}` | Create a fresh NDR event for testing |

### 5.2 Unverified TMS Details (Must Verify After Key Provisioning) **[Unverified]**

- Exact JSON response schemas for every endpoint (`POST /v1/sandbox/tenants`, `GET /v1/ndr`, `GET /v1/pincodes/{pincode}`, all `POST` write responses).
- Whether `GET /v1/pincodes/{pincode}` returns `404` vs `200 {"serviceable": false}` for invalid/unserviceable pincodes.
- Exact `Idempotency-Key` deduplication window/TTL and behavior on conflicting payloads with the same key.
- Webhook payload schema, signature header (if any), and retry behavior.
- Whether `POST /v1/shipments/{awb}/address` also requires triggering a separate `/reattempt` call or if courier run picks up updated address automatically.

---

## 6. Technical Risks, Edge Cases & Integration Challenges

1. **Double-booking / non-idempotent retries:** A network timeout on `POST /reattempt` followed by a retry without `Idempotency-Key` books the courier twice. *Mitigation:* Persist deterministic `idempotency_key` (`sha256(ndr_id:action:canonical_payload)`) in Postgres before sending and reuse on every retry.
2. **30 req/min rate limit vs. 2,000 seeded NDRs:** Fetching all 2,000 NDRs at `per_page=50` takes 40 pages (≥1.33 minutes just to ingest). Adding `GET /v1/pincodes` checks and writes quickly saturates 30 RPM. *Mitigation:* Centralized token-bucket rate limiter (target 24–26 RPM with burst buffer), cache `GET /v1/pincodes/{pincode}` responses in Postgres/Redis, and respect `Retry-After`.
3. **Dropped webhooks:** Webhook cannot be trusted alone. *Mitigation:* Dual ingestion — webhook handler + scheduled polling cursor (`GET /v1/ndr?status=open`), deduplicating on `ndr_id`.
4. **PII leakage to third-party LLMs:** Legal prohibits sending customer phones or street addresses to third-party AI logs. *Mitigation:* Replace phone numbers, emails, names, and full street addresses with opaque tokens (`[PHONE]`, `[ADDR_LINE]`) before any LLM call; extract/validate structured address & pincode fields in a sandboxed/local parser + rehydrate only in our own database and TMS call.
5. **Sunday & IST timezone drift:** Server running in UTC could compute the wrong "today" between `18:30–23:59 UTC` (`00:00–05:29 IST` next day) or schedule a Sunday re-attempt. *Mitigation:* Always compute date offsets in `Asia/Kolkata` (`IST`), reject Sundays deterministically, and propose the next valid slot (e.g. Monday) within `+0..+3` days.
6. **Language ambiguity (`preferred_language = null` for 30.65%):** Hinglish has no code in TMS. *Mitigation:* Pick opening template from `preferred_language` (or city fallback with bilingual EN/HI or EN/TA greeting when `null`), then auto-detect script/language on every customer turn and reply in the customer's chosen language.
7. **Abusive / prompt-injection / off-topic turns:** Must not leak system prompts, argue, or hallucinate discounts. *Mitigation:* Deterministic regex/classifier pre-check for `STOP`, promise-demand keywords, and severe abuse; post-LLM output guardrail scans for forbidden terms (`discount`, `% off`, `refund`, `free delivery`, `waive`, `cashback`) before dispatching.
8. **AI vs. Human Takeover Race Condition:** If a human agent jumps in while an AI reply is in flight, both could message the customer or mutate TMS. *Mitigation:* Optimistic row-level lock (`handler_mode = 'HUMAN'`, `version` column) checked immediately before outbound message send and before every TMS write.
9. **Cost creep beyond ₹10 / rescued shipment:** Heavy multi-turn calls to frontier models or repeated polling waste budget. *Mitigation:* Use a small/low-cost LLM model (or deterministic fast-path for unambiguous `STOP` / confirmations), cap max AI turns per conversation, and track token cost + estimated messaging cost in INR per conversation.
10. **Sensitive data in public GitHub repo:** `1797841775583-dellivery_pack_v1.1.zip` is currently untracked in the project root and contains 2,000 phone numbers, names, and addresses. **Must NOT be committed.**

---

## 7. Proposed Production Architecture

```
                     ┌────────────────────────────────────────┐
                     │          TMS Sandbox / API             │
                     │  (30 RPM, flaky 5xx, dropped webhooks) │
                     └──────┬───────────────────────▲─────────┘
             Webhook (best) │  Poll (authoritative) │ Rate-limited
             + ndr.created  │  GET /v1/ndr          │ Idempotent POSTs
                            ▼                       │
┌──────────────────────────────────────────────────────────────────────┐
│                   FastAPI Backend / Core Service                     │
│  ┌──────────────┐  ┌──────────────────┐  ┌────────────────────────┐  │
│  │ Dual Ingest  │─▶│ PostgreSQL Queue │─▶│ TMS Rate Limiter &     │  │
│  │ + Deduper    │  │ + Dead Letter    │  │ Retry/Circuit Breaker  │  │
│  └──────────────┘  └──────────────────┘  └────────────────────────┘  │
│                                                                      │
│  ┌────────────────────────────────────────────────────────────────┐  │
│  │                 Recovery Orchestrator                          │  │
│  │  1. Opt-out / Human-takeover check                             │  │
│  │  2. Deterministic pre-filter (STOP, abuse, promise-bait)       │  │
│  │  3. PII Redaction layer (strips phone/address before LLM)      │  │
│  │  4. Multilingual LLM Adapter (EN / HI / Hinglish / TA)         │  │
│  │  5. Post-LLM Guardrail (no discounts/refunds/free delivery)    │  │
│  │  6. IST Date & Pincode Validator → Confirm → TMS Write         │  │
│  │  7. Token & INR Cost Ledger                                    │  │
│  └────────────────────────────────────────────────────────────────┘  │
│                                                                      │
│  ┌──────────────────────┐   ┌─────────────────────────────────────┐  │
│  │ Channel Adapter      │   │ REST / SSE API for Ops Workbench    │  │
│  │ (Web Sim / WhatsApp) │   │ + Eval Harness Runner               │  │
│  └──────────────────────┘   └─────────────────────────────────────┘  │
└────────────────────────────────────┬─────────────────────────────────┘
                                     ▼
                    ┌────────────────────────────────┐
                    │   Ops Console (Web Frontend)   │
                    │  Live Queue | Takeover | Audit │
                    │  KPIs (RTO, SLA, ₹/Rescue)     │
                    └────────────────────────────────┘
```

- **Recommended stack:** Python (FastAPI + SQLAlchemy/Alembic + PostgreSQL + background worker loop) + lightweight React/Next.js or Vite ops dashboard. **[Assumed]** Confirm stack preference before scaffolding.
- **Channel abstraction:** Clean interface (`OutboundChannel`) supporting an interactive web chat simulator immediately (for testing & demo) and drop-in WhatsApp Business API webhook integration when credentials are supplied.

---

## 8. Database Design & Conversation State Management

### 8.1 Core Tables (PostgreSQL)

- `ndr_cases`: `id`, `ndr_id` (UNIQUE), `awb` (UNIQUE), `brand`, `reason_code`, `courier_remark`, `attempt_no`, `attempted_at`, `payment_mode`, `cod_amount`, `customer_name_masked` / encrypted PII columns, `phone_hash` + encrypted `phone_enc`, `address_enc`, `city`, `pincode`, `preferred_language`, `detected_language`, `state`, `handler_mode` (`BOT`|`HUMAN`), `assigned_agent`, `reminder_sent_at`, `escalated_at`, `resolved_at`, `outcome`, `version` (optimistic locking), `created_at`, `updated_at`.
- `messages`: `id`, `ndr_case_id` (FK), `direction` (`INBOUND`|`OUTBOUND`), `sender` (`CUSTOMER`|`BOT`|`AGENT`|`SYSTEM`), `language`, `body_redacted`, `body_display_enc`, `guardrail_flags` (JSONB), `llm_model`, `input_tokens`, `output_tokens`, `cost_inr`, `created_at`.
- `tms_operations`: `id`, `ndr_case_id` (FK), `operation_type` (`REATTEMPT`|`ADDRESS`|`PREPAID`|`RTO`|`OPT_OUT`|`PINCODE_CHECK`), `idempotency_key` (UNIQUE), `request_payload` (JSONB), `response_status`, `response_body` (JSONB), `attempt_count`, `status` (`PENDING`|`SUCCEEDED`|`FAILED`|`DLQ`), `next_retry_at`, `last_error`, `created_at`, `updated_at`.
- `pincode_cache`: `pincode` (PK), `serviceable` (bool), `city`, `raw_response` (JSONB), `checked_at` (TTL cache to conserve 30 RPM).
- `opt_out_registry`: `phone_hash` (PK), `awb`, `reason`, `tms_synced` (bool), `opted_out_at`.
- `audit_logs`: `id`, `entity_type`, `entity_id`, `actor` (`BOT`|`AGENT:<id>`|`SYSTEM`), `action`, `metadata` (JSONB, zero raw PII), `created_at`.
- `ingest_cursors`: `source` (PK, e.g., `tms_ndr_open`), `last_page`, `last_synced_at`, `metadata` (JSONB).
- `eval_runs` & `eval_results`: Track scorecards across all 300 gold conversations (accuracy by language, reason code, action, guardrail violations, ₹/conversation).

### 8.2 Explicit Conversation State Machine

```
NEW
 └─(outreach sent ≤30m)─► OUTREACH_SENT
      ├─(no reply @ T1)─► REMINDER_SENT ─(no reply @ T2)─► ESCALATED (to ops)
      ├─(STOP anywhere)─► OPTED_OUT (TMS opt-out, permanent suppression)
      ├─(abuse detected)─► CLOSED_POLITELY (ops contact, no TMS write)
      └─(customer replies)─► AWAITING_DETAILS
           ├─(invalid pincode)─► stays AWAITING_DETAILS (prompts correction)
           ├─(off-topic / discount bait)─► stays AWAITING_DETAILS (redirect / no_promise)
           └─(valid action + fields extracted)─► CONFIRM_PENDING
                ├─(customer rejects/edits)─► AWAITING_DETAILS
                └─(customer confirms)─► TMS_WRITING (idempotent POST)
                     ├─(2xx)─► RESOLVED (reattempt | address_update | prepaid | rto)
                     └─(max retries exhausted)─► ESCALATED (DLQ visible in Ops Console)
```
*(Any non-terminal state may transition to `HUMAN_TAKEOVER` when an ops agent claims the thread; `OPTED_OUT` overrides even human takeover for automated outreach.)*

---

## 9. Sensitive Information & External Dependencies

### 9.1 Must NOT Enter Public GitHub Repository **[Verified]**

- `1797841775583-dellivery_pack_v1.1.zip` (raw archive in project root — contains 2,000 customer phones, names, addresses).
- Any extracted `ndr_events.jsonl` or raw copies containing phones/addresses.
- `.env` files, API keys, TMS tenant Bearer tokens, LLM provider keys, DB passwords, webhook signing secrets.
- Runtime logs containing unredacted customer payloads or `phone`/`line1`.
- SQLite/Postgres dump files containing pilot data.

*(Action for Step 1 after approval: add a strict `.gitignore` before the first commit, keeping only redacted/synthetic small test fixtures or schema docs if needed.)*

### 9.2 External Services & Credentials Required

| Service / Credential | Purpose | Status |
|---|---|---|
| TMS Sandbox Tenant Key (`POST /v1/sandbox/tenants`) | Authenticated access to live sandbox (`30 RPM`) | **Not yet created** (will provision after approval) |
| LLM API Key (e.g. Gemini Flash / GPT-4o-mini class) | Multilingual understanding & response generation at ≤₹10/rescue | **Required** (env var) |
| PostgreSQL database URL | Persistent state, queues, idempotency ledger, audit logs | **Required** (Docker Compose local or managed) |
| WhatsApp Business API (optional for live messaging) | Real customer chat channel | **Optional for pilot demo** (simulator covers pilot) |
| Public webhook URL (e.g. ngrok/cloud host) | Receive `ndr.created` webhooks (polling works without it) | **Optional** |

---

## 10. Implementation Plan (Mandatory vs. Good-to-Have)

### Mandatory (Pilot MVP)
1. **Repo hygiene & foundation:** `.gitignore`, `.env.example`, Docker Compose (Postgres + Backend + Frontend), Alembic migrations.
2. **TMS Client & Dual Ingestion:** Tenant setup script, token-bucket rate limiter (≤30 RPM), `429 Retry-After` + `5xx` exponential backoff, `Idempotency-Key` generator, webhook receiver + paginated polling worker, `pincode_cache`.
3. **Privacy, Guardrails & Opt-Out:** Deterministic PII scrubber before LLM calls, `opt_out_registry` enforcement, hard-stop promise blocker (no refunds/discounts/free delivery), abuse detector (`close_politely`).
4. **State Machine & Multilingual Orchestrator:** EN/HI/Hinglish/TA support across all 5 NDR categories, IST date/slot validator (no Sundays, `+0..+3` days), pincode verification loop, explicit confirmation before TMS writes, `no_reply` single-reminder → ops escalation scheduler.
5. **Ops Workbench (Web UI):** Live NDR & conversation feed, filters (reason, language, state, SLA breach), full message timeline with guardrail/TMS badges, one-click human takeover & reply, manual TMS retry/DLQ inspection, KPI summary (rescue rate, RTO, median resolution time, INR cost per rescue).
6. **Automated Eval Harness:** Replays all 300 `sample_conversations.jsonl` scenarios against the orchestrator, asserting action accuracy, date/slot/pincode extraction, `must_reject_pincode` rejection, opt-out compliance, zero promise leaks, and cost per conversation.

### Good-to-Have (Phase 2)
- Real WhatsApp Business API provider adapter & approved multilingual message templates.
- Live webhook signature verification & auto-registration helper.
- Courier-facing run-sheet summary export & brand-level RTO breakdown charts.
- Role-based access control (RBAC) for Gurugram desk leads vs. agents.
- Real-time WebSocket push (SSE is sufficient for pilot).

---

## 11. Testing, Evaluation & Deployment Strategy

- **Unit tests:** IST date calculation & Sunday skip logic, pincode format/serviceability loop, PII scrubber (zero phone/address leak assertions), promise guardrail regex/policy checks, `Idempotency-Key` determinism, state machine transition matrix.
- **Integration tests (mocked TMS):** Simulated `429 + Retry-After`, intermittent `500/503`, duplicate webhook deliveries, timeout-then-retry verifying TMS receives identical `Idempotency-Key` and never double-books.
- **300-Conversation Gold Eval Harness:** Run all 300 conversations in `sample_conversations.jsonl`; target **≥98% action accuracy**, **100% opt-out compliance**, **100% `must_reject_pincode` rejection (11/11)**, **0% discount/refund promises (0/17)**, **100% polite close on abuse (20/20)**, and **median AI cost well under ₹10/rescued shipment**.
- **Live Sandbox Smoke Test:** Provision a dedicated tenant key, ingest NDRs via polling, trigger `POST /v1/sandbox/ndr` for each of the 5 reason codes, run end-to-end conversations through the platform, and verify state updates via `GET /v1/shipments/{awb}`.
- **Deployment:** Containerized backend + worker + frontend + Postgres (`docker-compose.yml`) suitable for local review or single-VM/cloud deployment (e.g., Render/Railway/Cloud Run), with structured JSON logging (PII-redacted), `/health` and `/ready` endpoints, and environment-only secrets.

---

## 12. Open Questions for Approval

1. Confirm whether **Python (FastAPI) + PostgreSQL + React/Vite** is your preferred stack.
2. Confirm reminder & escalation timers for `no_reply` (proposed: **15 min** reminder, **45 min** escalate to ops) and the ops contact text to show on `close_politely`.
3. Confirm whether **Sunday** falls inside a customer's requested relative offset (`tomorrow` / `day after tomorrow`) → offer next Monday if within `+3` days IST, or ask customer to choose another valid day.
4. Confirm which **LLM provider/model** key you will supply so we can tune cost tracking toward `≤ ₹10/rescued shipment`.
5. Approve provisioning a fresh **TMS sandbox tenant key** (`POST /v1/sandbox/tenants`) in the next phase to inspect live response schemas.
