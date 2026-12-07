import importlib
import json
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image
from crawler_http_diagnostics import BODY_SCAN_BYTES, HttpDiagnostics


MAPS_URL = "https://www.google.com/maps/place/Fixture+Restaurant"
MENU_URL = "https://lh3.googleusercontent.com/menu-fixture=w300-h300"
GENERAL_URL = "https://lh3.googleusercontent.com/general-fixture=w700-h700"


class FixtureCrawler:
    def __init__(self, status=200, final_url=MAPS_URL, body="Fixture Restaurant", *, unwrap=False, sequence=(), payloads=()):
        self.status = status
        self.page = SimpleNamespace(url=final_url, evaluate=self._read_body, expose_function=self._bind)
        self.body = body
        self.unwrap = unwrap
        self.sequence = iter(sequence)
        self.payloads = iter(payloads)
        self.waits = []
        self.urls = []
        self.callbacks = {}
        self.body_reads = 0
        self.crawler_strategy = SimpleNamespace(set_hook=self._set_hook)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exception):
        return None

    def _set_hook(self, name, handler):
        assert name == "after_goto"
        self.after_goto = handler

    async def _read_body(self, _):
        self.body_reads += 1
        return self.body

    async def _bind(self, name, callback):
        self.callbacks[name] = callback

    async def arun(self, url, config):
        self.urls.append(url)
        outcome = next(self.sequence, self.status)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, str):
            return SimpleNamespace(success=False, error_message=outcome)
        status = 200 if outcome is None else outcome
        headers = {"retry-after": "120"} if status == 429 else {}
        try:
            await self.after_goto(self.page, None, response=SimpleNamespace(status=status, headers=headers))
        except Exception as exc:
            if self.unwrap:
                raise
            # Crawl4AI 0.9.6 represents a hook exception as a failed crawl.
            return SimpleNamespace(success=False, error_message=str(exc))

        self.waits.append(config.wait_for)
        if config.js_code and outcome is not None:
            await self.callbacks["saveCrawlData"](next(self.payloads, {
                "vendor_name": "Fixture Restaurant",
                "menu_urls": [MENU_URL],
                "general_urls": [MENU_URL, GENERAL_URL],
            }))
        return SimpleNamespace(success=True)


