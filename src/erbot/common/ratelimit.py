"""여러 프로세스가 함께 지키는 요청 간격 제한.

ER Open API 개인 키는 초당 10회(순간 10회, 2026-11-26부터)입니다. 여유를 두고 0.2초 간격(초당 5회)으로 보냅니다.
봇 본체와 MCP 서버가 서로 다른 프로세스라서
메모리 안의 제한기로는 부족합니다. 파일 잠금(flock)으로 마지막 호출 시각을 공유합니다.
"""

import asyncio
import fcntl
import time
from pathlib import Path


class FileRateLimiter:
    def __init__(self, path: Path, min_interval: float = 0.2) -> None:
        self.path = path
        self.min_interval = min_interval
        self.path.parent.mkdir(parents=True, exist_ok=True)

    async def wait(self) -> None:
        await asyncio.to_thread(self._acquire)

    def _acquire(self) -> None:
        with open(self.path, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                raw = f.read().strip()
                last = float(raw) if raw else 0.0
                delay = last + self.min_interval - time.time()
                if delay > 0:
                    time.sleep(delay)
                f.seek(0)
                f.truncate()
                f.write(repr(time.time()))
                f.flush()
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
