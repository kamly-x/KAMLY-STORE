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

    def test_head_matches_get_headers_without_body(self) -> None:
        for expected_status, expected_body, mark_ready in (
            (503, b"starting\n", False),
            (200, b"ok\n", True),
        ):
            if mark_ready:
                self.health.mark_ready()

            if expected_status == 503:
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(f"{self.url}/health", timeout=2)
                get_status = error.exception.code
                get_headers = error.exception.headers
                self.assertEqual(error.exception.read(), expected_body)
            else:
                with urllib.request.urlopen(f"{self.url}/health", timeout=2) as response:
                    get_status = response.status
                    get_headers = response.headers
                    self.assertEqual(response.read(), expected_body)

            request = urllib.request.Request(f"{self.url}/health", method="HEAD")
            if expected_status == 503:
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(request, timeout=2)
                head_status = error.exception.code
                head_headers = error.exception.headers
                head_body = error.exception.read()
            else:
                with urllib.request.urlopen(request, timeout=2) as response:
                    head_status = response.status
                    head_headers = response.headers
                    head_body = response.read()

            self.assertEqual(get_status, expected_status)
            self.assertEqual(head_status, get_status)
            for header in ("Content-Type", "Cache-Control", "Content-Length"):
                self.assertEqual(head_headers.get(header), get_headers.get(header))
            self.assertEqual(head_body, b"")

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
