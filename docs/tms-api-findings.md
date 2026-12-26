# TMS Sandbox API — Live Inspection Findings

**Endpoint Base URL:** `https://d2fx6o52qv8n2b.cloudfront.net/`  
**Inspected:** 2026-12-26

## 1. Documentation Endpoint (`GET /`) — Verified

Returned HTTP `200` (1,034 bytes, plain text) documenting:
- Auth: `Authorization: Bearer <key>`
- Tenant creation: `POST /v1/sandbox/tenants` `{"name"}`
- Rate limit: `30 requests/min/key` (`429 + Retry-After`)
- Flaky behavior: retry `5xx`
- Endpoints:
  - `GET /v1/ndr?status=open|closed&page=1&per_page=50` (and `?awb=`)
  - `GET /v1/shipments/{awb}`
  - `POST /v1/shipments/{awb}/reattempt` `{"date":"YYYY-MM-DD","slot":"morning|afternoon|evening","note"}`
  - `POST /v1/shipments/{awb}/address` `{"line1","landmark","city","pincode"}`
  - `POST /v1/shipments/{awb}/payment-mode` `{"mode":"prepaid"}`
  - `POST /v1/shipments/{awb}/rto` `{"reason"}`
  - `POST /v1/shipments/{awb}/opt-out` `{}`
  - `GET /v1/pincodes/{pincode}`
  - `POST /v1/webhooks` `{"url"}`
  - `POST /v1/sandbox/ndr` `{"reason_code","language","customer_name"}`
- Write calls accept `Idempotency-Key` header.
- Re-attempt dates: today to +3 days ahead (IST), excluding Sundays.

## 2. Live Tenant Provisioning Probe (`POST /v1/sandbox/tenants`) — Verified Error Payload

4 consecutive attempts (with backoff `2s, 4s, 6s, 8s`) with `{"name":"dellivery-ndr-rescue-pilot"}` returned:

- **HTTP Status:** `500 Internal Server Error`
- **Actual Error JSON Shape:**
  ```json
  {"error":{"code":"INTERNAL","message":"Unexpected error"}}
  ```

### Impact & Safe Handling
- Because the sandbox tenant endpoint returned `500` during provisioning, **no Bearer key was saved** and **live success response schemas for authenticated endpoints could not be verified yet**.
- We have **not** fabricated any TMS success payloads.
- Our `TMSClient` (`backend/app/tms_client.py`) parses the verified `{"error": {"code", "message"}}` format, enforces a 25 RPM token-bucket rate limiter, retries `429` (`Retry-After`) and `5xx` with exponential backoff, and sends deterministic `Idempotency-Key` headers on every write.
- When `TMS_API_KEY` is not yet configured, confirmed shipment actions stay safely queued in `tms_operations` (`status = AWAITING_TMS`) and **never** report fake success to the customer.

### Next Step When Sandbox Recovers
Re-run tenant provisioning, store `TMS_API_KEY` in `.env` (never committed), and run a live smoke test across:
1. `GET /v1/ndr?status=open&page=1&per_page=50`
2. `GET /v1/pincodes/{pincode}` (valid + invalid)
3. `POST /v1/sandbox/ndr` + all 5 write endpoints with repeated `Idempotency-Key` replay checks.
