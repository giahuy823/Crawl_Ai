import asyncio
import errno
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch

from multi_worker import merge_output, partition, prepare, review_resume_request, supervise, verify_worker, worker_dir
from multi_worker_control import Traffic, TrafficPaused, current_traffic, atomic_json, exclusive_lock
from crawler_retry import CrawlFailure, http_failure, verification_failure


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

    def test_guest_profiles_recreated_after_runtime_loss_without_activating_them(self):
        local = Path(self.enterContext(TemporaryDirectory()))
        args = SimpleNamespace(config=self.config, input=self.source, profiles_dir=None,
                               limit=None, workers=2, guest=True)
        with patch("multi_worker.REPO", local):
            manifest = prepare(self.root, args)
            for worker in manifest["workers"]:
                directory, profile = verify_worker(self.root, worker)
                self.assertTrue(profile.is_relative_to(local))
                self.assertFalse((profile / ".activated").exists())
                profile.rmdir()
                verify_worker(self.root, worker)
                self.assertTrue(profile.is_dir())
                self.assertTrue(directory.is_relative_to(self.root))
            self.assertNotEqual(*[worker["profile"] for worker in manifest["workers"]])
            with self.assertRaises(ValueError):
                verify_worker(self.root, {**worker, "profile": str(self.root / "unexpected")})

    def test_login_requires_matching_profile_and_honors_review_deadline(self):
        from login_account import review_url
        worker = self.prepare(1)["workers"][0]
        directory = worker_dir(self.root, 1)
        atomic_json(directory / "state.json", {"review": 2, "rows": [{"vendor": v} for v in self.vendors]})
        self.assertEqual(review_url(self.root, 1, worker["profile"]), self.vendors[1]["url"])
        with self.assertRaises(ValueError):
            review_url(self.root, 1, self.root / "other")
        atomic_json(directory / "review.json", {"until": time.time() + 60})
        with self.assertRaisesRegex(ValueError, "đợi"):
            review_url(self.root, 1, worker["profile"])

    def test_atomic_checkpoint_retries_transient_replace_error(self):
        from os import replace

        target = self.root / "checkpoint.json"
        atomic_json(target, {"current_index": 1})

        def replace_with_fault(source, destination):
            self.assertEqual(json.loads(target.read_text()), {"current_index": 1})
            if writer.call_count == 1:
                raise OSError(errno.EIO, "injected error", str(destination))
            replace(source, destination)

        with patch("multi_worker_control.os.replace", side_effect=replace_with_fault) as writer:
            atomic_json(target, {"current_index": 2})
        self.assertEqual(writer.call_count, 2)
        self.assertEqual(json.loads(target.read_text()), {"current_index": 2})
        self.assertFalse(list(self.root.glob(".crawl-ai-*.tmp")))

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

    def test_captcha_only_blocks_its_worker_and_records_each_review(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 0, 300) for n in (1, 2))
        with one.request("image") as result:
            result(CrawlFailure("Google CAPTCHA", "blocked", stop_batch=True))
        with self.assertRaises(TrafficPaused), one.request("image"):
            pass
        with two.request("image") as result:
            result(CrawlFailure("Google yêu cầu xác minh", "blocked", stop_batch=True))
        state = json.loads((self.root / "traffic.json").read_text())
        self.assertIsNone(state["review"])
        self.assertNotIn("worker_reviews", state)
        self.assertEqual(json.loads(one.review_path.read_text())["worker"], 1)
        self.assertEqual(json.loads(two.review_path.read_text())["worker"], 2)
        self.assertEqual(one.metrics["captcha"], 1)

    def test_image_spacing_and_captcha_are_independent(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 0, 300, image_spacing=1.25) for n in (1, 2))
        now = 1000.0

        def advance(seconds):
            nonlocal now
            self.assertEqual(seconds, 1.25)
            now += seconds

        with (patch("multi_worker_control.time.time", side_effect=lambda: now),
              patch("multi_worker_control.time.sleep", side_effect=advance) as sleep):
            with one.request("image") as result:
                result(verification_failure("CAPTCHA", 429, "60"))
            with two.request("image") as result:
                result(None)
            with self.assertRaises(TrafficPaused), one.request("image"):
                self.fail("Worker awaiting review sent another request")
        sleep.assert_called_once()
        self.assertEqual(two.metrics["image_ok"], 1)

    def test_http_403_without_challenge_keeps_shared_review(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 0, 300) for n in (1, 2))
        with one.request("image") as result:
            result(http_failure(403))
        with self.assertRaises(TrafficPaused), two.request("image"):
            pass
        state = json.loads((self.root / "traffic.json").read_text())
        self.assertEqual(state["review"]["worker"], 1)
        self.assertFalse(one.review_path.exists())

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

    def test_captcha_with_http_429_does_not_start_a_shared_cooldown(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 0, 300, maps_slots=2) for n in (1, 2))
        one.reserve_maps()
        two.reserve_maps()
        with one.request("maps") as first, two.request("maps") as second:
            first(CrawlFailure("Google CAPTCHA", "blocked", status=429, stop_batch=True))
            second(None)
        self.assertEqual(two.wait_seconds(), 0)
        with self.assertRaises(TrafficPaused):
            one.reserve_maps()
        two.reserve_maps()
        with two.request("maps") as result:
            result(None)
        self.assertEqual(one.metrics["captcha"], 1)

    def test_captcha_with_retry_after_persists_only_its_worker_deadline(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 0, 300) for n in (1, 2))
        with one.request("image") as result:
            with patch.object(one, "transaction", side_effect=AssertionError("CAPTCHA took the shared lock")):
                result(verification_failure("Google CAPTCHA", 429, "40"))
        self.assertAlmostEqual(json.loads(one.review_path.read_text())["until"] - time.time(), 40, delta=2)
        self.assertEqual(two.wait_seconds(), 0)
        with two.request("image") as result:
            result(None)
        with self.assertRaises(TrafficPaused), one.request("image"):
            pass

    def test_captcha_releases_the_shared_probe_for_the_peer(self):
        self.prepare()
        one, two = (Traffic(self.root, n, 0, 300, maps_slots=2) for n in (1, 2))
        with one.transaction() as state:
            state["recovery"] = True
        one.reserve_maps()
        with one.request("maps") as result:
            result(verification_failure("Google CAPTCHA", 503, "40"))
            self.assertIsNone(one.maps_lease)
            self.assertEqual(two.wait_seconds(), 0)
            with two.request("image") as peer_result:
                peer_result(None)

    def test_supervisor_lets_peer_complete_and_resumes_only_acknowledged_worker(self):
        manifest = self.prepare()
        children = {}

        def launch(command, **kwargs):
            number = int(command[command.index("--_worker") + 1])
            child = children[number] = Mock(pid=10000 + number)

            def poll():
                state_path = worker_dir(self.root, number) / "state.json"
                if number == 1 and "--acknowledge-review" not in command:
                    if 2 not in children:
                        return None
                    traffic = Traffic(self.root, 1, 0, 300)
                    with traffic.request("image") as result:
                        result(CrawlFailure("Google CAPTCHA", "blocked", stop_batch=True))
                    atomic_json(state_path, {"review": 1, "rows": [{"status": "manual"}]})
                    return 2
                count = manifest["workers"][number - 1]["count"]
                if "--acknowledge-review" in command:
                    Traffic(self.root, number, 0, 300).review_path.unlink(missing_ok=True)
                atomic_json(state_path, {"review": None, "rows": [{"status": "empty"}] * count})
                return 0

            child.poll.side_effect = poll
            return child

        with (exclusive_lock(self.root / "supervisor.lock") as lock,
              patch("multi_worker.subprocess.Popen", side_effect=launch) as popen,
              patch("multi_worker.time.sleep"), patch("multi_worker.merge_output")):
            self.assertEqual(supervise(self.root, manifest, {1, 2}, lock, False), 2)
            self.assertEqual([worker["status"] for worker in manifest["workers"]], ["review", "complete"])
            children[2].send_signal.assert_not_called()
            traffic = Traffic(self.root, 1, 0, 300)
            review = json.loads(traffic.review_path.read_text())
            traffic.review_path.unlink()
            deadline = time.time() + 300
            with traffic.transaction() as state:
                state.update(review=review, until=deadline, worker=1, reason=review["reason"], recovery=True)
            self.assertEqual(supervise(self.root, manifest, {2}, lock, False), 2)
            self.assertEqual(traffic.wait_seconds(), 0)
            self.assertEqual(json.loads(traffic.review_path.read_text())["until"], deadline)
            self.assertEqual(popen.call_count, 2)
            self.assertEqual(supervise(self.root, manifest, {1}, lock, True), 0)
            self.assertEqual(popen.call_count, 3)
            self.assertIn("--acknowledge-review", popen.call_args.args[0])
        self.assertFalse(traffic.review_path.exists())

    def test_supervisor_resumes_reviewed_worker_while_the_peer_is_active(self):
        manifest = self.prepare()
        first = Traffic(self.root, 1, 0, 300)
        workers = manifest["workers"]
        request = None

        def finish(number):
            count = workers[number - 1]["count"]
            atomic_json(worker_dir(self.root, number) / "state.json", {"rows": [{"status": "empty"}] * count})
            return 0

        def challenge():
            if workers[1]["status"] != "running":
                return None
            with first.request("image") as result:
                result(verification_failure("Google CAPTCHA", 429, "40"))
            return 2

        def peer():
            nonlocal request
            if request is None and workers[0]["status"] == "review":
                request = review_resume_request(self.root, 1)
                atomic_json(request, {})
            return finish(2) if workers[0]["status"] == "complete" else None

        def resume():
            self.assertEqual(workers[1]["status"], "running")
            first.review_path.unlink()
            return finish(1)

        children = [Mock(pid=10001), Mock(pid=10002), Mock(pid=10003)]
        for child, poll in zip(children, (challenge, peer, resume)):
            child.poll.side_effect = poll
        with (exclusive_lock(self.root / "supervisor.lock") as lock,
              patch("multi_worker.subprocess.Popen", side_effect=children) as popen,
              patch("multi_worker.time.sleep"), patch("multi_worker.merge_output")):
            self.assertEqual(supervise(self.root, manifest, {1, 2}, lock, False), 0)

        self.assertEqual(popen.call_count, 3)
        self.assertIn("--acknowledge-review", popen.call_args.args[0])
        children[1].send_signal.assert_not_called()
        self.assertFalse(request.exists())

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

    def test_from_index_with_limit_dotted_stt_retry_spacing_resume_and_merge(self):
        import durable_crawler as durable
        from PIL import Image

        vendors = []
        for idx in range(1, 16):
            stt = "12.1" if idx == 13 else str(idx if idx < 13 else idx - 1)
            vendors.append({
                "stt": stt,
                "title": f"Quán {stt}",
                "url": f"https://maps.google.com/?cid={9000 + idx}",
            })
        self.source.write_text(json.dumps(vendors, ensure_ascii=False), encoding="utf-8")

        manifest = prepare(self.root, SimpleNamespace(
            config=self.config, input=self.source, workers=2, limit=4, from_index=11, profiles_dir=None
        ))
        self.assertEqual(manifest["from_index"], 11)
        self.assertEqual(manifest["total"], 4)

        w1_assign = json.loads((self.root / manifest["workers"][0]["assignments"]).read_text(encoding="utf-8"))
        w2_assign = json.loads((self.root / manifest["workers"][1]["assignments"]).read_text(encoding="utf-8"))
        self.assertEqual([a["source_index"] for a in w1_assign], [11, 12])
        self.assertEqual([a["local_index"] for a in w1_assign], [1, 2])
        self.assertEqual([a["source_index"] for a in w2_assign], [13, 14])
        self.assertEqual([a["local_index"] for a in w2_assign], [1, 2])
        self.assertEqual(w2_assign[0]["vendor"]["stt"], "12.1")
        self.assertEqual(w2_assign[0]["output_name"], "12.1 - Quán 12.1")

        # Worker 1 completes its 2 vendors (source_index 11, 12) normally
        for entry in w1_assign:
            out_dir = self.root / "merged" / entry["output_name"]
            image = out_dir / "general" / "general_01.webp"
            image.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (16, 16)).save(image)
            atomic_json(image.parent / "general_images_info.json", [
                {"url": f"https://example.test/{entry['vendor']['stt']}", "file_name": image.name}
            ])
            atomic_json(out_dir / "vendor_info.json", {
                "stt": entry["vendor"]["stt"], "target_url": entry["vendor"]["url"], "total_general_images": 1
            })
        atomic_json(worker_dir(self.root, 1) / "state.json", {
            "rows": [{"index": a["local_index"], "vendor": a["vendor"], "status": "done"} for a in w1_assign]
        })

        # Worker 2 hits timeout + 503 on first pass, persists retry state & cooldown, then resumes
        w2_dir = worker_dir(self.root, 2)
        config = json.loads((w2_dir / "config.json").read_text(encoding="utf-8"))
        logger = durable.batch.CrawlLogger(config["log_file"], overwrite=False)
        ledger = durable.Ledger(w2_dir / "state.json", config, 2, [], logger)
        args = SimpleNamespace(profile_dir=manifest["workers"][1]["profile"], from_index=1, through=2,
                               single_pass=True, resume_after_review=False)
        traffic = Traffic(self.root, 2, spacing=2.0, cooldown=30.0, maps_slots=2)

        @asynccontextmanager
        async def fake_service(*_a, **_kw):
            yield object()

        async def fail_then_ok(_crawler, _client, vendor, flag, flag_file, _prefix, vendor_dir, _cfg, _logger, *, attempt_state=None):
            if not hasattr(fail_then_ok, "calls"):
                fail_then_ok.calls = 0
            fail_then_ok.calls += 1
            if fail_then_ok.calls == 1:
                attempt_state.failure = http_failure(503, "350")
                return (False, 0, 0, False, "HTTP 503", None, 0, 0)
            out_dir = Path(vendor_dir)
            image = out_dir / "general" / "general_01.webp"
            image.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (16, 16)).save(image)
            atomic_json(image.parent / "general_images_info.json", [
                {"url": f"https://example.test/{vendor['stt']}", "file_name": image.name}
            ])
            atomic_json(out_dir / "vendor_info.json", {
                "stt": vendor["stt"], "target_url": vendor["url"], "total_general_images": 1
            })
            flag["current_menu_done"] = True
            flag["current_general_done"] = True
            durable.batch.save_flag(flag_file, flag)
            return (True, 0, 1, False, None, None, 0, 0)

        token = current_traffic.set(traffic)
        try:
            with (patch.object(durable, "AsyncWebCrawler", fake_service),
                  patch.object(durable, "create_image_http_client", fake_service),
                  patch.object(durable.batch, "_process_vendor_with_retry", fail_then_ok)):
                rc1 = asyncio.run(durable.run(ledger, config, logger, args))
            self.assertEqual(rc1, 0)
            self.assertGreater(traffic.wait_seconds(), 0.0)

            saved_state = json.loads((w2_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_state["rows"][0]["status"], "pending")
            self.assertEqual(saved_state["rows"][0]["attempts"], 1)
            self.assertEqual(saved_state["rows"][0]["vendor"]["stt"], "12.1")
            self.assertEqual(saved_state["rows"][0]["tries"], 1)
            self.assertGreater(saved_state["blocked_until"], 0.0)
            ckpt = json.loads((w2_dir / "checkpoint.json").read_text(encoding="utf-8"))
            self.assertEqual(ckpt["current_stt"], "12.1")

            # Resume after cooldown clears
            saved_state["blocked_until"] = 0.0
            saved_state["rows"][0]["eligible_at"] = 0.0
            atomic_json(w2_dir / "state.json", saved_state)
            atomic_json(self.root / "traffic.json", {"until": 0, "next_maps": 0, "next_request": 0, "recovery": False, "review": None, "reason": None, "worker": None})

            ledger2 = durable.Ledger(w2_dir / "state.json", config, 2, [], logger)
            args2 = SimpleNamespace(profile_dir=manifest["workers"][1]["profile"], from_index=1, through=2,
                                    single_pass=False, resume_after_review=False)
            with (patch.object(durable, "AsyncWebCrawler", fake_service),
                  patch.object(durable, "create_image_http_client", fake_service),
                  patch.object(durable.batch, "_process_vendor_with_retry", fail_then_ok)):
                rc2 = asyncio.run(durable.run(ledger2, config, logger, args2))
            self.assertEqual(rc2, 0)
        finally:
            current_traffic.reset(token)

        merge_output(self.root, manifest)
        self.assertEqual(manifest["status"], "complete")
        self.assertEqual(manifest["merge"]["status"], "verified")
        self.assertEqual(manifest["merge"]["folders"], 4)

    def test_cli_rejects_from_index_on_resume(self):
        import subprocess
        import sys

        proc = subprocess.run(
            [sys.executable, "multi_worker.py", "--resume", "--from-index", "50"],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--from-index", proc.stderr)

    def test_terminal_formatter_filters_noise_and_formats_events(self):
        from multi_worker import _format_worker_terminal_line

        self.assertIsNone(_format_worker_terminal_line(1, "=" * 72))
        self.assertIsNone(_format_worker_terminal_line(1, "  Crawl4AI Cloud is live: the same crawler, hosted."))
        self.assertIsNone(_format_worker_terminal_line(1, "SUCCESS: The process with PID 1234 has been terminated."))
        self.assertIsNone(_format_worker_terminal_line(1, "[16:26:52] [DURABLE] Tải tuần tự, nghỉ 1s sau mỗi ảnh."))
        self.assertIsNone(_format_worker_terminal_line(1, "[16:26:52] [DURABLE] Đã xóa thư mục 0 ảnh của vendor 7."))
        self.assertIsNone(_format_worker_terminal_line(1, '[16:26:52] [DURABLE] {"done": 1, "empty": 0}'))

        self.assertEqual(
            _format_worker_terminal_line(1, "[16:26:57] [DURABLE] Vendor 12.1 1/50, lượt 1."),
            "[W1 16:26:57] ▶ Vendor 12.1 (1/50) | Lượt 1",
        )
        self.assertEqual(
            _format_worker_terminal_line(2, "[16:27:11] [DURABLE] Vendor 1 hoàn tất (Menu +2, General +5, 0 ảnh=False)."),
            "[W2 16:27:11] ✓ Vendor 1 xong | Menu +2, General +5",
        )
        self.assertEqual(
            _format_worker_terminal_line(2, "[16:27:11] [DURABLE] Vendor 1 hoàn tất (Menu +0, General +0, 0 ảnh=True)."),
            "[W2 16:27:11] ○ Vendor 1 xong | 0 ảnh (bỏ qua)",
        )
        self.assertEqual(
            _format_worker_terminal_line(1, "[16:30:29] [DURABLE] Chờ 5.4s trước vendor 7."),
            "[W1 16:30:29] ⏳ Chờ 5.4s (vendor 7)",
        )

    def test_from_index_100_limit_10_invalid_102_empty_folder_and_duplicate_stt(self):
        import contextlib
        import io
        import durable_crawler as durable
        from multi_worker import progress
        from PIL import Image

        records = []
        for idx in range(1, 115):
            if idx == 102:
                records.append({"stt": "102", "title": "Quán 102 Thiếu URL", "url": ""})
            elif idx == 103:
                records.append({"stt": "121.1", "title": "Nhà hàng B", "url": "https://maps.google.com/?cid=10300"})
            else:
                records.append({"stt": str(idx), "title": f"Quán {idx}", "url": f"https://maps.google.com/?cid={10000 + idx}"})
        self.source.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

        stderr_buf = io.StringIO()
        with contextlib.redirect_stderr(stderr_buf):
            manifest = prepare(self.root, SimpleNamespace(
                config=self.config, input=self.source, workers=2, limit=10, from_index=100, profiles_dir=None
            ))
        self.assertIn("[SKIP_INVALID] Bản ghi #102 (stt=102)", stderr_buf.getvalue())
        self.assertEqual(manifest["from_index"], 100)
        self.assertEqual(manifest["total"], 9)
        self.assertEqual(manifest["invalid"], 1)

        all_assign = []
        for w in manifest["workers"]:
            all_assign.extend(json.loads((self.root / w["assignments"]).read_text(encoding="utf-8")))
        self.assertEqual([a["vendor"]["stt"] for a in all_assign], ["100", "101", "121.1", "104", "105", "106", "107", "108", "109"])
        self.assertEqual(all_assign[0]["output_name"], "100 - Quán 100")
        self.assertEqual(all_assign[1]["output_name"], "101 - Quán 101")
        self.assertEqual(all_assign[2]["output_name"], "121.1 - Nhà hàng B")

        # Run both workers: stt=100 is empty (0 images, no folder created), rest have 1 image
        @asynccontextmanager
        async def fake_service(*_a, **_kw):
            yield object()

        async def mock_process(_crawler, _client, vendor, flag, flag_file, _prefix, vendor_dir, _cfg, _logger, *, attempt_state=None):
            if vendor["stt"] == "100":
                return (True, 0, 0, True, None, None, 0, 0)
            out_dir = Path(vendor_dir)
            image = out_dir / "general" / "general_01.webp"
            image.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (16, 16)).save(image)
            atomic_json(image.parent / "general_images_info.json", [
                {"url": f"https://example.test/{vendor['stt']}", "file_name": image.name}
            ])
            atomic_json(out_dir / "vendor_info.json", {
                "stt": vendor["stt"], "target_url": vendor["url"], "total_general_images": 1
            })
            flag["current_menu_done"] = True
            flag["current_general_done"] = True
            durable.batch.save_flag(flag_file, flag)
            return (True, 0, 1, False, None, None, 0, 0)

        for w in manifest["workers"]:
            w_dir = worker_dir(self.root, w["id"])
            cfg = json.loads((w_dir / "config.json").read_text(encoding="utf-8"))
            logger = durable.batch.CrawlLogger(cfg["log_file"], overwrite=False)
            ledger = durable.Ledger(w_dir / "state.json", cfg, w["count"], [], logger)
            args = SimpleNamespace(profile_dir=w["profile"], from_index=1, through=w["count"],
                                   single_pass=False, resume_after_review=False)
            with (patch.object(durable, "AsyncWebCrawler", fake_service),
                  patch.object(durable, "create_image_http_client", fake_service),
                  patch.object(durable.batch, "_process_vendor_with_retry", mock_process)):
                self.assertEqual(asyncio.run(durable.run(ledger, cfg, logger, args)), 0)

        self.assertFalse((self.root / "merged" / "100 - Quán 100").exists())
        self.assertTrue((self.root / "merged" / "101 - Quán 101").is_dir())
        self.assertTrue((self.root / "merged" / "121.1 - Nhà hàng B").is_dir())
        status = progress(self.root, manifest)
        self.assertEqual(status["totals"]["done"], 8)
        self.assertEqual(status["totals"]["empty"], 1)
        self.assertEqual(status["totals"]["finished"], 9)

        merge_output(self.root, manifest)
        self.assertEqual(manifest["status"], "complete")
        self.assertEqual(manifest["merge"]["status"], "verified")
        self.assertEqual(manifest["merge"]["folders"], 8)

        # If --from-index lands directly on invalid record 102, skip 102 and start at 121.1
        root_skip = Path(self.enterContext(TemporaryDirectory()))
        (root_skip / "profiles" / "chrome_profile_worker_01").mkdir(parents=True)
        (root_skip / "profiles" / "chrome_profile_worker_01" / ".activated").touch()
        err2 = io.StringIO()
        with contextlib.redirect_stderr(err2):
            m2 = prepare(root_skip, SimpleNamespace(
                config=self.config, input=self.source, workers=1, limit=3, from_index=102, profiles_dir=None
            ))
        self.assertIn("[SKIP_INVALID] Bản ghi #102", err2.getvalue())
        self.assertEqual(m2["total"], 2)
        w2_first = json.loads((root_skip / m2["workers"][0]["assignments"]).read_text(encoding="utf-8"))
        self.assertEqual([a["vendor"]["stt"] for a in w2_first], ["121.1", "104"])

        # Duplicate STT in same batch must raise ValueError instead of overwriting folders
        dup_src = self.root / "dup_stt.json"
        dup_src.write_text(json.dumps([
            {"stt": "121", "title": "Nhà hàng A", "url": "https://maps.google.com/?cid=1"},
            {"stt": "121", "title": "Nhà hàng A", "url": "https://maps.google.com/?cid=2"},
        ], ensure_ascii=False), encoding="utf-8")
        root_dup = Path(self.enterContext(TemporaryDirectory()))
        with self.assertRaisesRegex(ValueError, "STT trùng"):
            prepare(root_dup, SimpleNamespace(
                config=self.config, input=dup_src, workers=1, limit=None, from_index=1, profiles_dir=None
            ))
