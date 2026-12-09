import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from multi_worker import merge_output, partition, prepare, worker_dir
from multi_worker_control import Traffic, TrafficPaused, current_traffic, atomic_json, exclusive_lock
from crawler_retry import CrawlFailure, http_failure


class MultiWorkerTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cache = cls.enterClassContext(TemporaryDirectory())
        cls.enterClassContext(patch.dict("os.environ", {"CRAWL4_AI_BASE_DIRECTORY": cache}))

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.config = self.root / "base.json"
        self.config.write_text("{}")
        self.source = self.root / "vendors.json"
        self.vendors = [{"stt": n, "title": "Tên trùng", "url": f"https://google.com/maps?cid={n}"}
                        for n in range(1, 4)]
        self.source.write_text(json.dumps(self.vendors))
        for number in (1, 2, 3):
            path = self.root / "profiles" / f"chrome_profile_worker_{number:02}"
            path.mkdir(parents=True)
            (path / ".activated").touch()

    def prepare(self, workers=2):
        return prepare(self.root, SimpleNamespace(config=self.config, input=self.source,
                                                  profiles_dir=None, limit=None, workers=workers))

    def test_partition_is_balanced_and_deduplicates_map_aliases(self):
        vendors = [{"stt": n, "url": f"https://google.com/maps?cid={n}"} for n in range(1, 1001)]
        vendors.append({"stt": 1001, "url": "https://www.google.com/maps/place/a/data=!1s0x1:0x3e8?hl=en"})
        groups, duplicates = partition(vendors, 3)
        self.assertEqual(list(map(len, groups)), [334, 333, 333])
        self.assertEqual([item[0] for group in groups for item in group], list(range(1, 1001)))
        self.assertEqual(duplicates, [{"source_index": 1001, "first": 1000, "stt": 1001}])

    def test_cooldown_rejects_both_phases_and_allows_one_recovery_probe(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 3.5, 300) for n in (1, 2))
        one.reserve_maps()
        with self.assertRaises(TrafficPaused):
            two.reserve_maps()
        with one.request("maps") as result:
            result(http_failure(429, "900"))
        self.assertGreater(two.wait_seconds(), 895)
        for phase in ("maps", "image"):
            with self.assertRaises(TrafficPaused), two.request(phase):
                pass
        with one.transaction() as state:
            state["until"] = time.time() - 1
        with two.request("image") as result:
            with self.assertRaises(TrafficPaused), one.request("image"):
                pass
            result(None)
        with self.assertRaises(TrafficPaused), one.request("image"):
            pass
        self.assertEqual(one.metrics["http_429"], 1)

    def test_captcha_blocks_other_worker_even_without_retry_after(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 0, 300) for n in (1, 2))
        with one.request("image") as result:
            result(CrawlFailure("Google CAPTCHA", "blocked", stop_batch=True))
        with self.assertRaises(TrafficPaused), two.request("image"):
            pass
        self.assertEqual(one.metrics["captcha"], 1)

    def test_two_maps_slots_overlap_with_staggered_starts(self):
        self.prepare()
        one, two, extra = (Traffic(self.root, n, 3.5, 300, maps_slots=2) for n in (1, 2, 2))
        with patch("multi_worker_control.time.time", return_value=1000.0) as clock:
            one.reserve_maps()
            with one.request("maps") as first:
                with self.assertRaises(TrafficPaused):
                    two.reserve_maps()
                clock.return_value = 1003.5
                two.reserve_maps()
                with two.request("maps") as second:
                    clock.return_value = 1007.0
                    self.assertIsNotNone(one.maps_lease)
                    self.assertIsNotNone(two.maps_lease)
                    with self.assertRaises(TrafficPaused):
                        extra.reserve_maps()
                    second(None)
                extra.reserve_maps()
                extra.release_maps()
                first(None)

    def test_shared_cooldown_denies_previously_reserved_maps_slot(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 3.5, 300, maps_slots=2) for n in (1, 2))
        one.reserve_maps()
        two.reserve_maps()
        with one.request("maps") as result:
            result(http_failure(503, "900"))
        with self.assertRaises(TrafficPaused), two.request("maps"):
            pass
        self.assertIsNone(two.maps_lease)
        with self.assertRaises(TrafficPaused), two.request("image"):
            pass
        self.assertGreater(two.wait_seconds(), 895)

    def test_captcha_in_one_of_two_active_maps_slots_blocks_the_next_requests(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 0, 300, maps_slots=2) for n in (1, 2))
        one.reserve_maps()
        two.reserve_maps()
        with one.request("maps") as first, two.request("maps") as second:
            first(CrawlFailure("Google CAPTCHA", "blocked", stop_batch=True))
            second(None)
        with self.assertRaises(TrafficPaused):
            two.reserve_maps()
        with self.assertRaises(TrafficPaused), two.request("image"):
            pass
        self.assertEqual(one.metrics["captcha"], 1)

    def test_503_cannot_shorten_a_persisted_cooldown(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 0, 300) for n in (1, 2))
        with one.request("image") as result:
            result(http_failure(503, "1200"))
        before = two.wait_seconds()
        two.extend(time.time() + 600, "shorter")
        self.assertAlmostEqual(two.wait_seconds(), before, delta=1)
        events = one.events_path.read_text()
        self.assertIn('"event": "cooldown"', events)

    def test_traffic_deferral_does_not_spend_a_makeup_attempt(self):
        import durable_crawler as durable

        manifest = self.prepare()
        directory = worker_dir(self.root, 1)
        config = json.loads((directory / "config.json").read_text())
        logger = durable.batch.CrawlLogger(config["log_file"], overwrite=False)
        ledger = durable.Ledger(directory / "state.json", config, manifest["workers"][0]["count"], [], logger)
        row = ledger.data["rows"][0]
        row.update(status="retry", tries=2, attempts=0)
        ledger.save()
        args = SimpleNamespace(profile_dir=manifest["workers"][0]["profile"], from_index=1, through=1,
                               single_pass=False, resume_after_review=False)
        traffic = Traffic(self.root, 1, 0, 300)

        @asynccontextmanager
        async def service(*args, **kwargs):
            yield object()

        process = AsyncMock(side_effect=[TrafficPaused(), (True, 0, 0, True, None, None, 0, 0)])
        token = current_traffic.set(traffic)
        try:
            with (patch.object(durable, "AsyncWebCrawler", service),
                  patch.object(durable, "create_image_http_client", service),
                  patch.object(traffic, "wait", AsyncMock()),
                  patch.object(durable.batch, "_process_vendor_with_retry", process)):
                self.assertEqual(asyncio.run(durable.run(ledger, config, logger, args)), 0)
        finally:
            current_traffic.reset(token)
        self.assertEqual(row["tries"], 3)
        self.assertEqual(row["status"], "empty")

    def test_image_503_defers_general_and_preserves_failure(self):
        import httpx
        from crawl_images import _run_vendor_crawl
        from crawler_retry import VendorAttempt

        self.prepare()
        one, two = (Traffic(self.root, n, 0, 300) for n in (1, 2))
        host = "https://lh3.googleusercontent.com/grass-cs/"
        attempt = VendorAttempt(payload={"menu_urls": [host + "menu-a", host + "menu-b"],
                                         "general_urls": [host + "general-a"],
                                         "general_gallery_status": "ready", "vendor_name": "Fixture"})
        requested = []

        def upstream(request):
            requested.append(str(request.url))
            return httpx.Response(503, text="temporarily unavailable")

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
                return await _run_vendor_crawl(
                    None, client, "https://www.google.com/maps?cid=1", attempt, save_dir=str(self.root),
                    download_concurrency=1, verbose=False,
                )

        token = current_traffic.set(one)
        try:
            result = asyncio.run(run())
        finally:
            current_traffic.reset(token)
        self.assertFalse(result["success"])
        self.assertEqual(attempt.failure.status, 503)
        self.assertEqual(len(requested), 1)
        self.assertIn("menu-a", requested[0])
        with self.assertRaises(TrafficPaused), two.request("image"):
            pass

    def test_missing_manifest_does_not_allow_replacing_existing_work(self):
        self.prepare()
        saved = worker_dir(self.root, 1) / "checkpoint.json"
        saved.write_text('{"current_index":2}')
        (self.root / "manifest.json").unlink()
        with self.assertRaisesRegex(ValueError, "phiên cũ"):
            self.prepare()
        self.assertEqual(saved.read_text(), '{"current_index":2}')

    def test_profiles_and_checkpoints_are_isolated(self):
        manifests = self.prepare(3)["workers"]
        self.assertEqual(len({w["cdp_port"] for w in manifests}), 3)
        self.assertEqual(len({w["profile"] for w in manifests}), 3)
        self.assertEqual(len({json.loads((worker_dir(self.root, i) / "config.json").read_text())["flag_file"]
                              for i in (1, 2, 3)}), 3)
        path = Path(manifests[0]["profile"]) / ".crawl-ai-profile.lock"
        with exclusive_lock(path):
            with self.assertRaises(BlockingIOError), exclusive_lock(path):
                pass

    def test_recovers_image_after_write_before_index(self):
        from PIL import Image
        from crawl_images import recover_image_index

        image = self.root / "general_01.webp"
        index = self.root / "general_images_info.json"
        record = {"file_name": image.name, "url": "https://example.test/photo"}
        journal = index.with_suffix(".json.pending")
        Image.new("RGB", (16, 16)).save(image)
        atomic_json(journal, record)
        token = current_traffic.set(object())
        try:
            self.assertEqual(recover_image_index(str(index), []), [record])
            self.assertEqual(recover_image_index(str(index), [record]), [record])
            self.assertFalse(journal.exists())
            self.assertEqual([image], list(self.root.glob("*.webp")))
        finally:
            current_traffic.reset(token)

    def test_merge_checks_identity_indexes_and_duplicate_names(self):
        from PIL import Image

        manifest = self.prepare(3)
        self.assertEqual(manifest["storage"], "direct_merged")
        manifest.pop("storage", None)
        atomic_json(self.root / "manifest.json", manifest)
        for worker in manifest["workers"]:
            directory = worker_dir(self.root, worker["id"])
            assignments = json.loads((self.root / worker["assignments"]).read_text())
            results = []
            for ass in assignments:
                vendor = ass["vendor"]
                index = ass["local_index"]
                out = directory / "output" / str(index) / "Tên trùng"
                img = out / "general" / "general_01.webp"
                img.parent.mkdir(parents=True)
                Image.new("RGB", (16, 16), (index, 0, 0)).save(img)
                atomic_json(img.parent / "general_images_info.json", [
                    {"url": "https://example.test/file", "file_name": img.name, "custom": True}
                ])
                atomic_json(out / "vendor_info.json", {"stt": vendor["stt"], "target_url": vendor["url"],
                                                      "total_general_images": 1, "custom": True})
                results.append({"index": index, "vendor": vendor, "status": "done"})
            atomic_json(directory / "state.json", {"rows": results})
        merge_output(self.root, manifest)
        merge_output(self.root, manifest)
        self.assertEqual(manifest["status"], "complete")
        self.assertEqual(manifest["merge"]["files_after"], 9)
        self.assertEqual(len(list((self.root / "merged").glob("*"))), 3)
        bad = next((self.root / "merged").rglob("*.webp"))
        bad.write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            merge_output(self.root, manifest)

    def test_direct_output_validates_two_worker_assignments_and_checksums(self):
        from PIL import Image

        manifest = self.prepare(2)
        merged = self.root / "merged"
        for worker in manifest["workers"]:
            directory = worker_dir(self.root, worker["id"])
            assignments = json.loads((self.root / worker["assignments"]).read_text())
            rows = []
            for assignment in assignments:
                vendor = assignment["vendor"]
                out = merged / assignment["output_name"]
                image = out / "general" / "general_01.webp"
                image.parent.mkdir(parents=True)
                Image.new("RGB", (16, 16)).save(image)
                atomic_json(image.parent / "general_images_info.json", [
                    {"url": f"https://example.test/{vendor['stt']}", "file_name": image.name}
                ])
                atomic_json(out / "vendor_info.json", {"stt": vendor["stt"], "target_url": vendor["url"],
                                                      "total_general_images": 1})
                rows.append({"index": assignment["local_index"], "vendor": vendor, "status": "done"})
            atomic_json(directory / "state.json", {"rows": rows})
            self.assertFalse((directory / "output").exists())
        rows[0]["status"] = "retry"
        atomic_json(directory / "state.json", {"rows": rows})
        with self.assertRaisesRegex(ValueError, "chưa chốt"):
            merge_output(self.root, manifest)
        rows[0]["status"] = "done"
        atomic_json(directory / "state.json", {"rows": rows})
        merge_output(self.root, manifest)
        self.assertEqual(manifest["merge"]["folders"], 3)
        self.assertEqual(manifest["merge"]["status"], "verified")
        merge_output(self.root, manifest)
        Image.new("RGB", (16, 16), "red").save(image)
        with self.assertRaisesRegex(ValueError, "khác kết quả đã xác minh"):
            merge_output(self.root, manifest)
        self.assertEqual(manifest["status"], "verification_failed")

    def test_direct_empty_vendor_may_have_only_empty_group_directories(self):
        manifest = self.prepare(2)
        for worker in manifest["workers"]:
            directory = worker_dir(self.root, worker["id"])
            assignments = json.loads((self.root / worker["assignments"]).read_text())
            rows = []
            for assignment in assignments:
                (self.root / "merged" / assignment["output_name"] / "general").mkdir(parents=True)
                rows.append({"index": assignment["local_index"], "vendor": assignment["vendor"], "status": "empty"})
            atomic_json(directory / "state.json", {"rows": rows})
        merge_output(self.root, manifest)
        self.assertEqual(manifest["status"], "complete")
        self.assertEqual(manifest["merge"]["files_after"], 0)

    def test_direct_empty_vendor_removes_precreated_folder_in_merged(self):
        import durable_crawler as durable

        manifest = self.prepare(2)
        for worker in manifest["workers"]:
            directory = worker_dir(self.root, worker["id"])
            config = json.loads((directory / "config.json").read_text())
            logger = durable.batch.CrawlLogger(config["log_file"], overwrite=False)
            ledger = durable.Ledger(directory / "state.json", config, worker["count"], [], logger)
            args = SimpleNamespace(profile_dir=worker["profile"], from_index=1, through=worker["count"],
                                   single_pass=False, resume_after_review=False)

            @asynccontextmanager
            async def service(*_args, **_kwargs):
                yield object()

            process = AsyncMock(return_value=(True, 0, 0, True, None, None, 0, 0))
            with (patch.object(durable, "AsyncWebCrawler", service),
                  patch.object(durable, "create_image_http_client", service),
                  patch.object(durable.batch, "_process_vendor_with_retry", process)):
                self.assertEqual(asyncio.run(durable.run(ledger, config, logger, args)), 0)

            assignments = json.loads((self.root / worker["assignments"]).read_text())
            for assignment in assignments:
                self.assertFalse((self.root / "merged" / assignment["output_name"]).exists())

        merge_output(self.root, manifest)
        self.assertEqual(manifest["status"], "complete")
        self.assertEqual(manifest["merge"]["status"], "verified")
        self.assertEqual(manifest["merge"]["folders"], 0)
        self.assertEqual(manifest["merge"]["files_after"], 0)

    def test_atomic_json_retries_permission_error_and_preserves_target_on_failure(self):
        target = self.root / "state.json"
        atomic_json(target, {"ok": 1})

        real_replace = os.replace
        attempts = {"count": 0}

        def flaky_replace(src, dst):
            attempts["count"] += 1
            if attempts["count"] <= 2:
                raise PermissionError(13, "Access is denied")
            return real_replace(src, dst)

        with patch("multi_worker_control.os.replace", side_effect=flaky_replace), patch("multi_worker_control.time.sleep"):
            atomic_json(target, {"ok": 2})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": 2})
        self.assertEqual(attempts["count"], 3)

        with patch("multi_worker_control.os.replace", side_effect=PermissionError(13, "Access is denied")), patch("multi_worker_control.time.sleep"):
            with self.assertRaises(PermissionError):
                atomic_json(target, {"ok": 3})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": 2})
        self.assertEqual(list(self.root.glob(".crawl-ai-*.tmp")), [])

    def test_activity_and_logger_ignore_oserror_during_shutdown(self):
        import json_crawler as batch

        self.prepare(1)
        traffic = Traffic(self.root, 1, 0, 10)
        logger = batch.CrawlLogger(str(self.root / "workers" / "worker_01" / "logs" / "crawler.log"), overwrite=False)

        with patch("multi_worker_control.atomic_json", side_effect=OSError(22, "Invalid argument")):
            traffic.activity("idle")

        with patch("builtins.open", side_effect=OSError(22, "Invalid argument")):
            logger.log("shutdown line", console=False)

    def test_sigbreak_cancels_durable_run_cleanly_without_unhandled_shutdown_error(self):
        if os.name != "nt":
            self.skipTest("Windows CTRL_BREAK_EVENT only")
        import signal
        import subprocess
        import sys

        manifest = self.prepare(1)
        worker = manifest["workers"][0]
        directory = worker_dir(self.root, worker["id"])
        script = f"""
import asyncio, json, signal, sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import durable_crawler as durable
from multi_worker_control import Traffic, current_traffic

def _handle_break(signum, frame):
    raise KeyboardInterrupt()
signal.signal(signal.SIGBREAK, _handle_break)

config = json.loads(open({str(directory / 'config.json')!r}, encoding='utf-8').read())
logger = durable.batch.CrawlLogger(config['log_file'], overwrite=False)
ledger = durable.Ledger({str(directory / 'state.json')!r}, config, 1, [], logger)
args = SimpleNamespace(profile_dir={worker['profile']!r}, from_index=1, through=1, single_pass=False, resume_after_review=False)
traffic = Traffic(Path({str(self.root)!r}), 1, 0, 10)
token = current_traffic.set(traffic)

@asynccontextmanager
async def fake_service(*_a, **_kw):
    yield object()

async def slow_vendor(*_a, **_kw):
    print('READY_FOR_BREAK', flush=True)
    await asyncio.sleep(30)
    return (True, 0, 0, True, None, None, 0, 0)

try:
    with patch.object(durable, 'AsyncWebCrawler', fake_service), \\
         patch.object(durable, 'create_image_http_client', fake_service), \\
         patch.object(durable.batch, '_process_vendor_with_retry', slow_vendor), \\
         patch('multi_worker_control.atomic_json', side_effect=OSError(22, 'Invalid argument')):
        rc = asyncio.run(durable.run(ledger, config, logger, args))
    sys.exit(rc)
finally:
    current_traffic.reset(token)
"""
        proc = subprocess.Popen(
            [sys.executable, "-u", "-c", script],
            cwd=str(Path(__file__).resolve().parent.parent),
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            ready = False
            lines = []
            for _ in range(200):
                line = proc.stdout.readline()
                if not line:
                    break
                lines.append(line)
                if "READY_FOR_BREAK" in line:
                    ready = True
                    break
            self.assertTrue(ready, "".join(lines))
            proc.send_signal(signal.CTRL_BREAK_EVENT)
            output, _ = proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

        self.assertEqual(proc.returncode, 130, output)
        self.assertNotIn("unhandled exception during asyncio.run() shutdown", output)
