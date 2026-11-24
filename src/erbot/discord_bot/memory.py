"""채널(또는 DM)별 최근 대화. "그럼 Q는?" 같은 이어지는 질문을 이해하기 위해 씁니다."""

import time
from collections import deque
from collections.abc import Hashable


class ConversationMemory:
    """키는 (채널 ID, 사용자 ID). 같은 채널이라도 사람마다 대화를 따로 기억합니다."""

    def __init__(self, max_turns: int = 4, ttl_seconds: int = 30 * 60) -> None:
        self.max_turns = max_turns
        self.ttl = ttl_seconds
        self._store: dict[Hashable, deque[tuple[float, str, str]]] = {}

    def history(self, key: Hashable) -> list[dict]:
        turns = self._store.get(key)
        if not turns:
            return []
        now = time.monotonic()
        while turns and now - turns[0][0] > self.ttl:
            turns.popleft()
        out: list[dict] = []
        for _, question, answer in turns:
            out.append({"role": "user", "content": question})
            out.append({"role": "assistant", "content": answer})
        return out

    def add(self, key: Hashable, question: str, answer: str) -> None:
        turns = self._store.setdefault(key, deque(maxlen=self.max_turns))
        turns.append((time.monotonic(), question, answer))

    def clear(self, key: Hashable) -> None:
        self._store.pop(key, None)
