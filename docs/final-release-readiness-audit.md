# Dellivery NDR Rescue — Final Release-Readiness Audit

**Audit Date:** 2026-12-26
**Repository:** `https://github.com/ajadon16/dellivery-ndr-rescue`
**Git Identity (verified):** `Anand Jadon <anand.it0416@gmail.com>`
**Code Changes Made:** **None** (read-only audit; nothing pushed or deployed).
**Release Verdict:** **Ready for Internal / Pilot Demo & Staging Deployment — BLOCKED for Live Production Cutover solely by external TMS sandbox `HTTP 500` (and optional cloud KMS/LLM configuration).**

---

## 1. Original Requirements Matrix (M1–M6, G1/G2, Bonus)

| ID | Requirement | Implementation Location | Verification Evidence | Remaining Limitations | Status |
|---|---|---|---|---|---|
| **M1** | Discovery note (≤2 pages, users, workflow, KPIs, risks) | `docs/discovery.md`, `docs/technical-discovery.md` | 81 lines / 1,007 words; covers all 2,000 NDR events & 300 gold conversations. | Minor: lacks a separately titled "Non-Scope" heading. | **Complete** |
| **M2** | TMS integration (poll, pagination, ≤30 RPM, retry/backoff, `429 Retry-After`, `5xx`, idempotency, uncertain writes, pincode check) | `backend/app/tms_client.py`, `backend/app/ingestion.py`, `backend/app/worker.py`, `backend/app/service.py` | Verified via mocked transport (`test_tms_client.py`, `test_p0_p1_regressions.py`, `test_p2_security_and_concurrency.py`, S1–S8). `FOR UPDATE SKIP LOCKED` + atomic CAS prevents multi-worker duplicate POSTs. Redis distributed rate limiter (`<=30 RPM`). | Live TMS sandbox provisioning returns `HTTP 500`; live schemas & `Idempotency-Key` TTL remain unverified. | **Complete (Mocked) / Blocked (Live)** |
| **M3** | Conversation agent (5 reasons, EN/HI/Hinglish/TA, structured extraction, confirm before write, pincodes/landmarks, slots, prepaid, refusal, abuse, redirect, 1 reminder → escalate, stop after opt-out) | `backend/app/engine.py`, `backend/app/scheduling.py`, `backend/app/guardrails.py` | **300 / 300 (100.0%)** hardened gold eval (no Hinglish pre-seeding, exact `day_offset`, promise scan, real `no_reply` scheduler). **28 / 28 (100.0%)** separate unseen adversarial set. | Optional `ExternalLLMAdapter` is a safe no-op stub (deterministic-first works without key). | **Complete** |
| **M4** | TMS write-back & per-shipment timeline | `backend/app/service.py`, `backend/app/models.py` | Walkthrough steps 5–8 verified `POST /v1/shipments/{awb}/address` (mocked) → `RESOLVED`, `tms_timeline_json` populated (`len=3`), opt-out synced (mocked), `UNCERTAIN_WRITE` reconciled. | Live TMS write-back blocked by external `HTTP 500`. | **Complete (Mocked) / Blocked (Live)** |
| **M5** | Operations console (live list, search/filters, chat history, timeline, human takeover/pause/release, metrics, failed/uncertain TMS ops) | `frontend/src/App.tsx`, `frontend/src/api.ts`, `backend/app/main.py` | Live Docker stack verified: real Postgres metrics (`contacted`, `resolved`, `rescued_pct`, `median_time_to_resolve_minutes`), search, state/reason/outcome filters, timeline, Audit Log tab, TMS Ops tab, takeover/release. | Zero static/fabricated numbers. Auth header stored in `sessionStorage`. | **Complete** |
| **M6** | Safety (PII masking, no phones/addresses in AI logs, no promises, `STOP`, abuse, confirm before write) | `backend/app/security.py`, `backend/app/guardrails.py`, `backend/app/auth.py` | `PIIRedactingFilter`, `mask_address_display()`, opt-out `OptOutRegistry`, HI/Hinglish/TA promise blocker, `403` blocking agent reply after `STOP`, `test_p2_security_and_concurrency.py`. | Column-level DB encryption at rest (KMS/Fernet) deferred to cloud deployment. | **Complete** |
| **G1 / G2** | Not defined in original supplied pilot pack files | — | Verified absent from `README.md`, `client_brief.md`, `kickoff_transcript.md`. | No requirements fabricated. | **Not Specified** |
| **Bonus** | Cost ledger (Actual vs Estimated INR, ≤₹10/rescue tracking), multilingual eval harness, interactive simulator | `backend/app/cost.py`, `backend/app/eval_harness.py`, `frontend/src/App.tsx` | Prorated infra cost, zero fabricated figures, `cost_per_rescued=null` when 0 rescued. | Simulator shares hardcoded phone `9000000000` (see Section 2 note). | **Complete** |

---

## 2. End-to-End Application Walkthrough (Mocked TMS)

Executed against real FastAPI routes (`TestClient`), SQLAlchemy DB, and `httpx.MockTransport` (**clearly mocked — NOT live TMS**):

