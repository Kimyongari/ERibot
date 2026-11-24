"""공식 사이트(playeternalreturn.com)에서 패치노트 목록과 본문을 가져옵니다.

목록은 사이트 프런트엔드가 쓰는 JSON(/api/v1/posts/news?category=patchnote)을,
본문은 글 페이지 HTML을 씁니다. 사이트에 부담을 주지 않도록 요청 사이에 간격을 둡니다.
"""

import asyncio
import time
from dataclasses import dataclass

import httpx

SITE = "https://playeternalreturn.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; erbot/0.1; patch-note reader)",
    "Accept-Language": "ko-KR,ko;q=0.9",
}


@dataclass(frozen=True)
class ArticleRef:
    article_id: int
    title: str
    created_at: str
    updated_at: str

    @property
    def url(self) -> str:
        return f"{SITE}/posts/news/{self.article_id}?hl=ko-KR"


class PatchNoteCrawler:
    def __init__(self, delay: float = 1.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._delay = delay
        self._last = 0.0
        self._http = httpx.AsyncClient(
            base_url=SITE, headers=HEADERS, timeout=20, follow_redirects=True, transport=transport
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _get(self, path: str, **kwargs) -> httpx.Response:
        wait = self._last + self._delay - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last = time.monotonic()
        response = await self._http.get(path, **kwargs)
        response.raise_for_status()
        return response

    async def list_page(self, page: int) -> tuple[list[ArticleRef], int]:
        response = await self._get(
            "/api/v1/posts/news", params={"category": "patchnote", "page": page},
            headers={"Accept": "application/json"},
        )
        data = response.json()
        refs = []
        for article in data.get("articles", []):
            i18n = article.get("i18ns", {}).get("ko_KR") or {}
            title = i18n.get("title")
            if not title or article.get("is_hidden"):
                continue
            refs.append(ArticleRef(article["id"], title, article["created_at"], article["updated_at"]))
        return refs, int(data.get("total_page") or 1)

    async def article_html(self, article_id: int) -> str:
        return (await self._get(f"/posts/news/{article_id}", params={"hl": "ko-KR"})).text
