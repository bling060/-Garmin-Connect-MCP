import base64
import json
import time

import httpx
import pytest

from garmin_mcp.providers.base import GarminProviderError
from garmin_mcp.providers.personal_api import (
    PATH_DAILY_SUMMARIES,
    TOKEN_PATH,
    GlobalPersonalApiProvider,
)


def _jwt(exp: float) -> str:
    def enc(obj: dict) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{enc({'alg': 'none'})}.{enc({'exp': exp})}.sig"


class Recorder:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return self.handler(request)


@pytest.mark.asyncio
async def test_token_exchange_and_daily_summaries_use_verified_paths():
    now = time.time()
    token = _jwt(now + 3600)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            assert request.headers["authorization"] == "ApiKey test-key"
            assert request.method == "POST"
            return httpx.Response(200, text=token)
        assert request.method == "GET"
        assert request.url.path == PATH_DAILY_SUMMARIES
        assert request.headers["authorization"] == f"Bearer {token}"
        assert request.url.params["startDate"] == "2026-12-01"
        return httpx.Response(200, json=[{"calendarDate": "2026-12-01", "totalSteps": 8000}])

    recorder = Recorder(handler)
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder))
    provider = GlobalPersonalApiProvider("test-key", client=client, clock=lambda: now)
    data = await provider.get_daily_summaries("2026-12-01", "2026-12-02")
    assert data[0]["totalSteps"] == 8000
    assert [c.url.path for c in recorder.calls] == [TOKEN_PATH, PATH_DAILY_SUMMARIES]
    await client.aclose()


@pytest.mark.asyncio
async def test_token_reused_until_sixty_seconds_before_expiry():
    clock = {"now": 1_000_000.0}
    token = _jwt(clock["now"] + 120)
    posts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            posts["n"] += 1
            return httpx.Response(200, text=_jwt(clock["now"] + 120))
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GlobalPersonalApiProvider("test-key", client=client, clock=lambda: clock["now"])
    await provider.get_json("/usersummary-service/v2/dailysummaries")
    await provider.get_json("/usersummary-service/v2/dailysummaries")
    assert posts["n"] == 1
    clock["now"] += 70  # within 60s of expiry (expires at +120)
    await provider.get_json("/usersummary-service/v2/dailysummaries")
    assert posts["n"] == 2
    await client.aclose()


@pytest.mark.asyncio
async def test_401_retries_once_with_fresh_token():
    now = time.time()
    tokens = [_jwt(now + 3600), _jwt(now + 7200)]
    state = {"posts": 0, "gets": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            token = tokens[min(state["posts"], 1)]
            state["posts"] += 1
            return httpx.Response(200, text=token)
        state["gets"] += 1
        if state["gets"] == 1:
            return httpx.Response(401, json={"error": "expired"})
        assert request.headers["authorization"] == f"Bearer {tokens[1]}"
        return httpx.Response(200, json={"sleep": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GlobalPersonalApiProvider("test-key", client=client, clock=lambda: now)
    data = await provider.get_sleep("2026-12-20")
    assert data == {"sleep": True}
    assert state["posts"] == 2
    assert state["gets"] == 2
    await client.aclose()


@pytest.mark.asyncio
async def test_rate_limit_is_semantic_and_hides_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="slow down test-key")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GlobalPersonalApiProvider("test-key", client=client)
    with pytest.raises(GarminProviderError) as caught:
        await provider.get_hrv("2026-12-20")
    assert caught.value.code == "rate_limited"
    assert "test-key" not in caught.value.message
    await client.aclose()


@pytest.mark.asyncio
async def test_json_token_fallback_with_expires_in():
    now = 2_000_000.0

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "opaque-token", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer opaque-token"
        return httpx.Response(200, json=[])

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GlobalPersonalApiProvider("test-key", client=client, clock=lambda: now)
    assert await provider.search_activities("2026-12-01", "2026-12-07", "running") == []
    await client.aclose()
