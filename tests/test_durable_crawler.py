import asyncio
from contextlib import asynccontextmanager
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from PIL import Image


class DurableCrawlerTests(IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cache = cls.enterClassContext(TemporaryDirectory())
        with patch.dict("os.environ", {"CRAWL4_AI_BASE_DIRECTORY": cache}):
            cls.durable = importlib.import_module("durable_crawler")
            cls.batch = cls.durable.batch

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.input = self.root / "vendors.json"
        self.state = self.root / "durable.json"
        self.input.write_text(json.dumps([
            {"stt": n, "title": f"Vendor {n}", "url": f"https://www.google.com/maps/place/{n}"}
            for n in range(1, 4)
        ]))
        self.config = {**self.batch.DEFAULT_CONFIG, "input_json": str(self.input),
                       "output_dir": str(self.root / "output"), "flag_file": str(self.root / "main.json"),
                       "delay_between_vendors_sec": 0.0, "delay_jitter_sec": 0.0, "retry_jitter_sec": 0.0}
        self.logger = self.batch.CrawlLogger(str(self.root / "crawler.log"), overwrite=False)
        self.args = SimpleNamespace(profile_dir=str(self.root), from_index=1, through=3,
                                    single_pass=True, resume_after_review=False)
        self.policy = self.durable.RetryPolicy.from_config(self.config)

    def ledger(self, history=()):
        return self.durable.Ledger(self.state, self.config, 3, history, self.logger)

    async def fake_run(self, ledger, process):
        @asynccontextmanager
        async def service(*args, **kwargs):
            yield object()

        with (
            patch.object(self.durable, "AsyncWebCrawler", service),
            patch.object(self.durable, "create_image_http_client", service),
            patch.object(self.batch, "_process_vendor_with_retry", process),
        ):
            return await self.durable.run(ledger, self.config, self.logger, self.args)

    def test_verified_history_does_not_requeue_completed_vendor(self):
        main = {"current_index": 3, "current_stt": 3}
        self.batch.save_flag(self.config["flag_file"], main)
        history = self.root / "history.jsonl"
        rows = [
            {"event": "finished", "index": 1, "stt": 1, "success": True},
            {"event": "finished", "index": 2, "stt": 2, "failed": True, "error": "timeout"},
        ]
        history.write_text("".join(json.dumps(row) + "\n" for row in rows))
        ledger = self.ledger([history])
        self.assertEqual(ledger.choose(1, 3, False)["index"], 3)
        ledger.success(ledger.data["rows"][2], empty=True)
        reopened = self.ledger()
        reopened.update_main_flag()
        self.assertEqual(self.batch.load_flag(self.config["flag_file"])["current_index"], 4)
        self.assertEqual(reopened.choose(1, 3, False)["index"], 2)
        self.assertEqual(reopened.summary(), {"done": 1, "empty": 1, "pending": 0, "retry": 1, "manual": 0})

    async def test_restart_preserves_retry_after_and_sends_no_requests_early(self):
        ledger = self.ledger()
        row = ledger.data["rows"][0]
        ledger.started(row)
        failure = self.durable.CrawlFailure("HTTP 429", "blocked", retryable=True, status=429,
                                            retry_after=time.monotonic() + 600)
        ledger.failed(row, failure, self.policy, exhausted=False)

        reopened = self.ledger()
        self.assertGreaterEqual(reopened.data["blocked_until"] - time.time(), 598)
        self.assertEqual(reopened.choose(1, 3, True)["attempts"], 1)
        process = AsyncMock()
        self.assertEqual(await self.fake_run(reopened, process), 0)
        process.assert_not_awaited()

    async def test_restart_after_partial_download_resumes_same_vendor(self):
        self.args.through = 1
        ledger = self.ledger()

        async def interrupt(crawler, client, vendor, flag, flag_file, *args, **kwargs):
            flag["current_menu_done"] = True
            self.batch.save_flag(flag_file, flag)
            raise asyncio.CancelledError

        self.assertEqual(await self.fake_run(ledger, interrupt), 130)
        reopened = self.ledger()
        self.assertEqual(reopened.choose(1, 1, True)["attempts"], 1)

        async def finish(crawler, client, vendor, flag, *args, **kwargs):
            self.assertEqual(vendor["stt"], 1)
            self.assertTrue(flag["current_menu_done"])
            self.assertFalse(flag["current_general_done"])
            return True, 0, 1, False, None, None, 0, 0.0

        self.assertEqual(await self.fake_run(reopened, finish), 0)
        final = self.ledger()
        self.assertEqual(final.data["rows"][0]["status"], "done")
        self.assertEqual(final.data["rows"][0]["tries"], 2)
        self.assertIsNone(final.choose(1, 1, False))
        self.assertEqual(self.batch.load_flag(self.config["flag_file"])["current_index"], 2)

    def test_gateway_outage_escalates_and_selects_only_the_probe(self):
        ledger = self.ledger()
        row = ledger.data["rows"][0]
        failure = self.durable.CrawlFailure("HTTP 503", "gateway_upstream", retryable=True, status=503)
        for level, seconds in enumerate((300, 900, 1800, 3600, 3600), 1):
            now = time.time()
            ledger.failed(row, failure, self.policy, exhausted=True)
            self.assertEqual(ledger.data["outage_level"], level)
            self.assertAlmostEqual(ledger.data["blocked_until"] - now, seconds, delta=1)
            self.assertEqual(ledger.choose(1, 3, False)["index"], 1)
            self.assertIsNone(ledger.choose(2, 3, False))
            self.assertIsNone(ledger.choose(1, 3, True))
        ledger.success(row, empty=False)
        self.assertEqual(ledger.data["blocked_until"], 0)
        self.assertEqual(ledger.data["outage_level"], 0)

    def test_queued_attempts_wait_short_queue_delays(self):
        ledger = self.ledger()
        row = ledger.data["rows"][0]
        failure = self.durable.CrawlFailure("Timeout h1", "timeout", retryable=True)
        for status, tries, exhausted, seconds in (
            ("pending", 1, False, 5),
            ("pending", 1, True, 25),
            ("retry", 1, False, 25),
            ("retry", 2, False, 30),
            ("retry", 3, True, 30),
        ):
            with self.subTest(tries=tries, exhausted=exhausted):
                row.update(status=status, tries=tries, attempts=1)
                now = time.time()
                ledger.failed(row, failure, self.policy, exhausted)
                self.assertAlmostEqual(row["eligible_at"] - now, seconds, delta=1)

    def test_waiting_retry_does_not_block_another_ready_vendor(self):
        ledger = self.ledger()
        waiting, ready, pending = ledger.data["rows"]
        waiting.update(status="retry", tries=6, attempts=2, eligible_at=time.time() + 900)
        ready.update(status="retry", tries=4)
        self.assertEqual(ledger.choose(1, 3, False), pending)
        self.assertEqual(ledger.choose(1, 2, False), ready)
        self.assertEqual(ledger.choose(1, 1, False), waiting)
        ready["eligible_at"] = time.time() + 600
        self.assertEqual(ledger.choose(1, 2, False), ready)

    async def test_verification_holds_even_after_reopening(self):
        ledger = self.ledger()
        row = ledger.data["rows"][0]
        row["tries"] = self.durable.MAX_VENDOR_TRIES
        failure = self.durable.CrawlFailure("Google yêu cầu xác minh", "blocked", stop_batch=True)
        ledger.failed(row, failure, self.policy, exhausted=False)
        process = AsyncMock()
        self.assertEqual(await self.fake_run(self.ledger(), process), 2)
        process.assert_not_awaited()

    async def test_resume_finalizes_capped_vendor_without_another_request(self):
        self.args.through = 1
        self.args.single_pass = False
        ledger = self.ledger()
        row = ledger.data["rows"][0]
        row.update(status="retry", tries=self.durable.MAX_VENDOR_TRIES,
                   reason="Timeout h1", eligible_at=time.time() + 600)
        directory = self.root / "output" / "Vendor 1"
        (directory / "menu").mkdir(parents=True)
        (directory / "menu" / "menu_images_info.json").write_text("[]")
        (directory / "vendor_info.json").write_text(json.dumps({
            "stt": row["vendor"]["stt"],
            "target_url": row["vendor"]["url"],
        }))
        ledger.save()

        process = AsyncMock()
        self.assertEqual(await self.fake_run(self.ledger(), process), 0)
        process.assert_not_awaited()
        row = self.ledger().data["rows"][0]
        self.assertEqual(row["status"], "empty")
        self.assertEqual(row["tries"], self.durable.MAX_VENDOR_TRIES)
        self.assertEqual(row["reason"], "Timeout h1")
        self.assertTrue(row["retry_limit_reached"])
        self.assertFalse(directory.exists())

    async def test_acknowledging_captcha_on_last_try_retries_same_vendor(self):
        self.args.through = 1
        self.args.single_pass = False
        self.args.resume_after_review = True
        ledger = self.ledger()
        row = ledger.data["rows"][0]
        row["tries"] = self.durable.MAX_VENDOR_TRIES
        ledger.failed(row, self.durable.CrawlFailure("CAPTCHA", "blocked", stop_batch=True),
                      self.policy, exhausted=True)
        self.config["empty_vendor_delay_sec"] = 0
        process = AsyncMock(return_value=(True, 0, 0, True, None, None, 0, 0))
        self.assertEqual(await self.fake_run(self.ledger(), process), 0)
        process.assert_awaited_once()
        row = self.ledger().data["rows"][0]
        self.assertEqual(row["tries"], self.durable.MAX_VENDOR_TRIES)
        self.assertFalse(row.get("retry_limit_reached"))

    async def test_tenth_attempt_preserves_partial_image_and_retry_after(self):
        self.args.through = 1
        ledger = self.ledger()
        row = ledger.data["rows"][0]
        row.update(status="retry", attempts=1, tries=self.durable.MAX_VENDOR_TRIES - 1)
        photo = self.root / "output" / "Vendor 1" / "menu" / "saved_photo.jpg"
        photo.parent.mkdir(parents=True)
        Image.new("RGB", (2, 2)).save(photo)
        original = photo.read_bytes()

        async def fail(*args, attempt_state, **kwargs):
            attempt_state.failure = self.durable.CrawlFailure(
                "HTTP 429", "rate_limited", retryable=True, status=429,
                retry_after=time.monotonic() + 1800,
            )
            return False, 0, 0, False, "HTTP 429", None, 0, 0.0

        process = AsyncMock(side_effect=fail)
        self.assertEqual(await self.fake_run(ledger, process), 0)
        process.assert_awaited_once()
        final = self.ledger()
        row = final.data["rows"][0]
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["tries"], self.durable.MAX_VENDOR_TRIES)
        self.assertTrue(row["retry_limit_reached"])
        self.assertEqual(photo.read_bytes(), original)
        self.assertGreaterEqual(final.data["blocked_until"] - time.time(), 1798)
        self.assertIsNone(final.data["probe_index"])

    async def test_incomplete_page_caps_at_three_tries_while_other_errors_keep_four(self):
        self.args.through = 2
        ledger = self.ledger()
        max_attempts = self.config["max_retries"]
        ledger.data["rows"][0].update(status="retry", attempts=max_attempts, tries=self.durable.GALLERY_UNAVAILABLE_MAX_TRIES - 1)
        ledger.data["rows"][1].update(status="retry", attempts=max_attempts, tries=self.durable.GALLERY_UNAVAILABLE_MAX_TRIES - 1)
        ledger.save()

        async def fail_by_vendor(_crawler, _client, vendor, *_args, attempt_state, **_kwargs):
            if str(vendor["stt"]) == "1":
                attempt_state.failure = self.durable.CrawlFailure(
                    "Chưa mở được thư viện ảnh của nhà hàng", "incomplete_page", retryable=True,
                )
            else:
                attempt_state.failure = self.durable.CrawlFailure(
                    "Timeout 60000ms", "timeout", retryable=True,
                )
            return False, 0, 0, False, attempt_state.failure.reason, None, 0, 0.0

        self.args.single_pass = True
        await self.fake_run(ledger, AsyncMock(side_effect=fail_by_vendor))

        final = self.ledger()
        row1, row2 = final.data["rows"][0], final.data["rows"][1]
        self.assertEqual(row1["status"], "empty")
        self.assertEqual(row1["tries"], self.durable.GALLERY_UNAVAILABLE_MAX_TRIES)
        self.assertTrue(row1["retry_limit_reached"])
        self.assertEqual(row2["status"], "retry")
        self.assertEqual(row2["tries"], self.durable.GALLERY_UNAVAILABLE_MAX_TRIES)
        self.assertFalse(row2.get("retry_limit_reached", False))
