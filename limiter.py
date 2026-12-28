"""One shared sliding window per client, per policy."""
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

SCRIPT = Path(__file__).with_name("limit.lua").read_text(encoding="utf-8")


def connect(url: str) -> Redis:
    # An ambiguous timeout may already have spent a slot. Avoid automatic retries.
    return Redis.from_url(
        url, socket_timeout=0.5, socket_connect_timeout=0.5,
        retry=Retry(NoBackoff(), 0),
    )


@dataclass(frozen=True)
class Decision:
    allowed: bool
    remaining: int
    retry_ms: int


class SlidingWindow:
    def __init__(self, store: Redis, quota: int, window_ms: int):
        if quota < 1 or window_ms < 1:
            raise ValueError("Quota and window must be positive")
        self.quota = quota
        self.window_ms = window_ms
        self._run = store.register_script(SCRIPT)

    def key(self, client: str) -> str:
        return f"quota:v1:{self.quota}:{self.window_ms}:{client}"

    def check(self, client: str) -> Decision:
        allowed, remaining, retry_ms = self._run(
            keys=[self.key(client)],
            args=[self.quota, self.window_ms, uuid4().hex],
        )
        return Decision(bool(allowed), remaining, retry_ms)
