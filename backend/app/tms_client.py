from __future__ import annotations

import hashlib
import json
import logging
import random
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)


def make_idempotency_key(ndr_id: str, action: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(f"{ndr_id}:{action}:{canonical}".encode("utf-8")).hexdigest()[:32]
    return f"dlv-{action.lower()}-{digest}"


class TokenBucketRateLimiter:
    """Thread-safe token bucket enforcing TMS limit (<= 30 req/min/key)."""

    def __init__(self, rate_per_minute: int = 25, capacity: int | None = None):
        self.rate_per_second = max(rate_per_minute, 1) / 60.0
        self.capacity = float(capacity if capacity is not None else min(max(rate_per_minute // 5, 1), 10))
        self.tokens = self.capacity
        self.updated_at = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self, sleep_fn=time.sleep) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = now - self.updated_at
                self.tokens = min(self.capacity, self.tokens + elapsed * self.rate_per_second)
                self.updated_at = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait_seconds = (1.0 - self.tokens) / self.rate_per_second
            sleep_fn(min(max(wait_seconds, 0.05), 5.0))


class RateLimiterUnavailableError(RuntimeError):
    """Raised when distributed Redis rate limiting is required but unavailable (fail-closed)."""


class RedisRateLimiter:
    """
    Distributed fixed-window rate limiter backed by Redis so multiple worker
    processes share the <=30 RPM TMS quota per tenant/API key.
    Fails closed (raises RateLimiterUnavailableError) when Redis is unreachable
    or fails commands, preventing uncoordinated per-process quota overruns.
    """

    def __init__(self, redis_url: str, key_scope: str, rate_per_minute: int = 25, redis_client=None):
        self.rate_per_minute = max(1, min(rate_per_minute, 30))
        self.key_prefix = f"dlv:tms_rl:{hashlib.sha256(key_scope.encode('utf-8')).hexdigest()[:12]}"
        self._redis = redis_client
        if self._redis is None:
            try:
                import redis as redis_lib  # type: ignore

                self._redis = redis_lib.Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=1)
            except Exception as exc:
                self._redis = None
                self._init_error = str(exc)
        else:
            self._init_error = ""

    def acquire(self, sleep_fn=time.sleep) -> None:
        if self._redis is None:
            raise RateLimiterUnavailableError("Redis rate limiter is not initialized.")
        while True:
            minute_bucket = int(time.time() // 60)
            redis_key = f"{self.key_prefix}:{minute_bucket}"
            try:
                pipe = self._redis.pipeline()
                pipe.incr(redis_key, 1)
                pipe.expire(redis_key, 70)
                count, _ = pipe.execute()
                if int(count) <= self.rate_per_minute:
                    return
                wait_s = max(60.0 - (time.time() % 60.0), 0.25)
                sleep_fn(min(wait_s, 5.0))
            except RateLimiterUnavailableError:
                raise
            except Exception as exc:
                raise RateLimiterUnavailableError(
                    f"Redis rate limiter command failed: {type(exc).__name__}"
                ) from exc


@dataclass
class TMSResponse:
    ok: bool
    status_code: int
    data: dict[str, Any]
    attempts: int
    error_code: str | None = None
    error_message: str | None = None
    uncertain: bool = False  # True when a mutating write may have succeeded but response was lost


class TMSClient:
    """
    Production-grade client for Dellivery TMS API:
    - Bearer auth (never logged)
    - Token-bucket rate limiter (default 25 RPM, safely below 30 RPM limit)
    - Respects 429 Retry-After header
    - Retries intermittent 5xx and transient connection errors with exponential backoff + jitter
    - Marks mutating POST timeouts as uncertain=True so caller reconciles via GET /v1/shipments/{awb}
    - Sends Idempotency-Key on every mutating POST
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        rate_limit_per_minute: int = 25,
        max_retries: int = 4,
        timeout_seconds: float = 15.0,
        http_client: httpx.Client | None = None,
        redis_url: str | None = None,
        sleep_fn=time.sleep,
    ):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.max_retries = max_retries
        self.timeout_seconds = timeout_seconds
        capped_rpm = max(1, min(rate_limit_per_minute, 30))
        if redis_url:
            self._limiter = RedisRateLimiter(redis_url=redis_url, key_scope=api_key or base_url, rate_per_minute=capped_rpm)
        else:
            self._limiter = TokenBucketRateLimiter(rate_per_minute=capped_rpm)
        self._sleep = sleep_fn
        self._client = http_client or httpx.Client(timeout=timeout_seconds)
        self._owns_client = http_client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    @staticmethod
    def _parse_error(resp: httpx.Response) -> tuple[str | None, str]:
        try:
            body = resp.json()
            if isinstance(body, dict) and isinstance(body.get("error"), dict):
                return body["error"].get("code"), str(body["error"].get("message", resp.text))
            if isinstance(body, dict) and body.get("message"):
                return body.get("code"), str(body.get("message"))
        except Exception:
            pass
        return None, resp.text[:300]

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> TMSResponse:
        url = f"{self.base_url}{path}"
        headers = self._headers(idempotency_key=idempotency_key)
        is_mutating = method.upper() in ("POST", "PUT", "PATCH", "DELETE")
        last_error_code: str | None = None
        last_error_msg = "Unknown error"
        last_status = 0

        for attempt in range(1, self.max_retries + 2):
            try:
                self._limiter.acquire(sleep_fn=self._sleep)
            except RateLimiterUnavailableError as exc:
                logger.error("Distributed rate limiter unavailable; blocking TMS %s %s: %s", method, path, exc)
                return TMSResponse(
                    ok=False,
                    status_code=0,
                    data={},
                    attempts=attempt - 1,
                    error_code="RATE_LIMITER_UNAVAILABLE",
                    error_message=str(exc),
                    uncertain=False,
                )
            try:
                resp = self._client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
            except httpx.TimeoutException as exc:
                last_status = 0
                last_error_code = "TIMEOUT_UNCERTAIN" if is_mutating else "TIMEOUT"
                last_error_msg = type(exc).__name__
                logger.warning(
                    "TMS %s %s timeout (attempt %d/%d): %s",
                    method, path, attempt, self.max_retries + 1, last_error_msg,
                )
                # For mutating writes, DO NOT blindly retry: server may have committed!
                # Return uncertain=True so caller persists UNCERTAIN_WRITE and reconciles via GET.
                if is_mutating:
                    return TMSResponse(
                        ok=False,
                        status_code=0,
                        data={},
                        attempts=attempt,
                        error_code=last_error_code,
                        error_message=f"Write timed out ({last_error_msg}); outcome uncertain until reconciled.",
                        uncertain=True,
                    )
                if attempt <= self.max_retries:
                    delay = min(0.5 * (2 ** (attempt - 1)) + random.uniform(0, 0.25), 8.0)
                    self._sleep(delay)
                    continue
                return TMSResponse(
                    ok=False, status_code=0, data={}, attempts=attempt,
                    error_code=last_error_code, error_message=last_error_msg,
                )
            except httpx.RequestError as exc:
                last_status = 0
                last_error_code = "NETWORK_ERROR"
                last_error_msg = type(exc).__name__
                logger.warning(
                    "TMS %s %s network error (attempt %d/%d): %s",
                    method, path, attempt, self.max_retries + 1, last_error_msg,
                )
                # If a mutating write suffers a transport break other than ConnectError, outcome may be uncertain
                if is_mutating and not isinstance(exc, httpx.ConnectError):
                    return TMSResponse(
                        ok=False,
                        status_code=0,
                        data={},
                        attempts=attempt,
                        error_code="NETWORK_UNCERTAIN",
                        error_message=f"Transport interrupted ({last_error_msg}); outcome uncertain until reconciled.",
                        uncertain=True,
                    )
                if attempt <= self.max_retries:
                    delay = min(0.5 * (2 ** (attempt - 1)) + random.uniform(0, 0.25), 8.0)
                    self._sleep(delay)
                    continue
                return TMSResponse(
                    ok=False, status_code=0, data={}, attempts=attempt,
                    error_code=last_error_code, error_message=last_error_msg,
                )

            last_status = resp.status_code
            if 200 <= resp.status_code < 300:
                try:
                    data = resp.json() if resp.content else {}
                except Exception:
                    data = {"raw": resp.text[:500]}
                return TMSResponse(ok=True, status_code=resp.status_code, data=data, attempts=attempt)

            err_code, err_msg = self._parse_error(resp)
            last_error_code, last_error_msg = err_code, err_msg

            if resp.status_code == 429 and attempt <= self.max_retries:
                retry_after_raw = resp.headers.get("Retry-After", "2")
                try:
                    retry_after = float(retry_after_raw)
                except ValueError:
                    retry_after = 2.0
                logger.warning("TMS 429 on %s %s; sleeping %.2fs (attempt %d)", method, path, retry_after, attempt)
                self._sleep(min(max(retry_after, 0.2), 30.0))
                continue

            if resp.status_code >= 500 and attempt <= self.max_retries:
                delay = min(0.5 * (2 ** (attempt - 1)) + random.uniform(0, 0.25), 8.0)
                logger.warning("TMS %d on %s %s (attempt %d): %s", resp.status_code, method, path, attempt, err_code)
                self._sleep(delay)
                continue

            try:
                data = resp.json() if resp.content else {}
            except Exception:
                data = {}
            return TMSResponse(
                ok=False,
                status_code=resp.status_code,
                data=data,
                attempts=attempt,
                error_code=err_code,
                error_message=err_msg,
            )

        return TMSResponse(
            ok=False,
            status_code=last_status,
            data={},
            attempts=self.max_retries + 1,
            error_code=last_error_code,
            error_message=last_error_msg,
        )

    # --- Read endpoints ---
    def list_ndrs(
        self,
        *,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        awb: str | None = None,
    ) -> TMSResponse:
        params: dict[str, Any] = {"status": status, "page": page, "per_page": per_page}
        if awb:
            params["awb"] = awb
        return self._request("GET", "/v1/ndr", params=params)

    def get_shipment(self, awb: str) -> TMSResponse:
        return self._request("GET", f"/v1/shipments/{awb}")

    def check_pincode(self, pincode: str) -> TMSResponse:
        return self._request("GET", f"/v1/pincodes/{pincode}")

    # --- Write endpoints (ALL enforce Idempotency-Key) ---
    def schedule_reattempt(
        self,
        awb: str,
        *,
        date_str: str,
        slot: str,
        note: str = "",
        idempotency_key: str,
    ) -> TMSResponse:
        payload = {"date": date_str, "slot": slot, "note": note}
        return self._request("POST", f"/v1/shipments/{awb}/reattempt", json_body=payload, idempotency_key=idempotency_key)

    def update_address(
        self,
        awb: str,
        *,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str,
    ) -> TMSResponse:
        payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        return self._request("POST", f"/v1/shipments/{awb}/address", json_body=payload, idempotency_key=idempotency_key)

    def switch_to_prepaid(self, awb: str, *, idempotency_key: str) -> TMSResponse:
        payload = {"mode": "prepaid"}
        return self._request("POST", f"/v1/shipments/{awb}/payment-mode", json_body=payload, idempotency_key=idempotency_key)

    def mark_rto(self, awb: str, *, reason: str, idempotency_key: str) -> TMSResponse:
        payload = {"reason": reason}
        return self._request("POST", f"/v1/shipments/{awb}/rto", json_body=payload, idempotency_key=idempotency_key)

    def opt_out(self, awb: str, *, idempotency_key: str) -> TMSResponse:
        return self._request("POST", f"/v1/shipments/{awb}/opt-out", json_body={}, idempotency_key=idempotency_key)

    def register_webhook(self, url: str) -> TMSResponse:
        return self._request("POST", "/v1/webhooks", json_body={"url": url})

    def create_sandbox_ndr(
        self,
        *,
        reason_code: str,
        language: str,
        customer_name: str,
    ) -> TMSResponse:
        return self._request(
            "POST",
            "/v1/sandbox/ndr",
            json_body={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
        )