| Step | Action | Observed Result |
|---|---|---|
| 1–2 | `POST /api/simulator/cases` (`ADDRESS_ISSUE`, EN, Bengaluru) | `HTTP 200`, `state=OUTREACH_SENT` |
| 3–4a | Reply with invalid 5-digit pincode (`56003`) | `HTTP 200`, `decision=address_pincode_rejected`, `state=AWAITING_DETAILS` |
| 3–4b | Reply with corrected 6-digit pincode (`560038`) | Mock `GET /v1/pincodes/560038` (`200`), `decision=address_update`, `state=CONFIRM_PENDING` |
| 5–6 | Reply `"Yes, correct"` | Mock `POST /v1/shipments/{awb}/address` (`200`), `state=RESOLVED`, `tms_status=SUCCEEDED`, `posts=1` |
| 7–8 | `GET /api/cases/{awb}` (`ops` role) | `state=RESOLVED`, `outcome=address_update`, `timeline_len=3`, `address_line1="***, Shanti Apt"` (masked) |
| 9 | `GET /api/overview` | `total=1`, `contacted=1`, `resolved=1`, `rescued_pct=100.0`, `ttr=0.0` (real persisted calculation) |
| 10 | Human takeover (`Fatima`) + customer reply | `HTTP 200`, `decision=human_takeover_active` (bot paused) |
| 11 | Tamil opt-out (`எனக்கு திரும்ப கால் பண்ண வேண்டாம்`) + agent reply | Mock `POST .../opt-out` (`200`), `state=OPTED_OUT`, `tms=SUCCEEDED`, agent message **`HTTP 403`** |
| 12 | No-reply reminder & escalation (fresh phone `9888877777`) | `+16m`: `reminders_sent=1`; `+21m`: `reminders_sent=0`; `+46m`: `escalations=1`, `final_state=ESCALATED` |

**Notable observation (non-blocking simulator quirk):** `POST /api/simulator/cases` uses a hardcoded phone `"9000000000"`. Once one simulated case triggers `STOP`, global `OptOutRegistry` suppression correctly prevents outreach on subsequent simulated cases sharing that phone. In production, every real customer has a distinct phone number.

---

## 3. Security Release Review

- **Production startup guard:** Verified (`test_production_startup_rejects_insecure_config`) — refuses startup in `APP_ENV=production` if `SECRET_KEY` is default/short, `AUTH_ENABLED=false`, or `OPS_API_KEY`/`ADMIN_API_KEY` missing.
- **API Auth & RBAC:** Verified — `401` missing key, `403` invalid key, `403` `ops` calling `admin` endpoints (`/api/tms/poll`, `/api/eval/run`, `/api/cases/{awb}/retry-tms`).
- **CORS:** Verified — wildcard `*` stripped automatically in `Settings.cors_origin_list`.
- **PII Masking & Logs:** Verified — `PIIRedactingFilter` strips phones, emails, Bearer tokens, API keys; `mask_address_display()` masks house/flat prefix for non-admin callers.
- **Eval endpoint protection:** Verified — `POST /api/eval/run` returns `403` unless `ENABLE_EVAL_ENDPOINTS=true` and `admin` key is presented.

---

## 4. Repository & Deployment Review

- **Sensitive files tracked in Git:** **`0`** (checked via `git ls-files` against `.env`, `.zip`, `ndr_events.jsonl`, `sample_conversations.jsonl`, `.db`, `.sqlite`, `.pem`, `.key`).
- **Git identity:** `Anand Jadon <anand.it0416@gmail.com>` (unchanged).
- **Docker Compose stack (live):** All 5 containers healthy/running (`postgres` healthy, `redis` healthy, `backend` healthy on `8001`, `worker` running with zero errors, `frontend` on `3000`).
- **Database migrations:** `alembic current` → `0001_initial_schema (head)`.
- **Nginx routing (verified live):** `/api/`, `/webhooks/`, `/health`, and `/ready` proxy cleanly to FastAPI (not SPA HTML).
- **Automated suite:** `28 passed, 1 warning in 32.55s`.

---

## 5. Live TMS Sandbox Status (External Blocker)

Re-checked during this final audit:
- `GET https://d2fx6o52qv8n2b.cloudfront.net/` → **`HTTP 200`** (1,034 bytes, plain-text docs)
- `POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants` → **`HTTP 500 | {"error":{"code":"INTERNAL","message":"Unexpected error"}}`**

No tenant key exists, no live authenticated TMS call was fabricated, and live TMS remains clearly marked unavailable in both API (`/health` → `tms_configured: false`) and Ops Console badge.

---

## 6. Post-Audit Release Checklist

1. **Before pushing to GitHub:** User approval required; stage and commit only tracked source/doc files (raw ZIP & `.env` remain gitignored).
2. **When TMS sandbox recovers:** Provision tenant key into `.env` (`TMS_API_KEY`), run live smoke test on `GET /v1/ndr`, `GET /v1/pincodes/{pincode}`, all 5 write endpoints, and duplicate `Idempotency-Key` replay.
3. **Before live production traffic:** Set `APP_ENV=production`, strong `SECRET_KEY` (≥24 chars), `AUTH_ENABLED=true`, `OPS_API_KEY`, `ADMIN_API_KEY`, explicit `CORS_ORIGINS`, TLS termination, and optional KMS column encryption for `address_line1`.
