import requests
from bs4 import BeautifulSoup

def get_pathnote():
    search_url = "https://playeternalreturn.com/posts/news?categoryPath=patchnote&hl=ko-KR"
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7"
    }

    response = requests.get(search_url, headers = headers, timeout = 10)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    items = soup.select('.er-articles__item')
    patchnotes = []
    for item in items:
        # 링크 태그 찾기
        link_tag = item.select_one('.er-article-link')
        link = link_tag['href']
        
        # 제목 태그 찾기
        title = item.select_one('.er-article__title').text.strip()
        patchnotes.append((title, link))
    
    recent_patchnote_title, recent_patchnote_url = patchnotes[0]
    response = requests.get(recent_patchnote_url, headers = headers, timeout = 10)
    response.raise_for_status()

    patchnote_soup = BeautifulSoup(response.text, "html.parser")
    patchnote = patchnote_soup.get_text(separator="\n", strip=True)
    return patchnote
