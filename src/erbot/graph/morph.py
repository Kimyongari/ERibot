"""한국어 형태소 분석(kagome v2 + kagome-dict-ko, mecab-ko-dic 2.1.1)으로 BM25 토큰을 만듭니다.

- 분석기는 Go 프로그램(tools/kagome_ko, Docker 이미지의 /usr/local/bin/kagome-ko)을 상주 프로세스로 띄워
  한 줄씩 주고받습니다(사전 적재 1~2초, 메모리 약 310MB라 프로세스당 한 번만 띄움).
- 사용자 사전: 실험체·아이템·특성·스킬 이름과 게임 용어를 등록해 '패치'가 '패/치', '쿨다운'이 '쿨/다운'으로
  쪼개지지 않게 합니다. 이름은 게임 데이터(gd_l10n)에서 가져옵니다.
- 토큰: 명사(NNG·NNP·NR), 어근(XR), 외국어(SL), 한자(SH), 숫자(SN), 동사·형용사는 원형(VV·VA, 예: 올라갔 -> 올라가).
  조사·어미·기호·접사는 버립니다. 버전 번호('11.5')는 형태소 분석 전에 따로 한 토큰으로 뽑습니다.
- 질문 쪽만 줄임말을 같은 뜻의 말로 넓힙니다(방관 -> 방어 관통, 쿨감 -> 쿨다운 감소). 문서 쪽은 그대로.
  줄임말과 사용자 사전 낱말은 gamedata/glossary.py에 있습니다(이름 확인과 같이 씀).
- 분석기 프로그램이 없으면(로컬 테스트 등) 단순 단어 토큰으로 대신하고 경고를 남깁니다.
"""

import hashlib
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading

from erbot.gamedata.glossary import MORPH_WORDS as GLOSSARY
from erbot.gamedata.glossary import SEARCH_SYNONYMS as SYNONYMS

log = logging.getLogger(__name__)

KEEP_POS = {"NNG", "NNP", "NR", "XR", "SL", "SH", "SN"}
VERB_POS = {"VV", "VA"}
_VERSION = re.compile(r"\d+(?:\.\d+)+")
_FALLBACK = re.compile(r"[0-9a-z가-힣%]+")
# 질문에 흔한 말: 모든 문서에 공통이거나 뜻이 없는 것
QUERY_STOP = set("""
있 하 되 알리 주 보 찾 이 그 것 거 뭐 어떻 언제 때 적 번 이번 최근 지금 예전 전부 모든 좀 실험체 패치 변경 바뀌
""".split())


def _which() -> str | None:
    path = os.getenv("ERBOT_KAGOME_BIN") or shutil.which("kagome-ko")
    return path if path and os.access(path, os.X_OK) else None


def user_dict_lines(names: list[str]) -> list[str]:
    """kagome 사용자 사전(표면형,분할,읽기,품사). 띄어쓰기가 있는 이름은 단어마다 넣습니다."""
    words = set(GLOSSARY)
    for name in names:
        for w in re.split(r"[\s·,&()\[\]/]+", name or ""):
            if len(w) >= 2 and re.fullmatch(r"[0-9A-Za-z가-힣\-]+", w):
                words.add(w)
    return [f"{w},{w},{w},NNP" for w in sorted(words)]


def parse(line: str) -> list[tuple[str, str, str]]:
    out = []
    for part in line.rstrip("\n").split("\t"):
        if not part:
            continue
        bits = part.split("\x1f")
        if len(bits) == 3:
            out.append((bits[0], bits[1], bits[2]))
    return out


def morph_tokens(morphs: list[tuple[str, str, str]]) -> list[str]:
    """형태소 -> BM25 토큰(내용어만, 동사·형용사는 원형)."""
    out = []
    for surface, pos, expr in morphs:
        first = pos.split("+")[0]
        if first in KEEP_POS:
            out.append(surface.lower())
        elif first in VERB_POS:
            lemma = expr.split("+")[0].split("/")[0] if expr not in ("*", "") else surface
            out.append(lemma)
    return out


class MorphAnalyzer:
    """kagome-ko 상주 프로세스 하나. 여러 스레드에서 불러도 되도록 잠급니다."""

    def __init__(self, names: list[str] | None = None, binary: str | None = None) -> None:
        self.binary = binary or _which()
        lines = user_dict_lines(names or [])
        self.version = "k1-" + hashlib.sha1("\n".join(lines).encode()).hexdigest()[:10]
        self._lock = threading.Lock()
        self._proc = None
        self._udict = None
        if self.binary is None:
            log.warning("kagome-ko 형태소 분석기가 없어 단순 단어 토큰으로 대신합니다(ERBOT_KAGOME_BIN 확인)")
            self.version = "fallback"
            return
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
            self._udict = f.name

    @property
    def available(self) -> bool:
        return self.binary is not None

    def _start(self) -> None:
        self._proc = subprocess.Popen([self.binary, "-udict", self._udict], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)

    def analyze(self, text: str) -> list[tuple[str, str, str]]:
        if not self.available:
            return [(w, "NNG", "*") for w in _FALLBACK.findall(text.lower())]
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._start()
            self._proc.stdin.write(text.replace("\n", " ").replace("\r", " ") + "\n")
            self._proc.stdin.flush()
            return parse(self._proc.stdout.readline())

    def doc_tokens(self, text: str) -> list[str]:
        versions = _VERSION.findall(text)
        return versions + morph_tokens(self.analyze(_VERSION.sub(" ", text)))

    def query_tokens(self, query: str) -> list[str]:
        expanded = query
        for short, full in SYNONYMS.items():
            if short in query:
                expanded += " " + full
        toks = self.doc_tokens(expanded)
        return [t for t in dict.fromkeys(toks) if t not in QUERY_STOP]

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.stdin.close()
            self._proc.wait(timeout=5)
        if self._udict:
            os.unlink(self._udict)
            self._udict = None
