from __future__ import annotations

import asyncio
import urllib.error
import urllib.request
import unittest

from kamly_store.health_server import HealthServer


class HealthServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.health = HealthServer(0)
        self.health.start()
        self.url = f"http://127.0.0.1:{self.health.port}"

    def tearDown(self) -> None:
        self.health.close()

    def test_reports_not_ready_then_ready(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"{self.url}/health", timeout=2)
        self.assertEqual(error.exception.code, 503)
        self.health.mark_ready()
        with urllib.request.urlopen(f"{self.url}/health", timeout=2) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), b"ok\n")

    def test_only_health_path_is_served(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"{self.url}/anything", timeout=2)
        self.assertEqual(error.exception.code, 404)

    def test_http_remains_responsive_while_async_loop_runs(self) -> None:
        async def check() -> None:
            ticks = 0

            async def polling_loop_probe() -> None:
                nonlocal ticks
                for _ in range(10):
                    ticks += 1
                    await asyncio.sleep(0.01)

            task = asyncio.create_task(polling_loop_probe())
            response = await asyncio.to_thread(urllib.request.urlopen, f"{self.url}/health", timeout=2)
            self.assertEqual(response.status, 503)
            await task
            self.assertEqual(ticks, 10)

        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
