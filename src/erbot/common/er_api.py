"""이터널 리턴 Open API 클라이언트.

- 성공 판정은 HTTP 200과 본문 code == 200을 둘 다 봅니다(HTTP 200 + code 404가 올 수 있음).
- 429는 Retry-After를 따라 제한된 횟수만 다시 시도합니다. 403은 다시 시도하지 않습니다.
- 사용자 조회는 닉네임으로 받은 임시 userId를 씁니다. 닉네임이 바뀌면 초기화되므로 저장하지 않습니다.
자세한 내용: docs/ER_API.md
"""

import asyncio
import logging
from typing import Any
from urllib.parse import quote

import httpx

from erbot.common.ratelimit import FileRateLimiter

log = logging.getLogger(__name__)

BASE_URL = "https://open-api.bser.io"
SQUAD = 3
RANKED = 3


class ErApiError(RuntimeError):
    pass


class ErApiNotFound(ErApiError):
    pass


class ErApiRateLimited(ErApiError):
    """429(다시 시도 뒤에도) 또는 403. 수집기는 이걸 받으면 그날 수집을 멈춥니다."""


class ErApiClient:
    def __init__(
        self,
        api_key: str,
        limiter: FileRateLimiter,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = 3,
    ) -> None:
        self._limiter = limiter
        self._max_retries = max_retries
        self._http = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"x-api-key": api_key, "Accept": "application/json"},
            timeout=httpx.Timeout(30, connect=5),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """봉투(code, message, ...)째로 돌려줍니다."""
        for attempt in range(self._max_retries + 1):
            await self._limiter.wait()
            try:
                response = await self._http.get(path, params=params)
            except httpx.TransportError as exc:   # 시간 초과·연결 실패: API가 응답하지 않음
                if attempt < self._max_retries:
                    await asyncio.sleep(2**attempt)
                    continue
                raise ErApiError(f"응답 없음({type(exc).__name__})") from exc
            if response.status_code == 429 and attempt < self._max_retries:
                delay = float(response.headers.get("Retry-After") or 2**attempt)
                log.warning("ER API 429, %.1f초 뒤 다시 시도", delay)
                await asyncio.sleep(delay)
                continue
            if response.status_code >= 500 and attempt < self._max_retries:
                await asyncio.sleep(2**attempt)
                continue
            if response.status_code in (403, 429):
                raise ErApiRateLimited(f"HTTP {response.status_code}")
            if response.status_code != 200:
                raise ErApiError(f"HTTP {response.status_code}")
            body = response.json()
            code = body.get("code") if isinstance(body, dict) else None
            if code == 404:
                raise ErApiNotFound(body.get("message", "Not Found"))
            if code != 200:
                raise ErApiError(f"API code {code}: {body.get('message', '')}")
            return body
        raise ErApiRateLimited("요청 한도 초과로 다시 시도했지만 실패했습니다")

    # --- 게임 데이터 -----------------------------------------------------
    async def data_hash(self) -> dict[str, int]:
        return (await self.get("/v2/data/hash"))["data"]

    async def data_table(self, name: str) -> list[dict[str, Any]]:
        return (await self.get(f"/v2/data/{name}"))["data"]

    async def l10n(self, language: str = "Korean") -> dict[str, str]:
        meta = (await self.get(f"/v1/l10n/{language}"))["data"]
        # 다운로드 링크에는 API 키를 보내지 않습니다.
        async with httpx.AsyncClient(timeout=60) as plain:
            response = await plain.get(meta["l10Path"])
            response.raise_for_status()
        text = response.content.decode("utf-8-sig")
        return dict(line.split("┃", 1) for line in text.splitlines() if "┃" in line)

    # --- 사용자 ----------------------------------------------------------
    async def user_id(self, nickname: str) -> str:
        return (await self.get("/v1/user/nickname", {"query": nickname}))["user"]["userId"]

    async def user_games(self, user_id: str, cursor: int | None = None) -> tuple[list[dict], int | None]:
        params = {"next": cursor} if cursor else None
        body = await self.get(f"/v1/user/games/uid/{quote(user_id, safe='')}", params)
        return body.get("userGames") or [], body.get("next")

    async def user_rank(self, user_id: str, season_id: int) -> dict[str, Any]:
        path = f"/v1/rank/uid/{quote(user_id, safe='')}/{season_id}/{SQUAD}"
        return (await self.get(path))["userRank"]

    async def user_stats(self, user_id: str, season_id: int, matching_mode: int = RANKED) -> list[dict]:
        path = f"/v2/user/stats/uid/{quote(user_id, safe='')}/{season_id}/{matching_mode}"
        return (await self.get(path)).get("userStats") or []

    async def top_rankers(self, season_id: int, server_code: int | None = None) -> list[dict[str, Any]]:
        """시즌 상위 랭커(닉네임, 순위, mmr). 메타 수집의 출발점으로만 씁니다."""
        path = f"/v1/rank/top/{season_id}/{SQUAD}" + (f"/{server_code}" if server_code else "")
        return (await self.get(path)).get("topRanks") or []

    # --- 경기 ------------------------------------------------------------
    async def game(self, game_id: int) -> list[dict[str, Any]]:
        return (await self.get(f"/v1/games/{game_id}")).get("userGames") or []
