import httpx

from app.tms_client import TMSClient, make_idempotency_key


def test_idempotency_key_deterministic():
    k1 = make_idempotency_key("NDR1", "reattempt", {"date": "2026-12-17", "slot": "evening"})
    k2 = make_idempotency_key("NDR1", "reattempt", {"slot": "evening", "date": "2026-12-17"})
    k3 = make_idempotency_key("NDR1", "reattempt", {"date": "2026-12-18", "slot": "evening"})
    assert k1 == k2
    assert k1 != k3


def test_tms_client_retries_500_and_429_with_same_idempotency_key():
    seen_keys = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen_keys.append(request.headers.get("Idempotency-Key"))
        if calls == 1:
            return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "Unexpected error"}})
        if calls == 2:
            return httpx.Response(429, headers={"Retry-After": "0.1"}, json={"error": {"code": "RATE_LIMIT", "message": "slow down"}})
        return httpx.Response(200, json={"status": "scheduled"})

    client = TMSClient(
        base_url="https://tms.example",
        api_key="test-key",
        rate_limit_per_minute=600,
        max_retries=4,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=lambda _s: None,
    )
    resp = client.schedule_reattempt(
        "DLV123",
        date_str="2026-12-17",
        slot="evening",
        note="ok",
        idempotency_key="dlv-idem-1",
    )
    assert resp.ok
    assert resp.attempts == 3
    assert seen_keys == ["dlv-idem-1", "dlv-idem-1", "dlv-idem-1"]
    client.close()
