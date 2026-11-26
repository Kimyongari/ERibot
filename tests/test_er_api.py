import asyncio

import httpx
import pytest

from erbot.common.er_api import ErApiClient, ErApiError, ErApiNotFound
from erbot.common.ratelimit import FileRateLimiter


def _client(tmp_path, handler) -> ErApiClient:
    limiter = FileRateLimiter(tmp_path / "rate", min_interval=0)
    return ErApiClient("test-key", limiter, transport=httpx.MockTransport(handler))


def test_code_404_inside_http_200_is_not_found(tmp_path):
    client = _client(tmp_path, lambda request: httpx.Response(200, json={"code": 404, "message": "Not Found"}))
    with pytest.raises(ErApiNotFound):
        asyncio.run(client.user_id("nobody"))


def test_429_is_retried_then_succeeds(tmp_path):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        assert request.headers["x-api-key"] == "test-key"
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"code": 200, "message": "Success", "user": {"userId": "U"}})

    client = _client(tmp_path, handler)
    assert asyncio.run(client.user_id("someone")) == "U"
    assert calls["n"] == 2


def test_403_is_not_retried(tmp_path):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(403, json={"message": "Forbidden"})

    with pytest.raises(ErApiError):
        asyncio.run(_client(tmp_path, handler).data_hash())
    assert calls["n"] == 1


def test_timeout_becomes_api_error(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client = ErApiClient("test-key", FileRateLimiter(tmp_path / "rate", min_interval=0),
                         transport=httpx.MockTransport(handler), max_retries=0)
    with pytest.raises(ErApiError, match="응답 없음"):
        asyncio.run(client.user_id("someone"))


def test_records_tool_says_data_unavailable_when_api_is_down(monkeypatch):
    from erbot.records import server
    from erbot.records.service import API_DOWN, RecordsUnavailable

    class Down:
        async def summary(self, nickname):
            raise RecordsUnavailable()

        async def report(self, nickname, count):
            raise ErApiError("응답 없음(ReadTimeout)")

    monkeypatch.setattr(server, "_service", lambda: Down())
    assert asyncio.run(server.get_player_summary("코깜기니")) == API_DOWN
    assert asyncio.run(server.get_recent_matches("코깜기니")) == API_DOWN
    assert "닉네임을 찾을 수 없다" in API_DOWN and "정보를 받아올 수 없" in API_DOWN
