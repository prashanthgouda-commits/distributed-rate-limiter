import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from limiter import SlidingWindow, connect


class LimiterTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"))
        self.addCleanup(self.db.close)
        self.client = uuid4().hex
        self.limiter = SlidingWindow(self.db, 5, 10_000)

    def test_rejection_consumes_no_slot(self):
        for remaining in range(4, -1, -1):
            result = self.limiter.check(self.client)
            self.assertTrue(result.allowed)
            self.assertEqual(result.remaining, remaining)
        for _ in range(3):
            result = self.limiter.check(self.client)
            self.assertFalse(result.allowed)
            self.assertTrue(0 < result.retry_ms <= 10_000)
        self.assertEqual(self.db.zcard(self.limiter.key(self.client)), 5)
        self.assertTrue(self.limiter.check(uuid4().hex).allowed)

    def test_concurrent_requests(self):
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(self.limiter.check, [self.client] * 100))
        self.assertEqual(sorted(r.remaining for r in results if r.allowed), list(range(5)))

    def test_window_slides_one_event_at_a_time(self):
        limiter = SlidingWindow(self.db, 2, 10_000)
        seconds, micros = self.db.time()
        now = seconds * 1000 + micros // 1000
        key = limiter.key(self.client)
        self.addCleanup(self.db.delete, key)
        self.db.zadd(key, {"stale": now - 11_000, "recent": now - 4_000})
        self.assertEqual(limiter.check(self.client).remaining, 0)
        self.assertEqual(self.db.zscore(key, "stale"), None)
        self.assertIsNotNone(self.db.zscore(key, "recent"))
        self.assertTrue(0 < limiter.check(self.client).retry_ms <= 6_000)

    def test_expiry(self):
        limiter = SlidingWindow(self.db, 1, 100)
        self.assertTrue(limiter.check(self.client).allowed)
        time.sleep(0.2)
        self.assertFalse(self.db.exists(limiter.key(self.client)))
        self.assertTrue(limiter.check(self.client).allowed)

    def test_invalid_policy(self):
        for args in [(0, 500), (1, 0), (-1, 1)]:
            with self.assertRaises(ValueError):
                SlidingWindow(self.db, *args)