class CrawlNavigationTests(IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        base_directory = cls.enterClassContext(TemporaryDirectory())
        with patch.dict("os.environ", {"CRAWL4_AI_BASE_DIRECTORY": base_directory}):
            cls.crawl_images = importlib.import_module("crawl_images")
            cls.json_crawler = importlib.import_module("json_crawler")

    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.root / "output"
        self.requests = []
        data = BytesIO()
        Image.new("RGB", (2, 2), "red").save(data, format="PNG")

        def image_response(request):
            self.requests.append(str(request.url))
            outcomes = self.image_outcomes.get(str(request.url), [])
            status, headers, content = outcomes.pop(0) if outcomes else (200, {}, data.getvalue())
            if isinstance(status, Exception):
                raise status
            return httpx.Response(status, headers=headers, content=content)

        self.image_outcomes = {}
        self.transport = httpx.MockTransport(image_response)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=self.transport))

    async def crawl(self, crawler):
        return await self.crawl_images.crawl_single_vendor(
            MAPS_URL, save_dir=str(self.output), crawler=crawler, http_client=self.client,
            menu_resolution="s0", general_resolution="s0", verbose=False,
        )

    async def test_http_diagnostics_capture_maps_and_image_without_sensitive_values(self):
        log = self.root / "http_diagnostics.jsonl"
        diagnostics = HttpDiagnostics(log, "208", 3)
        crawler = FixtureCrawler(503)
        payload, failure = await self.crawl_images._load_maps_payload(
            crawler, MAPS_URL, True, True, 25, 60000, False, diagnostics=diagnostics,
        )
        self.assertIsNone(payload)
        self.assertEqual(failure.status, 503)

        url = "https://lh3.googleusercontent.com/gps-cs-s/example=s0?signature=url-secret"
        response_body = b"<html>upstream connect error; user@example.com; private-cookie" + b" " * BODY_SCAN_BYTES
        response_body += b"no healthy upstream</html>"
        self.image_outcomes[url] = [
            (503, {
                "Server": "envoy", "Via": "1.1 example", "Retry-After": "90",
                "Proxy-Status": 'edge; error=connection_timeout; details="header-secret"',
                "Set-Cookie": "session=private-cookie", "Content-Type": "text/html",
            }, response_body),
            (httpx.ConnectTimeout("timed out: exception-secret"), {}, b""),
        ]
        for expected in ("gateway_upstream", "timeout"):
            data, problem = await self.crawl_images._fetch_image(
                self.client, url, 1, False, 85, "webp", diagnostics=diagnostics, category="General",
            )
            self.assertIsNone(data)
            self.assertEqual(problem.error_type, expected)

        raw = log.read_text()
        maps, image, timeout = map(json.loads, raw.splitlines())
        self.assertEqual((maps["phase"], maps["status"]), ("maps", 503))
        self.assertEqual((image["vendor_stt"], image["attempt"], image["category"]), ("208", 3, "General"))
        self.assertEqual(image["url"], url.split("?")[0])
        self.assertEqual(image["status"], 503)
        self.assertGreaterEqual(image["elapsed_ms"], 0)
        self.assertEqual(image["response_headers"], {
            "server": "envoy", "via": "1.1 example", "retry-after": "90",
            "proxy-status": "error=connection_timeout", "content-type": "text/html",
            "content-length": str(len(response_body)),
        })
        self.assertEqual(image["response_body_excerpt"], "upstream connect error")
        self.assertEqual(image["response_body_bytes"], len(response_body))
        self.assertEqual(timeout["exception"], "ConnectTimeout")
        self.assertIsNone(timeout["status"])
        self.assertEqual(timeout["exception_excerpt"], "timed out")
        for secret in ("url-secret", "header-secret", "private-cookie", "user@example.com", "exception-secret"):
            self.assertNotIn(secret, raw)

    async def test_429_stops_before_wait_and_logs_retry_after(self):
        for unwrap in (False, True):
            with self.subTest(unwrap=unwrap):
                crawler = FixtureCrawler(429, unwrap=unwrap)
                log = StringIO()
                with redirect_stdout(log):
                    result = await self.crawl(crawler)
                self.assertEqual(result["http_statuses"], [429])
                self.assertEqual(result["error_type"], "blocked")
                self.assertEqual(crawler.urls, [MAPS_URL])
                self.assertEqual(crawler.waits, [])
                self.assertEqual(crawler.body_reads, 1)
                self.assertIn("Retry-After: 120", log.getvalue())
        self.assertFalse(self.output.exists())
        self.assertEqual(self.requests, [])

    async def test_captcha_stops_before_wait_even_without_429(self):
        for crawler in (
            FixtureCrawler(200, "https://www.google.com/sorry/index"),
            FixtureCrawler(200, body="Unusual traffic from your computer network."),
        ):
            with self.subTest(crawler=crawler):
                result = await self.crawl(crawler)
                self.assertEqual(result["error_type"], "blocked")
                self.assertIn("CAPTCHA", result["block_reason"])
                self.assertEqual(crawler.waits, [])
        self.assertFalse(self.output.exists())

    async def test_valid_maps_uses_original_wait_image_rules_and_outputs(self):
        crawler = FixtureCrawler()
        result = await self.crawl(crawler)
        self.assertTrue(result["success"], result)
        self.assertEqual(crawler.waits, ["css:h1"])
        self.assertEqual(self.requests, [
            "https://lh3.googleusercontent.com/menu-fixture=s0",
            "https://lh3.googleusercontent.com/general-fixture=s0",
        ])
        vendor_path = self.output / "Fixture Restaurant"
        self.assertEqual(sorted(str(path.relative_to(vendor_path)) for path in vendor_path.rglob("*") if path.is_file()), [
            "general/general_01.webp",
            "general/general_images_info.json",
            "menu/menu_images_info.json",
            "menu/menu_page_01.webp",
            "vendor_info.json",
        ])

    async def test_unavailable_gallery_is_retryable_and_keeps_menu(self):
        unavailable = {
            "vendor_name": "Fixture Restaurant",
            "menu_urls": [MENU_URL],
            "general_urls": [],
            "general_gallery_status": "unavailable",
        }
        ready = {**unavailable, "general_urls": [GENERAL_URL], "general_gallery_status": "ready"}
        crawler = FixtureCrawler(payloads=[unavailable, ready])
        attempt = self.crawl_images.VendorAttempt()
        options = {
            "save_dir": str(self.output), "crawler": crawler, "http_client": self.client,
            "attempt": attempt, "skip_empty_vendor": True, "verbose": False,
        }
        result = await self.crawl_images.crawl_single_vendor(MAPS_URL, **options)
        self.assertFalse(result["success"])
        self.assertFalse(result["skipped_empty"])
        self.assertEqual(result["error_type"], "incomplete_page")
        self.assertEqual((result["menu_count"], result["general_errors"]), (1, 1))
        self.assertTrue(attempt.failure.retryable)
        self.assertIsNone(attempt.payload)

        result = await self.crawl_images.crawl_single_vendor(MAPS_URL, enable_menu=False, **options)
        self.assertTrue(result["success"], result)
        self.assertEqual((result["menu_count"], result["general_count"]), (1, 1))
        self.assertEqual(crawler.urls, [MAPS_URL, MAPS_URL])
        self.assertEqual(len(self.requests), 2)

    async def test_only_a_ready_gallery_can_finish_an_empty_vendor(self):
        for gallery_status, success in (("unavailable", False), ("ready", True)):
            with self.subTest(gallery_status=gallery_status):
                crawler = FixtureCrawler(payloads=[{
                    "vendor_name": "Fixture Restaurant", "menu_urls": [], "general_urls": [],
                    "general_gallery_status": gallery_status,
                }])
                result = await self.crawl_images.crawl_single_vendor(
                    MAPS_URL, save_dir=str(self.output), crawler=crawler, http_client=self.client,
                    skip_empty_vendor=True, verbose=False,
                )
                self.assertEqual(result["success"], success)
                self.assertEqual(result["skipped_empty"], success)
                self.assertFalse(self.output.exists())

    async def run_batch(self, crawler, rows, **overrides):
        activation = self.root / ".activated"
        activation.touch(exist_ok=True)
        flag = self.root / "progress.json"
        input_json = self.root / "vendors.json"
        input_json.write_text(json.dumps(rows), encoding="utf-8")
        config = {
            **self.json_crawler.DEFAULT_CONFIG,
            "input_json": str(input_json),
            "output_dir": str(self.output),
            "flag_file": str(flag),
            "delay_between_vendors_sec": 0,
            "delay_between_images_sec": 0,
            "delay_jitter_sec": 0,
            "empty_vendor_delay_sec": 0,
            "retry_jitter_sec": 0,
            "download_concurrency": 1,
            "menu_resolution": "s0",
            "general_resolution": "s0",
            **overrides,
        }
        logger = self.json_crawler.CrawlLogger(str(self.root / "crawler.log"))
        make_client = lambda _concurrency: httpx.AsyncClient(transport=self.transport)
        with (
            patch.object(self.json_crawler, "FLAG_FILE", str(activation)),
            patch.object(self.json_crawler, "PROFILE_DIR", str(self.root)),
            patch.object(self.json_crawler, "AsyncWebCrawler", return_value=crawler),
            patch.object(self.json_crawler, "create_image_http_client", side_effect=make_client),
            patch.object(self.json_crawler.asyncio, "sleep", new_callable=AsyncMock) as sleep,
            redirect_stdout(StringIO()),
        ):
            exit_code = await self.json_crawler.run_batch_crawler(config, logger)
        return exit_code, flag, [entry.args[0] for entry in sleep.await_args_list]

    async def test_challenge_with_429_uses_existing_batch_checkpoint(self):
        crawler = FixtureCrawler(429, "https://www.google.com/sorry/index")
        exit_code, flag, delays = await self.run_batch(crawler, [
            {"title": "Fixture Restaurant", "url": MAPS_URL},
            {"title": "Next Restaurant", "url": MAPS_URL + "+next"},
        ])
        self.assertEqual(exit_code, 2)
        self.assertEqual(crawler.urls, [MAPS_URL])
        self.assertEqual(crawler.waits, [])
        self.assertEqual(delays, [])
        self.assertEqual(self.json_crawler.load_flag(str(flag)), {
            "current_index": 1,
            "current_stt": 1,
            "current_menu_done": False,
            "current_general_done": False,
        })
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertIn("CAPTCHA", self.read_failures()[0]["reason"])

    def read_failures(self):
        return [json.loads(line) for line in (self.root / "failed_vendors.jsonl").read_text().splitlines()]

    async def test_retry_maps_status_timeout_connection_and_incomplete_page(self):
        crawler = FixtureCrawler(sequence=(
            503, 429, "Wait condition failed: Timeout waiting for selector 'h1'",
            RuntimeError("Page.goto: net::ERR_CONNECTION_RESET"), None, 200,
        ))
        code, _, delays = await self.run_batch(crawler, [{"title": "Fixture Restaurant", "url": MAPS_URL}], max_retries=5)
        self.assertEqual(code, 0)
        self.assertEqual(crawler.urls, [MAPS_URL] * 6)
        self.assertTrue(any(delay >= 119 for delay in delays), delays)
        self.assertIn(5.0, delays)
        self.assertEqual(crawler.waits, ["css:h1", "css:h1"])
        self.assertIn("Hoàn tất sau 5 retry", (self.root / "crawler.log").read_text())

    async def test_exhausted_and_permanent_failures_are_recorded_then_resume(self):
        urls = [MAPS_URL + suffix for suffix in ("-503", "-404", "-ok")]
        crawler = FixtureCrawler(sequence=(503, 503, 404, 200))
        rows = [{"stt": index, "title": f"Restaurant {index}", "url": url} for index, url in enumerate(urls, 1)]
        code, flag, _ = await self.run_batch(crawler, rows, max_retries=1)
        self.assertEqual(code, 0)
        self.assertEqual(crawler.urls, [urls[0], urls[0], urls[1], urls[2]])
        errors = self.read_failures()
        self.assertEqual([(x["stt"], x["title"], x["url"], x["retries"]) for x in errors], [
            (1, "Restaurant 1", urls[0], 1), (2, "Restaurant 2", urls[1], 0)
        ])
        self.assertIn("HTTP 503", errors[0]["reason"])
        self.assertIn("HTTP 404", errors[1]["reason"])
        self.assertEqual(self.json_crawler.load_flag(str(flag))["current_index"], 4)
        replay = FixtureCrawler()
        await self.run_batch(replay, rows, max_retries=1)
        self.assertEqual(replay.urls, [])

    async def test_retries_only_failed_images_and_keeps_their_original_names(self):
        crawler = FixtureCrawler()
        menu = MENU_URL.split("=")[0] + "=s0"
        general = GENERAL_URL.split("=")[0] + "=s0"
        self.image_outcomes[general] = [
            (503, {}, b"unavailable"),
            (200, {"Content-Type": "text/html"}, b"<html>bad response</html>"),
            (httpx.ConnectError("network is unreachable"), {}, b""),
        ]
        code, _, _ = await self.run_batch(crawler, [{"title": "Fixture Restaurant", "url": MAPS_URL}])
        self.assertEqual(code, 0)
        self.assertEqual(crawler.urls, [MAPS_URL])
        self.assertEqual(self.requests, [menu, general, general, general, general])
        vendor = self.output / "Fixture Restaurant"
        for category, name in (("menu", "menu_page_01.webp"), ("general", "general_01.webp")):
            with Image.open(vendor / category / name) as image:
                image.verify()
        self.assertIn("không chứa ảnh", (self.root / "crawler.log").read_text())
        self.assertIn("network is unreachable", (self.root / "crawler.log").read_text())

    async def test_image_429_defers_general_until_retry_after(self):
        menu = MENU_URL.split("=")[0] + "=s0"
        general = GENERAL_URL.split("=")[0] + "=s0"
        self.image_outcomes[menu] = [(429, {"Retry-After": "90"}, b"rate limited")]
        code, _, delays = await self.run_batch(FixtureCrawler(), [{"title": "Fixture Restaurant", "url": MAPS_URL}])
        self.assertEqual(code, 0)
        self.assertEqual(self.requests, [menu, menu, general])
        self.assertTrue(any(delay >= 89 for delay in delays), delays)

    async def test_gateway_503_defers_remaining_images_until_retry(self):
        menu = MENU_URL.split("=")[0] + "=s0"
        general = GENERAL_URL.split("=")[0] + "=s0"
        gateway_error = b"upstream connect error or disconnect/reset before headers"
        self.image_outcomes[menu] = [(503, {"Content-Type": "text/plain", "Server": "envoy"}, gateway_error)]
        code, _, delays = await self.run_batch(
            FixtureCrawler(), [{"title": "Fixture Restaurant", "url": MAPS_URL}], max_retries=1,
        )
        self.assertEqual(code, 0)
        self.assertEqual(self.requests, [menu, menu, general])
        self.assertEqual(delays, [5.0])
        diagnostic = json.loads((self.root / "http_diagnostics.jsonl").read_text())
        self.assertEqual(diagnostic["error_type"], "gateway_upstream")
        self.assertIn("disconnect/reset before headers", diagnostic["response_body_excerpt"])

    async def test_maps_gateway_503_logs_error_body_before_image_downloads(self):
        crawler = FixtureCrawler(503, body="upstream connect error or disconnect/reset before headers")
        diagnostics = HttpDiagnostics(self.root / "http_diagnostics.jsonl")
        _, failure = await self.crawl_images._load_maps_payload(
            crawler, MAPS_URL, True, True, 25, 60000, False, diagnostics=diagnostics,
        )
        self.assertEqual(failure.error_type, "gateway_upstream")
        self.assertEqual(crawler.waits, [])
        row = json.loads(diagnostics.path.read_text())
        self.assertEqual((row["phase"], row["status"], row["error_type"]), ("maps", 503, "gateway_upstream"))
        self.assertIn("upstream connect error", row["response_body_excerpt"])

    async def test_exhausted_429_delays_next_vendor(self):
        next_url = MAPS_URL + "-next"
        crawler = FixtureCrawler(sequence=(429, 429, 200))
        code, _, delays = await self.run_batch(crawler, [
            {"title": "Rate limited", "url": MAPS_URL},
            {"title": "Next vendor", "url": next_url},
        ], max_retries=1)
        self.assertEqual(code, 0)
        self.assertEqual(crawler.urls, [MAPS_URL, MAPS_URL, next_url])
        self.assertEqual(len([delay for delay in delays if delay >= 119]), 2, delays)
        self.assertEqual(self.read_failures()[0]["retries"], 1)

    async def test_five_failures_close_and_reopen_chrome_from_checkpoint(self):
        events = []
        flag = self.root / "progress.json"
        load_flag = self.json_crawler.load_flag
        first_retry = self.root / "progress-retry-from-1.json"
        second_retry = self.root / "progress-retry-from-6.json"

        class RecoveryCrawler(FixtureCrawler):
            async def __aenter__(self):
                events.append(("open", len(self.urls)))
                return await super().__aenter__()

            async def __aexit__(self, *exception):
                events.append(("close", load_flag(str(flag))["current_index"], first_retry.exists(), second_retry.exists()))
                return await super().__aexit__(*exception)

        crawler = RecoveryCrawler(sequence=(503,) * 10 + (200,))
        rows = [{"title": f"Restaurant {idx}", "url": f"{MAPS_URL}-{idx}"} for idx in range(1, 12)]
        code, flag, delays = await self.run_batch(crawler, rows, max_retries=0, batch_pause_every=10)
        self.assertEqual(code, 0)
        self.assertEqual(delays, [300, 300])
        self.assertEqual(events, [
            ("open", 0), ("close", 6, True, False), ("open", 5), ("close", 11, True, True),
            ("open", 10), ("close", 12, True, True),
        ])
        self.assertEqual(crawler.urls, [row["url"] for row in rows])
        self.assertEqual([item["stt"] for item in self.read_failures()], list(range(1, 11)))
        for path, index in ((first_retry, 1), (second_retry, 6)):
            self.assertEqual(load_flag(str(path)), {
                "current_index": index, "current_stt": index,
                "current_menu_done": False, "current_general_done": False,
            })
        self.assertEqual(load_flag(str(flag))["current_index"], 12)

    async def test_recovery_honors_a_longer_retry_after(self):
        crawler = FixtureCrawler(sequence=(429, 200))
        code, _, delays = await self.run_batch(crawler, [
            {"title": "Rate limited", "url": MAPS_URL},
            {"title": "Next vendor", "url": MAPS_URL + "-next"},
        ], max_retries=0, consecutive_failure_limit=1, consecutive_failure_cooldown_sec=30)
        self.assertEqual(code, 0)
        self.assertEqual(len(delays), 1)
        self.assertGreater(delays[0], 119)
        self.assertEqual(len(crawler.urls), 2)

    async def test_resume_reuses_indexed_images_and_preserves_previous_files(self):
        menu_dir = self.output / "Fixture Restaurant" / "menu"
        menu_dir.mkdir(parents=True)
        previous = menu_dir / "menu_page_02.webp"
        Image.new("RGB", (2, 2), "blue").save(previous)
        original_bytes = previous.read_bytes()
        unrelated = menu_dir / "menu_page_01.webp"
        unrelated.write_bytes(b"original unindexed file")
        url = MENU_URL.split("=")[0] + "=s0"
        (menu_dir / "menu_images_info.json").write_text(json.dumps([{"file_name": previous.name, "url": url}]))
        result = await self.crawl(FixtureCrawler())
        self.assertTrue(result["success"])
        self.assertEqual(result["menu_saved_this_run"], 0)
        self.assertNotIn(url, self.requests)
        self.assertEqual(previous.read_bytes(), original_bytes)
        self.assertEqual(unrelated.read_bytes(), b"original unindexed file")

    async def test_new_photo_never_overwrites_a_reserved_filename(self):
        menu_dir = self.output / "Fixture Restaurant" / "menu"
        menu_dir.mkdir(parents=True)
        previous = menu_dir / "menu_page_01.webp"
        Image.new("RGB", (2, 2), "blue").save(previous)
        original_bytes = previous.read_bytes()
        index = menu_dir / "menu_images_info.json"
        indexed = {"file_name": previous.name, "url": "https://example.org/previous=s0"}
        index.write_text(json.dumps([indexed]))
        result = await self.crawl(FixtureCrawler())
        self.assertTrue(result["success"])
        self.assertEqual(result["menu_saved_this_run"], 1)
        records = json.loads(index.read_text())
        self.assertEqual(records[0], indexed)
        self.assertEqual(records[1]["file_name"], "menu_page_02.webp")
        self.assertEqual(previous.read_bytes(), original_bytes)

    async def test_corrupt_checkpoint_does_not_start_from_first_vendor(self):
        checkpoint = self.root / "progress.json"
        checkpoint.write_text("{")
        crawler = FixtureCrawler()
        code, _, _ = await self.run_batch(crawler, [{"title": "Fixture Restaurant", "url": MAPS_URL}])
        self.assertEqual(code, 1)
        self.assertEqual(crawler.urls, [])
        self.assertEqual(checkpoint.read_text(), "{")

    def test_retry_after_accepts_http_date_and_jitter_is_additive(self):
        retry = importlib.import_module("crawler_retry")
        now = datetime(2026, 12, 4, tzinfo=timezone.utc)
        header = format_datetime(now + timedelta(seconds=60), usegmt=True)
        with patch.object(retry.time, "monotonic", return_value=30), patch.object(retry.random, "uniform", return_value=1):
            self.assertEqual(retry.retry_after_deadline(header, now), 90)
            self.assertEqual(retry.RetryPolicy().delay_for(1, 90, rate_limited=True), 61)
