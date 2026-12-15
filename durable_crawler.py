"""Resume interrupted vendor runs and persist cooldowns on the Cloud workspace."""

import argparse
import asyncio
from contextlib import AsyncExitStack
from hashlib import file_digest
import json
import os
from pathlib import Path
import random
import shutil
import signal
import socket
import subprocess
import sys
import time

from crawl4ai import AsyncWebCrawler

import json_crawler as batch
from crawl_images import (
    _indexed_image_exists, _normalize_image_format, _normalize_resolution_param,
    _read_output_json, _write_output_json, create_browser_config, create_image_http_client, recover_image_index,
)
from crawler_retry import CrawlFailure, RetryPolicy, VendorAttempt, is_verification_challenge, record_vendor_failure
from multi_worker_control import TrafficPaused, atomic_json, current_traffic, exclusive_lock, is_transient_io, read_json, sync_directory


OUTAGE_DELAYS = (300, 900, 1800, 3600)
RESTART_DELAY = 60
MAX_VENDOR_TRIES = 4
GALLERY_UNAVAILABLE_MAX_TRIES = 3
LATE_RETRY_START = 3
RETRY_QUEUE_DELAY = 25
LATE_RETRY_DELAY = 30


def read_rows(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def work_identity(config, target):
    with open(config["input_json"], "rb") as handle:
        digest = file_digest(handle, "sha256").hexdigest()
    settings = {key: config[key] for key in (
        "enable_menu", "enable_general", "max_general_images", "menu_resolution",
        "general_resolution", "image_format", "compress_images", "menu_jpeg_quality",
        "general_jpeg_quality", "skip_empty_vendor",
    )}
    identity = {
        "input_sha256": digest, "target": target,
        "output": os.path.abspath(config["output_dir"]),
        "checkpoint": os.path.abspath(config["flag_file"]), "settings": settings,
    }
    if "vendor_output_names" in config:
        identity["vendor_output_names"] = config["vendor_output_names"]
    return identity


def remove_empty_vendor_output(root, directory, vendor):
    """Remove a vendor directory that contains only crawler metadata."""
    directory = Path(directory)
    root = Path(root)
    if directory.parent != root or directory.is_symlink() or not directory.is_dir():
        return False

    for child in directory.iterdir():
        if child.is_symlink():
            return False
        if child.name == "vendor_info.json" and child.is_file():
            summary = json.loads(child.read_text(encoding="utf-8"))
            if not isinstance(summary, dict) or (
                str(summary.get("stt")) != str(vendor["stt"]) or summary.get("target_url") != vendor["url"]
            ):
                return False
        elif child.name in ("general", "menu") and child.is_dir():
            if any(
                entry.name != f"{child.name}_images_info.json" or entry.is_symlink() or not entry.is_file()
                for entry in child.iterdir()
            ):
                return False
        else:
            return False

    shutil.rmtree(directory)
    return True


class Ledger:
    def __init__(self, path, config, target, history, logger):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.flags = self.path.with_suffix(".flags")
        self.main_flag = config["flag_file"]
        self.config = config
        identity = work_identity(config, target)
        if self.path.exists():
            self.data = read_json(self.path)
            if self.data["identity"] != identity:
                raise ValueError("Danh sách vendor hoặc cấu hình ảnh khác với phiên đã lưu.")
            if not self.flags.is_dir():
                raise ValueError("Thiếu thư mục cờ riêng của phiên đã lưu.")
            legacy = batch.load_flag(self.main_flag)["current_index"]
            if min(legacy, target + 1) > self.frontier():
                raise ValueError("Checkpoint chính đã tiến xa hơn trạng thái này. Đối chiếu trước khi chạy lại.")
            return
        if self.flags.exists() and any(self.flags.iterdir()):
            raise ValueError("Thiếu trạng thái phiên trong khi vẫn có các cờ riêng.")

        source, _ = batch.load_and_validate_vendors(config["input_json"], logger)
        if len(source) < target:
            raise ValueError(f"Chỉ có {len(source)} vendor hợp lệ, cần {target}.")
        original = batch.load_flag(self.main_flag)
        frontier = original["current_index"]
        imported = {}
        for path in history:
            for item in read_rows(path):
                index = item.get("index")
                if item.get("event") != "finished" or not isinstance(index, int) or not 1 <= index <= target:
                    continue
                if index >= frontier or str(item["stt"]) != str(source[index - 1]["stt"]):
                    raise ValueError(f"Lịch sử không khớp checkpoint hoặc STT tại vị trí {index}.")
                imported[index] = item
        if any(index not in imported for index in range(1, min(frontier, target + 1))):
            raise ValueError("Thiếu kết quả xác thực cho một số vendor trước checkpoint. Bổ sung --history để tránh cào lại.")

        self.flags.mkdir(exist_ok=True)
        rows = []
        for index, vendor in enumerate(source[:target], 1):
            item = imported.get(index)
            status, reason, tries = "pending", None, 0
            if item:
                status = "empty" if item.get("empty") else "done" if item.get("success") else "retry"
                reason = item.get("error")
                tries = item.get("retry_count", 0) + 1
            rows.append({
                "index": index, "vendor": vendor, "status": status, "reason": reason,
                "attempts": 0, "tries": tries, "rounds": 0, "eligible_at": 0.0,
            })
        self.data = {"identity": identity, "rows": rows, "blocked_until": 0.0,
                     "outage_level": 0, "probe_index": None, "review": None, "since_batch_pause": 0}
        if frontier <= target and (original["current_menu_done"] or original["current_general_done"]):
            if str(original["current_stt"]) != str(source[frontier - 1]["stt"]):
                raise ValueError("STT của checkpoint hiện tại khác danh sách đầu vào.")
            batch.save_flag(str(self.flag_path(rows[frontier - 1])), original)
        self.save()

    def save(self):
        atomic_json(self.path, self.data, separators=(",", ":"))

    def flag_path(self, row):
        return self.flags / f"vendor-{row['index']}.json"

    def flag_for(self, row):
        flag = batch.load_flag(str(self.flag_path(row)))
        flag.update(current_index=row["index"], current_stt=row["vendor"]["stt"])
        return flag

    def frontier(self):
        return next((row["index"] for row in self.data["rows"] if row["status"] == "pending"), len(self.data["rows"]) + 1)

    def update_main_flag(self):
        row = next((row for row in self.data["rows"] if row["status"] == "pending"), None)
        flag = self.flag_for(row) if row else {
            "current_index": len(self.data["rows"]) + 1, "current_stt": None,
            "current_menu_done": False, "current_general_done": False,
        }
        previous = batch.load_flag(self.main_flag)
        if previous["current_index"] <= flag["current_index"] and previous != flag:
            batch.save_flag(self.main_flag, flag)

    def choose(self, start, stop, single_pass):
        probe = self.data["probe_index"]
        eligible = []
        for row in self.data["rows"][start - 1:stop]:
            if row["status"] not in ("pending", "retry"):
                continue
            if single_pass and row["status"] == "retry" and not row["attempts"]:
                continue
            if probe and row["index"] != probe:
                continue
            eligible.append(row)
        now = time.time()
        return min(eligible, key=lambda row: (
            max(0, row["eligible_at"] - now) if row["status"] == "retry" else 0,
            not row["attempts"], row["status"] == "retry", max(0, row["eligible_at"] - now), row["index"],
        ), default=None)

    def started(self, row):
        row["attempts"] += 1
        row["tries"] += 1
        self.save()

    def batch_pause(self, now):
        limit = self.config["batch_pause_every"]
        if limit <= 0:
            return
        self.data["since_batch_pause"] = self.data.get("since_batch_pause", 0) + 1
        if self.data["since_batch_pause"] >= limit:
            delay = max(0, self.config["batch_pause_sec"]) + random.uniform(
                0, max(0, self.config["batch_pause_jitter_sec"])
            )
            self.data["blocked_until"] = max(self.data["blocked_until"], now + delay)
            self.data["since_batch_pause"] = 0

    def success(self, row, empty):
        row.update(status="empty" if empty else "done", eligible_at=0.0, reason=None, attempts=0, last_status=None)
        # Only a successful probe ends a recorded gateway outage.
        if self.data["probe_index"] == row["index"]:
            self.data.update(outage_level=0, probe_index=None, blocked_until=0.0)
        self.batch_pause(time.time())
        self.save()

    def vendor_output(self, row):
        root = Path(self.config["output_dir"])
        names = self.config.get("vendor_output_names")
        if names is not None:
            name = names[row["index"] - 1]
            output = root / name
            if not name or Path(name).name != name or name in (".", ".."):
                raise ValueError(f"Thư mục đã phân công không hợp lệ: {name}")
            for path in (root, output, output / "menu", output / "general"):
                if path.is_symlink() or (path.exists() and not path.is_dir()):
                    raise ValueError(f"Thư mục ảnh không hợp lệ: {path}")
                if not path.is_dir():
                    path.mkdir(exist_ok=True)
                    # Persist the path before the image writer can commit any files under it.
                    sync_directory(path.parent)
                if path == root:
                    continue
                for item in path.iterdir():
                    if item.is_symlink():
                        raise ValueError(f"Đường dẫn ảnh là liên kết: {item}")
                    if item.is_file() and item.match(".crawl-ai-*.tmp"):
                        item.unlink()
            return output
        if self.config.get("isolated_vendor_output"):
            root /= str(row["index"])
        return Path(batch.resolve_vendor_dir(str(root), row["vendor"]))

    def finish_at_retry_limit(self, row, logger):
        vendor = row["vendor"]
        output = self.vendor_output(row)
        if self.config.get("isolated_vendor_output") and output.is_dir():
            indexed_counts = {}
            for group in ("menu", "general"):
                directory = output / group
                index = str(directory / f"{group}_images_info.json")
                entries = recover_image_index(index, _read_output_json(index, []))
                indexed_counts[group] = sum(_indexed_image_exists(entry, str(directory)) for entry in entries)
            if any(indexed_counts.values()):
                path = str(output / "vendor_info.json")
                config = self.config
                image_format = _normalize_image_format(config["image_format"])
                menu = _normalize_resolution_param(config["menu_resolution"])
                general = _normalize_resolution_param(config["general_resolution"])
                summary = {"vendor_name": vendor["title"], "target_url": vendor["url"],
                           "image_format": image_format,
                           "resolution": f"menu={menu}, general={general} ({image_format.upper()}, Full uncropped)",
                           **{key: vendor[key] for key in ("stt", "phone", "address", "cuisineType") if vendor.get(key)}}
                summary.update(_read_output_json(path, {}))
                summary.update({f"total_{group}_images": count for group, count in indexed_counts.items()})
                _write_output_json(path, summary)
        has_image = any(
            _indexed_image_exists({"file_name": path.name}, str(path.parent))
            for group in ("menu", "general")
            for path in (output / group).rglob("*")
            if path.is_file() and path.suffix.lower() not in (".json", ".tmp")
        )
        row.update(
            status="done" if has_image else "empty",
            retry_limit_reached=True,
            reason=row.get("reason") or "Đã đạt giới hạn lượt thử của vendor.",
            attempts=0,
            eligible_at=0.0,
        )
        if self.data["probe_index"] == row["index"]:
            # Release this vendor without shortening the persisted gateway cooldown.
            self.data["probe_index"] = None
        self.save()
        if not has_image:
            try:
                if remove_empty_vendor_output(output.parent, output, vendor):
                    logger.log(f"[DURABLE] Đã xóa thư mục 0 ảnh của vendor {vendor['stt']}.")
            except (OSError, ValueError) as exc:
                logger.log(f"[DURABLE] Chưa xóa được thư mục 0 ảnh của vendor {vendor['stt']}: {exc}.")
        result = "giữ ảnh đã lưu" if has_image else "0 ảnh"
        logger.log(f"[DURABLE] Vendor {vendor['stt']} đã xử lý ({result}) sau {row['tries']} lượt thử.")

    def failed(self, row, failure, policy, exhausted):
        now = time.time()
        upstream = failure.status in (429, 503)
        queue_delay = LATE_RETRY_DELAY if row["tries"] + 1 >= LATE_RETRY_START else RETRY_QUEUE_DELAY
        server_deadline = now + max(0.0, failure.retry_after - time.monotonic())
        if failure.retry_after:
            self.data["blocked_until"] = max(self.data["blocked_until"], server_deadline)
        row["reason"] = failure.reason
        row["last_status"] = failure.status
        if failure.stop_batch:
            row.update(status="manual", attempts=0)
            self.data["review"] = row["index"]
        elif not failure.retryable:
            row.update(status="manual", attempts=0)
            if self.data["probe_index"] == row["index"]:
                self.data["probe_index"] = None
        elif not exhausted:
            wait = policy.delay_for(
                row["attempts"] - 1, failure.retry_after, rate_limited=failure.status == 429,
            )
            if row["status"] == "retry":
                wait = max(wait, queue_delay)
            row["eligible_at"] = max(server_deadline, now + wait)
        else:
            row["rounds"] += 1
            wait = queue_delay
            if upstream:
                level = self.data["outage_level"]
                wait = max(wait, OUTAGE_DELAYS[min(level, len(OUTAGE_DELAYS) - 1)] + random.uniform(0, policy.jitter))
            row.update(status="retry", attempts=0, eligible_at=max(server_deadline, now + wait))
            if upstream:
                self.data.update(outage_level=level + 1, probe_index=row["index"],
                                 blocked_until=max(self.data["blocked_until"], row["eligible_at"]))
            elif self.data["probe_index"] == row["index"]:
                self.data["probe_index"] = None
        if exhausted or not failure.retryable:
            self.batch_pause(now)
        self.save()

    def summary(self):
        return {status: sum(row["status"] == status for row in self.data["rows"])
                for status in ("done", "empty", "pending", "retry", "manual")}


async def run(ledger, config, logger, args):
    traffic = current_traffic.get()
    if traffic:
        # Old multi-worker runs classified these storage failures as permanent vendor errors.
        interrupted = [row for row in ledger.data["rows"] if row["status"] == "manual" and
                       (row.get("reason") or "").startswith(("[Errno 5]", "Không ghi được ảnh hoặc JSON: [Errno 5]"))]
        for row in interrupted:
            row.update(status="retry", attempts=0, eligible_at=0.0)
        if interrupted:
            ledger.save()
    pending_review = None
    if traffic and traffic.review_path.is_file():
        if not args.resume_after_review:
            return 2
        pending_review = json.loads(traffic.review_path.read_bytes())
    if args.resume_after_review and (pending_review or ledger.data["review"]):
        vendor = (pending_review or {}).get("vendor") or {}
        index = ledger.data["review"] or vendor.get("index")
        if index:
            row = ledger.data["rows"][index - 1]
            if row["status"] not in ("done", "empty"):
                reason = (pending_review or {}).get("reason") or row.get("reason") or ""
                if is_verification_challenge(reason) and (ledger.data["review"] or row["attempts"]):
                    # The blocked request consumed a try. Restore it once, including for
                    # checkpoints written before this fix, so resume can retry the vendor.
                    row["tries"] = max(0, row["tries"] - 1)
                row.update(status="retry", attempts=0, eligible_at=0.0)
        if pending_review:
            ledger.data["blocked_until"] = max(ledger.data["blocked_until"], pending_review.get("until", 0.0))
        ledger.data["review"] = None
        ledger.save()
        if pending_review:
            traffic.review_path.unlink()
            sync_directory(traffic.review_path.parent)
    if not ledger.data["review"]:
        for row in ledger.data["rows"][args.from_index - 1:args.through]:
            if row["status"] in ("pending", "retry") and row["tries"] >= MAX_VENDOR_TRIES:
                ledger.finish_at_retry_limit(row, logger)
    ledger.update_main_flag()
    policy = RetryPolicy.from_config(config)
    image_delay = max(config.get("durable_min_delay_between_images_sec", 1.0), config["delay_between_images_sec"])
    single_attempt = {**config, "max_retries": 0, "download_concurrency": 1,
                      "delay_between_images_sec": image_delay}
    logger.log(f"[DURABLE] Tải tuần tự, nghỉ {image_delay:g}s sau mỗi ảnh.")
    logger.log(
        f"[DURABLE] Giới hạn {MAX_VENDOR_TRIES} lượt/quán ({GALLERY_UNAVAILABLE_MAX_TRIES} lượt nếu chưa mở được thư viện). "
        f"Chạy bù lỗi thường chờ {RETRY_QUEUE_DELAY}s (lượt 1–{LATE_RETRY_START - 1}), "
        f"{LATE_RETRY_DELAY}s (lượt {LATE_RETRY_START}–{MAX_VENDOR_TRIES}); 429/503 tối thiểu {OUTAGE_DELAYS[0] // 60} phút."
    )
    browser = create_browser_config(profile_dir=args.profile_dir, headless=True, verbose=False)
    with socket.socket() as probe:
        port = getattr(args, "cdp_port", 0)
        if port:
            probe.settimeout(0.25)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise OSError(f"Cổng CDP {port} vẫn đang có tiến trình lắng nghe.")
            browser.debugging_port = port
        else:
            probe.bind(("127.0.0.1", 0))
            browser.debugging_port = probe.getsockname()[1]
    browser.host = "127.0.0.1"
    stack = AsyncExitStack()
    crawler = None
    current = None
    attempt = VendorAttempt()
    last_logged_attempt = None
    loop = asyncio.get_running_loop()
    main_task = asyncio.current_task(loop)
    old_sigbreak = None
    sigbreak_count = 0
    if os.name == "nt" and hasattr(signal, "SIGBREAK") and main_task is not None:
        def _on_sigbreak(signum, frame):
            nonlocal sigbreak_count
            sigbreak_count += 1
            if sigbreak_count == 1 and not main_task.done():
                loop.call_soon_threadsafe(main_task.cancel)
                return
            raise KeyboardInterrupt()

        try:
            old_sigbreak = signal.signal(signal.SIGBREAK, _on_sigbreak)
        except ValueError:
            old_sigbreak = None
    async with create_image_http_client(1) as client:
        try:
            while not ledger.data["review"]:
                row = ledger.choose(args.from_index, args.through, args.single_pass)
                if row is None:
                    break
                idle = max(row["eligible_at"], ledger.data["blocked_until"]) - time.time()
                if idle > 0:
                    if traffic:
                        traffic.vendor = {"index": row["index"], "stt": row["vendor"]["stt"]}
                        traffic.activity("waiting")
                    if idle >= 30 and crawler is not None:
                        await batch._close_crawler_safely(stack, args.profile_dir, logger)
                        crawler = None
                    logger.log(f"[DURABLE] Chờ {idle:.1f}s trước vendor {row['vendor']['stt']}.")
                    if args.single_pass and idle >= OUTAGE_DELAYS[0] - 1:
                        break
                    await asyncio.sleep(idle)
                    continue
                if current is not row:
                    current, attempt = row, VendorAttempt()
                flag = ledger.flag_for(row)
                vendor = row["vendor"]
                vendor_dir = str(ledger.vendor_output(row))
                complete = all(not config[f"enable_{group}"] or flag[f"current_{group}_done"]
                               for group in ("menu", "general"))
                if complete:
                    ledger.success(row, empty=not os.path.isfile(os.path.join(vendor_dir, "vendor_info.json")))
                    ledger.update_main_flag()
                    continue
                if row["attempts"] > policy.max_retries:
                    # A process stopped during the last permitted attempt.
                    failure = CrawlFailure(
                        "Gián đoạn trong lượt thử cuối", "interrupted", retryable=True,
                        status=row.get("last_status"),
                    )
                    ledger.failed(row, failure, policy, exhausted=True)
                    ledger.update_main_flag()
                    continue
                if crawler is None:
                    crawler = await stack.enter_async_context(AsyncWebCrawler(config=browser))
                if traffic:
                    traffic.vendor = {"index": row["index"], "stt": vendor["stt"]}
                    try:
                        if attempt.payload is None:
                            traffic.reserve_maps()
                        elif traffic.wait_seconds():
                            raise TrafficPaused
                    except TrafficPaused:
                        traffic.activity("waiting")
                        await traffic.wait()
                        continue
                previous = row["attempts"], row["tries"]
                try:
                    if traffic:
                        traffic.activity("active")
                    ledger.started(row)
                    attempt_key = (row["index"], row["attempts"], row["tries"])
                    if last_logged_attempt != attempt_key:
                        logger.log(f"[DURABLE] Vendor {vendor['stt']} {row['index']}/{args.through}, lượt {row['attempts']}.")
                        last_logged_attempt = attempt_key
                    ok, menu, general, empty, error, _, _, _ = await batch._process_vendor_with_retry(
                        crawler, client, vendor, flag, str(ledger.flag_path(row)), f"[{row['index']}/{args.through}]",
                        vendor_dir, single_attempt, logger, attempt_state=attempt,
                    )
                except TrafficPaused:
                    row["attempts"], row["tries"] = previous
                    ledger.save()
                    traffic.release_maps()
                    traffic.activity("waiting")
                    await traffic.wait()
                    continue
                except OSError as exc:
                    if traffic and is_transient_io(exc):
                        row["attempts"], row["tries"] = previous
                        ledger.save()
                    raise
                finally:
                    if traffic:
                        traffic.release_maps()
                        try:
                            traffic.activity("idle")
                        except OSError:
                            pass
                if ok:
                    if empty:
                        try:
                            out_path = Path(vendor_dir)
                            if remove_empty_vendor_output(out_path.parent, out_path, vendor):
                                sync_directory(out_path.parent)
                        except (OSError, ValueError) as exc:
                            logger.log(f"[DURABLE] Chưa xóa được thư mục 0 ảnh của vendor {vendor['stt']}: {exc}.")
                    ledger.success(row, empty)
                    ledger.update_main_flag()
                    logger.log(f"[DURABLE] Vendor {vendor['stt']} hoàn tất (Menu +{menu}, General +{general}, 0 ảnh={empty}).")
                    delay = config["empty_vendor_delay_sec"] if empty else (
                        config["delay_between_vendors_sec"] + random.uniform(0, config["delay_jitter_sec"])
                    )
                    await asyncio.sleep(max(0, delay))
                else:
                    failure = attempt.failure or CrawlFailure(error or "Không có kết quả", "scrape_error")
                    max_tries = GALLERY_UNAVAILABLE_MAX_TRIES if failure.error_type == "incomplete_page" else MAX_VENDOR_TRIES
                    capped = row["tries"] >= max_tries
                    exhausted = row["attempts"] > policy.max_retries or capped
                    ledger.failed(row, failure, policy, exhausted)
                    if traffic and failure.uses_shared_http_cooldown:
                        traffic.extend(ledger.data["blocked_until"], failure.reason)
                    if exhausted or not failure.retryable or failure.stop_batch:
                        record_vendor_failure(logger.log_file, vendor, failure.reason, min(row["tries"] - 1, policy.max_retries))
                    if capped and failure.retryable and not failure.stop_batch:
                        ledger.finish_at_retry_limit(row, logger)
                    if exhausted:
                        current = None
                    closed_browser = traffic and failure.error_type == "network" and any(
                        marker in failure.reason.lower() for marker in ("browser has been closed", "cdp endpoint")
                    )
                    if (failure.error_type in ("browser_hang", "timeout") or closed_browser) and attempt.payload is None:
                        await batch._close_crawler_safely(stack, args.profile_dir, logger)
                        crawler = None
                    if failure.stop_batch:
                        logger.log(f"[DURABLE] Vendor {vendor['stt']} cần xác minh: {failure.reason}.")
                ledger.update_main_flag()
        except asyncio.CancelledError:
            try:
                logger.log("[DURABLE] Đã nhận yêu cầu dừng. Tiến độ nằm trong trạng thái phiên.")
            except OSError:
                pass
            return 130
        finally:
            if old_sigbreak is not None and hasattr(signal, "SIGBREAK"):
                try:
                    signal.signal(signal.SIGBREAK, old_sigbreak)
                except ValueError:
                    pass
            await batch._close_crawler_safely(stack, args.profile_dir, logger)
    logger.log(f"[DURABLE] {json.dumps(ledger.summary(), ensure_ascii=False)}")
    if ledger.data["blocked_until"] > time.time():
        logger.log(f"[DURABLE] Mốc gửi request kế tiếp đã lưu: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(ledger.data['blocked_until']))}.")
    return 2 if ledger.data["review"] else 0


def supervise():
    command = [sys.executable, "-u", __file__, *(arg for arg in sys.argv[1:] if arg != "--supervise")]
    child = None
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True
        if child is not None and child.poll() is None:
            if os.name == "nt":
                child.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                child.send_signal(signal.SIGINT)

    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, stop)
    popen_kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    while not stopping:
        child = subprocess.Popen(command, **popen_kwargs)
        code = child.wait()
        if stopping or code not in (75, -9, -11):
            return 130 if stopping else code
        print(f"[SUPERVISOR] Tiến trình thoát mã {code}. Thử mở lại sau {RESTART_DELAY}s.", flush=True)
        deadline = time.monotonic() + RESTART_DELAY
        while not stopping and time.monotonic() < deadline:
            time.sleep(min(1.0, max(0, deadline - time.monotonic())))
    return 130


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=batch.DEFAULT_CONFIG_PATH)
    parser.add_argument("--state", default="data/progress/durable_state.json")
    parser.add_argument("--lock-file", default="data/progress/durable.lock")
    parser.add_argument("--profile-dir", default=batch.PROFILE_DIR)
    parser.add_argument("--target", type=int, default=1000)
    parser.add_argument("--from-index", type=int, default=1)
    parser.add_argument("--through", type=int, required=True)
    parser.add_argument("--history", action="append", default=[])
    parser.add_argument("--single-pass", action="store_true")
    parser.add_argument("--resume-after-review", action="store_true")
    parser.add_argument("--supervise", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.from_index <= args.through <= args.target:
        parser.error("Cần có 1 <= --from-index <= --through <= --target.")
    if args.resume_after_review and (args.supervise or args.single_pass):
        parser.error("--resume-after-review cần một lần khởi động trực tiếp, sau khi người dùng xác minh.")
    if args.supervise:
        return supervise()
    if not os.path.isfile(os.path.join(args.profile_dir, ".activated")):
        parser.error("Profile Chrome chưa kích hoạt.")
    config = batch.load_config(args.config)
    if not config["resume"] or config["test_mode"] or not (config["enable_menu"] or config["enable_general"]):
        parser.error("Cấu hình cần bật resume, tắt test_mode và bật ít nhất một nhóm ảnh.")
    lock_path = Path(args.lock_file)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive_lock(lock_path, blocking=False):
            logger = batch.CrawlLogger(config["log_file"], overwrite=False)
            try:
                ledger = Ledger(args.state, config, args.target, args.history, logger)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                parser.error(str(exc))
            try:
                return asyncio.run(run(ledger, config, logger, args))
            except KeyboardInterrupt:
                return 130
            except Exception as exc:
                logger.log(f"[DURABLE] Tiến trình dừng do lỗi: {exc}.")
                return 75
    except BlockingIOError:
        parser.error("Đang có một tiến trình crawler giữ khóa.")


if __name__ == "__main__":
    raise SystemExit(main())
