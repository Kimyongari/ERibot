import os
import json
import requests
from bs4 import BeautifulSoup

CACHE_FILE = "patchnote_cache.json"


def load_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return None


def save_cache(title, url, content):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {
                "title": title,
                "url": url,
                "content": content
            },
            f,
            ensure_ascii=False,
            indent=2
        )


def get_pathnote():
    search_url = "https://playeternalreturn.com/posts/news?categoryPath=patchnote&hl=ko-KR"
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7"
    }
    try:
        # 1️⃣ 패치노트 목록 조회
        response = requests.get(search_url, headers=headers, timeout=10)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")
        items = soup.select('.er-articles__item')

        patchnotes = []
        for item in items:
            link_tag = item.select_one('.er-article-link')
            title = item.select_one('.er-article__title').text.strip()
            link = link_tag['href']
            patchnotes.append((title, link))

        recent_patchnote_title, recent_patchnote_url = patchnotes[0]

        # 2️⃣ 캐시 확인
        cache = load_cache()
        if cache and cache.get("url") == recent_patchnote_url:
            print("📦 캐시된 패치노트 사용")
            return {
                'success' : True,
                'data' : cache['content'],
                'url' : recent_patchnote_url
            }

        # 3️⃣ 새 패치노트 다운로드
        response = requests.get(recent_patchnote_url, headers=headers, timeout=10)
        response.raise_for_status()

        patchnote_soup = BeautifulSoup(response.text, "html.parser")
        patchnote = patchnote_soup.get_text(separator="\n", strip=True)

        # 4️⃣ 캐시 갱신
        save_cache(
            recent_patchnote_title,
            recent_patchnote_url,
            patchnote
        )

        print("🆕 새 패치노트 저장")
        return {'success': True,
                'data' : patchnote,
                'url' : recent_patchnote_url}
    
    except Exception as e:
        print(f"패치노트 로드 실패:{e}")
        return {'success' : False,
                'data' : "패치노트를 가져오는 데에 실패했습니다.",
                'url' : recent_patchnote_url,
                'err' : e}
