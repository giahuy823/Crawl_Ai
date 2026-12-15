import argparse
import asyncio
import base64
from contextlib import AsyncExitStack
from datetime import datetime
import json
import os
from pathlib import Path
import random
import subprocess
import time
from typing import Awaitable, Callable
import httpx
from crawl4ai import AsyncWebCrawler

from crawl_images import (
    FLAG_FILE,
    PROFILE_DIR,
    crawl_single_vendor,
    create_browser_config,
    create_image_http_client,
    sanitize_vendor_name,
)
from crawler_http_diagnostics import HttpDiagnostics
from multi_worker_control import TrafficPaused, atomic_json, current_traffic, is_transient_io, read_json
from crawler_retry import (
    MAX_RETRIES, RETRY_DELAY, RETRY_JITTER, CrawlFailure, RetryPolicy, VendorAttempt,
    connection_failure, record_vendor_failure,
)

DEFAULT_CONFIG_PATH = "config/crawler_config.json"

DEFAULT_CONFIG = {
    "input_json": "data/input/vendors.json",
    "output_dir": "output",
    "flag_file": "data/progress/crawler_flag.json",
    "log_file": "data/logs/crawler.log",
    "max_vendors_per_run": 0,
    "test_mode": False,
    "test_mode_limit": 1,
    "delay_between_vendors_sec": 3.5,
    "delay_jitter_sec": 1.5,
    "empty_vendor_delay_sec": 2.0,
    "batch_pause_every": 100,
    "batch_pause_sec": 120.0,
    "batch_pause_jitter_sec": 0.0,
    "delay_between_images_sec": 0.15,
    "download_concurrency": 3,
    "menu_resolution": "s2048",
    "general_resolution": "s1600",
    "image_format": "webp",
    "compress_images": True,
    "menu_jpeg_quality": 85,
    "general_jpeg_quality": 82,
    "max_retries": MAX_RETRIES,
    "backoff_base_sec": RETRY_DELAY,
    "retry_jitter_sec": RETRY_JITTER,
    "page_timeout_ms": 60000,
    "download_timeout_sec": 25.0,
    "enable_menu": True,
    "enable_general": True,
    "max_general_images": 25,
    "skip_empty_vendor": True,
    "popup_log": False,
    "resume": True,
    "consecutive_failure_limit": 5,
    "consecutive_failure_cooldown_sec": 300,
}


class CrawlLogger:
    """Ghi log chi tiết ra file (crawler.log) và tóm tắt gọn ra console IDE."""

    def __init__(self, log_file: str, overwrite: bool = True):
        self.log_file = log_file
        log_dir = os.path.dirname(log_file)
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)
        if overwrite:
            with open(self.log_file, "w", encoding="utf-8"):
                pass

    def _write(self, text: str, to_console: bool = True, to_file: bool = True) -> None:
        if to_console:
            try:
                print(text, flush=True)
            except OSError:
                pass
        if to_file:
            try:
                with open(self.log_file, "a", encoding="utf-8") as f:
                    f.write(text + "\n")
            except OSError:
                pass

    def log(self, message: str, console: bool = True) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        self._write(f"[{now}] {message}", to_console=console, to_file=True)

    def console(self, message: str) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        self._write(f"[{now}] {message}", to_console=True, to_file=False)

    def raw(self, message: str, console: bool = True) -> None:
        self._write(message, to_console=console, to_file=True)


def _launch_log_popup(log_file: str) -> subprocess.Popen | None:
    """Mở cửa sổ PowerShell riêng trên Windows để hiển thị crawler.log theo thời gian thực."""
    if os.name != "nt":
        return None
    abs_log = os.path.abspath(log_file).replace("'", "''")
    ps_script = f"""
$title = 'Crawl_Ai - Live Log'
Get-Process powershell -ErrorAction SilentlyContinue | Where-Object {{ $_.MainWindowTitle -eq $title }} | Stop-Process -Force -ErrorAction SilentlyContinue
$Host.UI.RawUI.WindowTitle = $title
chcp 65001 | Out-Null
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try {{
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public class ConsoleHelper {{
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern IntPtr GetStdHandle(int nStdHandle);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool GetConsoleMode(IntPtr hConsoleHandle, out uint lpMode);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool SetConsoleMode(IntPtr hConsoleHandle, uint dwMode);
    public static void DisableQuickEdit() {{
        IntPtr h = GetStdHandle(-10);
        uint mode;
        if (GetConsoleMode(h, out mode)) {{
            mode &= ~0x0040u;
            mode |= 0x0080u;
            SetConsoleMode(h, mode);
        }}
    }}
}}
"@
    [ConsoleHelper]::DisableQuickEdit()
}} catch {{}}
Write-Host "=== CRAWLER LOG LIVE ({abs_log}) ===" -ForegroundColor Cyan
while (-not (Test-Path -LiteralPath '{abs_log}')) {{ Start-Sleep -Milliseconds 200 }}
Get-Content -LiteralPath '{abs_log}' -Wait -Encoding UTF8
"""
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    try:
        return subprocess.Popen(
            ["powershell.exe", "-NoExit", "-EncodedCommand", encoded],
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
    except Exception:
        return None


def _close_log_popup(popup_proc: subprocess.Popen | None) -> None:
    if popup_proc is None:
        return
    try:
        if popup_proc.poll() is None:
            popup_proc.terminate()
    except Exception:
        pass


def load_config(config_path: str) -> dict:
    config = dict(DEFAULT_CONFIG)
    if not os.path.exists(config_path):
        return config
    with open(config_path, "r", encoding="utf-8") as f:
        user_cfg = json.load(f)
    if not isinstance(user_cfg, dict):
        raise ValueError(f"File cấu hình không hợp lệ (cần JSON object): {config_path}")
    config.update(user_cfg)
    return config


def load_and_validate_vendors(json_path: str, logger: CrawlLogger) -> tuple[list[dict], int]:
    """Đọc JSON đầu vào, xác thực danh sách và bỏ qua bản ghi thiếu title hoặc url."""
    if not os.path.exists(json_path):
        raise FileNotFoundError(f"Không tìm thấy file JSON đầu vào: {json_path}")

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, list):
        raise ValueError(f"Dữ liệu JSON đầu vào phải là một danh sách (list): {json_path}")

    valid_vendors = []
    invalid_skipped = 0

    for idx, item in enumerate(data, 1):
        if not isinstance(item, dict):
            invalid_skipped += 1
            logger.log(f"[SKIP_INVALID] Bản ghi #{idx} không phải object JSON hợp lệ.")
            continue

        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()

        if not title or not url:
            invalid_skipped += 1
            logger.log(f"[SKIP_INVALID] Bản ghi #{idx} (stt={item.get('stt', '')}) thiếu 'title' hoặc 'url'.")
            continue

        if not url.lower().startswith(("http://", "https://")):
            invalid_skipped += 1
            logger.log(f"[SKIP_INVALID] Bản ghi #{idx} ({title}) có 'url' không hợp lệ.")
            continue

        valid_vendors.append({
            "stt": item.get("stt", idx),
            "title": title,
            "url": url,
            "phone": str(item.get("phone") or "").strip(),
            "address": str(item.get("address") or "").strip(),
            "cuisineType": str(item.get("cuisineType") or "").strip(),
        })

    return valid_vendors, invalid_skipped


def _default_flag_state() -> dict:
    return {
        "current_index": 1,
        "current_stt": None,
        "current_menu_done": False,
        "current_general_done": False,
    }


def load_flag(flag_file: str) -> dict:
    """Đọc file cờ checkpoint gọn nhẹ; nếu không tồn tại sẽ chạy lại từ đầu."""
    try:
        data = read_json(Path(flag_file))
    except FileNotFoundError:
        return _default_flag_state()
    try:
        index = int(data["current_index"])
        if index < 1:
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Vị trí checkpoint không hợp lệ") from exc
    return {
        "current_index": index,
        "current_stt": data.get("current_stt"),
        "current_menu_done": bool(data.get("current_menu_done", False)),
        "current_general_done": bool(data.get("current_general_done", False)),
    }


def save_flag(flag_file: str, flag_state: dict) -> None:
    """Lưu file cờ checkpoint gọn nhẹ theo Phương án 1."""
    flag_dir = os.path.dirname(flag_file)
    if flag_dir:
        os.makedirs(flag_dir, exist_ok=True)
    payload = {
        "current_index": max(1, int(flag_state.get("current_index", 1))),
        "current_stt": flag_state.get("current_stt"),
        "current_menu_done": bool(flag_state.get("current_menu_done", False)),
        "current_general_done": bool(flag_state.get("current_general_done", False)),
    }
    if current_traffic.get():
        atomic_json(flag_file, payload, indent=2)
        return
    tmp_path = flag_file + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, flag_file)


def save_retry_flag(flag_file: str, flag_state: dict) -> str:
    stem, extension = os.path.splitext(flag_file)
    extension = extension or ".json"
    retry_stem = f"{stem}-retry-from-{flag_state['current_index']}"
    retry_file = retry_stem + extension
    if os.path.exists(retry_file):
        retry_file = f"{retry_stem}-{time.time_ns()}{extension}"
    save_flag(retry_file, flag_state)
    return retry_file


def resolve_vendor_dir(output_dir: str, vendor: dict) -> str:
    """Giữ nguyên tên folder theo title gốc; chỉ thêm hậu tố stt nếu đụng vendor khác URL."""
    clean_title = sanitize_vendor_name(vendor["title"])
    candidate = os.path.join(output_dir, clean_title)
    info_path = os.path.join(candidate, "vendor_info.json")
    if os.path.exists(info_path):
        try:
            with open(info_path, "r", encoding="utf-8") as f:
                info = json.load(f)
            if info.get("target_url") and info.get("target_url") != vendor["url"]:
                return os.path.join(output_dir, f"{clean_title}_{vendor['stt']}")
        except Exception:
            pass
    return candidate


def _format_duration(seconds: float) -> str:
    total_sec = int(max(0, seconds))
    mins, secs = divmod(total_sec, 60)
    hours, mins = divmod(mins, 60)
    return f"{hours:02d}:{mins:02d}:{secs:02d}"


def _cleanup_hung_profile_chrome(profile_dir: str) -> int:
    """Chỉ dọn tiến trình Chrome gắn đúng profile_dir khi việc đóng bình thường bị treo."""
    target = os.path.normcase(os.path.abspath(profile_dir))
    killed = 0
    try:
        import psutil
        for proc in psutil.process_iter(["name", "cmdline"]):
            name = (proc.info.get("name") or "").lower()
            if "chrome" not in name:
                continue
            cmdline = " ".join(proc.info.get("cmdline") or [])
            if target in os.path.normcase(cmdline):
                try:
                    proc.kill()
                    killed += 1
                except Exception:
                    pass
    except Exception:
        pass
    return killed


async def _close_crawler_safely(batch_stack: AsyncExitStack, profile_dir: str, logger: CrawlLogger) -> None:
    try:
        await asyncio.wait_for(batch_stack.aclose(), timeout=15.0)
    except asyncio.TimeoutError:
        killed = await asyncio.to_thread(_cleanup_hung_profile_chrome, profile_dir)
        logger.log(f"[WARN] Đóng Chrome quá 15s (nghi treo CDP); đã dọn {killed} tiến trình Chrome của profile.")
    except Exception as e:
        logger.log(f"[WARN] Lỗi khi đóng Chrome: {e}")


async def _process_vendor_with_retry(
    crawler: AsyncWebCrawler | None,
    http_client: httpx.AsyncClient | None,
    vendor: dict,
    flag_state: dict,
    flag_file: str,
    prefix: str,
    vendor_dir: str,
    config: dict,
    logger: CrawlLogger,
    restart_browser_cb: Callable[[], Awaitable[AsyncWebCrawler]] | None = None,
    attempt_state: VendorAttempt | None = None,
) -> tuple[bool, int, int, bool, str | None, str | None, int, float]:
    """Share one bounded retry budget across navigation and image downloads."""
    policy = RetryPolicy.from_config(config)
    enable_menu = bool(config["enable_menu"])
    enable_general = bool(config["enable_general"])
    vendor_hard_timeout = max(
        120.0,
        (int(config["page_timeout_ms"]) / 1000.0) + float(config["download_timeout_sec"]) * 4 + 90.0,
    )
    active_crawler = crawler
    state = attempt_state if attempt_state is not None else VendorAttempt()
    menu_saved = general_saved = retries_used = 0
    label = f"{prefix} [Vendor {vendor['stt']}] {vendor['title']}"
    if not (enable_menu and not flag_state["current_menu_done"] or enable_general and not flag_state["current_general_done"]):
        return True, 0, 0, False, None, None, 0, 0.0

    for attempt_index in range(policy.max_retries + 1):
        cur_menu = enable_menu and not flag_state["current_menu_done"]
        cur_general = enable_general and not flag_state["current_general_done"]
        state.failure = None
        logger.log(f"{label} ATTEMPT {attempt_index + 1}/{policy.max_retries + 1}", console=False)
        try:
            res = await asyncio.wait_for(
                crawl_single_vendor(
                    target_url=vendor["url"],
                    vendor_name=vendor["title"],
                    save_dir=config["output_dir"],
                    vendor_dir_override=vendor_dir,
                    max_general_images=int(config["max_general_images"]),
                    enable_menu=cur_menu,
                    enable_general=cur_general,
                    menu_resolution=str(config.get("menu_resolution", "s2048")),
                    general_resolution=str(config.get("general_resolution", "s1600")),
                    image_format=str(config.get("image_format", "webp")),
                    compress_images=bool(config.get("compress_images", True)),
                    menu_jpeg_quality=int(config.get("menu_jpeg_quality", 85)),
                    general_jpeg_quality=int(config.get("general_jpeg_quality", 82)),
                    download_concurrency=int(config.get("download_concurrency", 3)),
                    skip_empty_vendor=bool(config.get("skip_empty_vendor", True)),
                    crawler=active_crawler,
                    http_client=http_client,
                    page_timeout_ms=int(config["page_timeout_ms"]),
                    download_timeout_sec=float(config["download_timeout_sec"]),
                    delay_between_images_sec=float(config["delay_between_images_sec"]),
                    vendor_metadata=vendor,
                    verbose=False,
                    attempt=state,
                    diagnostics=HttpDiagnostics.beside_log(logger.log_file, vendor["stt"], attempt_index + 1),
                ),
                timeout=vendor_hard_timeout,
            )
        except TrafficPaused:
            raise
        except TimeoutError:
            res = {}
            state.failure = CrawlFailure(
                f"Quá thời gian xử lý vendor ({vendor_hard_timeout:.0f}s)", "browser_hang", retryable=True
            )
        except Exception as exc:
            if current_traffic.get() and isinstance(exc, OSError) and is_transient_io(exc):
                raise
            res = {}
            state.failure = connection_failure(str(exc) or type(exc).__name__)

        menu_saved += res.get("menu_saved_this_run", 0)
        general_saved += res.get("general_saved_this_run", 0)
        if res.get("vendor_dir") or res.get("success"):
            if cur_menu and res.get("menu_errors") == 0:
                flag_state["current_menu_done"] = True
            if cur_general and res.get("general_errors") == 0:
                flag_state["current_general_done"] = True
            save_flag(flag_file, flag_state)
        if res.get("success"):
            logger.log(f"{label} Hoàn tất sau {retries_used} retry", console=False)
            return True, menu_saved, general_saved, bool(res.get("skipped_empty")), None, None, retries_used, 0.0

        failure = state.failure or CrawlFailure(
            res.get("error") or "Lỗi không xác định", res.get("error_type") or "scrape_error"
        )
        state.failure = failure
        reason = failure.reason
        if res.get("menu_errors") or res.get("general_errors"):
            reason += f" (ảnh lỗi/chưa tải: Menu={res.get('menu_errors', 0)}, General={res.get('general_errors', 0)})"
        logger.log(f"{label} ERROR: {reason}", console=False)
        if failure.stop_batch:
            return False, menu_saved, general_saved, False, reason, reason, retries_used, 0.0

        if not failure.retryable or attempt_index == policy.max_retries:
            if failure.retryable:
                logger.log(f"{label} Đã hết {policy.max_retries} lần retry", console=False)
            else:
                logger.log(f"{label} Lỗi cố định, dừng retry", console=False)
            cooldown = 0.0
            if failure.status == 429 or failure.retry_after > time.monotonic():
                delay = policy.delay_for(attempt_index, failure.retry_after, rate_limited=failure.status == 429)
                cooldown = time.monotonic() + delay
            return False, menu_saved, general_saved, False, reason, None, retries_used, cooldown

        wait_sec = policy.delay_for(attempt_index, failure.retry_after, rate_limited=failure.status == 429)
        logger.log(f"{label} Retry {attempt_index + 1}/{policy.max_retries} sau {wait_sec:.1f} giây")
        await asyncio.sleep(wait_sec)
        if failure.error_type in ("browser_hang", "timeout") and state.payload is None and restart_browser_cb is not None:
            try:
                active_crawler = await restart_browser_cb()
            except Exception as restart_err:
                logger.log(f"{label} WARN: Không thể mở lại Chrome ngay ({restart_err})", console=False)
        retries_used += 1


async def run_batch_crawler(config: dict, logger: CrawlLogger) -> int:
    if not os.path.exists(FLAG_FILE):
        logger.log("[CHƯA KÍCH HOẠT] Máy này chưa đăng nhập tài khoản Google.")
        logger.log("Vui lòng chạy 'python login_account.py' để kích hoạt session trước.")
        return 1

    input_json = config["input_json"]
    output_dir = config["output_dir"]
    flag_file = config.get("flag_file") or config.get("progress_file") or DEFAULT_CONFIG["flag_file"]
    enable_menu = bool(config["enable_menu"])
    enable_general = bool(config["enable_general"])
    resume = bool(config["resume"])
    consecutive_limit = max(1, int(config["consecutive_failure_limit"]))
    failure_cooldown = max(0.0, float(config.get(
        "consecutive_failure_cooldown_sec", DEFAULT_CONFIG["consecutive_failure_cooldown_sec"]
    )))

    if not enable_menu and not enable_general:
        logger.log("[CẤU HÌNH] Cả enable_menu và enable_general đều đang tắt. Không có tác vụ để chạy.")
        return 0

    try:
        vendors, invalid_skipped = load_and_validate_vendors(input_json, logger)
    except Exception as e:
        logger.log(f"[LỖI INPUT] {e}")
        return 1

    total_in_file = len(vendors) + invalid_skipped
    if config.get("test_mode"):
        limit = max(1, int(config.get("test_mode_limit", 1)))
        vendors = vendors[:limit]
        logger.log(f"[TEST MODE] Giới hạn chạy thử {len(vendors)} vendor đầu tiên.")
    elif int(config.get("max_vendors_per_run", 0)) > 0:
        limit = int(config["max_vendors_per_run"])
        vendors = vendors[:limit]
        logger.log(f"[LIMIT] Giới hạn tối đa {len(vendors)} vendor trong phiên này.")

    os.makedirs(output_dir, exist_ok=True)
    try:
        flag_state = load_flag(flag_file) if resume else _default_flag_state()
    except (OSError, ValueError) as exc:
        logger.log(f"[LỖI CHECKPOINT] {flag_file}: {exc}")
        return 1
    start_index = max(1, int(flag_state["current_index"]))

    start_time = time.monotonic()
    stats = {
        "total_input": total_in_file,
        "selected": len(vendors),
        "success": 0,
        "skipped_empty": 0,
        "failed": 0,
        "skipped_invalid": invalid_skipped,
        "skipped_resumed": 0,
        "total_menu_saved": 0,
        "total_general_saved": 0,
        "failed_vendors": [],
        "circuit_breaker_reason": None,
    }

    total_run = len(vendors)
    consecutive_failures = 0
    failure_streak_start = None
    browser_cfg = create_browser_config(profile_dir=PROFILE_DIR, headless=True, verbose=False)

    logger.log(
        f"BẮT ĐẦU PHIÊN CÀO: {total_run} vendor | Menu={enable_menu} | General={enable_general} | Resume={resume}"
    )

    if resume and start_index > 1:
        skipped_count = min(total_run, start_index - 1)
        stats["skipped_resumed"] = skipped_count
        if start_index <= total_run:
            logger.log(
                f"[RESUME] Bỏ qua {skipped_count} vendor đã chạy trước đó "
                f"(tiếp tục từ vị trí {start_index}/{total_run})."
            )
        else:
            logger.log(f"[RESUME] Tất cả {total_run} vendor đã được đánh dấu hoàn thành trong file cờ.")

    pending_indices = list(range(start_index, total_run + 1))
    batch_pause_every = max(0, int(config.get("batch_pause_every", 100)))
    batch_pause_sec = max(0.0, float(config.get("batch_pause_sec", 120.0)))
    batch_pause_jitter = max(0.0, float(config.get("batch_pause_jitter_sec", 0.0)))

    popup_proc = _launch_log_popup(logger.log_file) if (pending_indices and config.get("popup_log", False)) else None

    try:
        if pending_indices:
            chunk_size = batch_pause_every if batch_pause_every > 0 else len(pending_indices)
            pending_batches = [
                pending_indices[i:i + chunk_size]
                for i in range(0, len(pending_indices), chunk_size)
            ]
            processed_in_session = 0
            stopped_by_circuit_breaker = False
            reopening_after_cooldown = False

            async with create_image_http_client(config["download_concurrency"]) as http_client:
                for batch_idx, batch_indices in enumerate(pending_batches, 1):
                    batch_stack = AsyncExitStack()
                    active_crawler = None
                    try:
                        async def _restart_browser() -> AsyncWebCrawler:
                            nonlocal active_crawler
                            await _close_crawler_safely(batch_stack, PROFILE_DIR, logger)
                            await asyncio.sleep(2.0)
                            active_crawler = await batch_stack.enter_async_context(AsyncWebCrawler(config=browser_cfg))
                            return active_crawler

                        for batch_pos, idx in enumerate(batch_indices, 1):
                            if active_crawler is None:
                                active_crawler = await batch_stack.enter_async_context(AsyncWebCrawler(config=browser_cfg))
                                if reopening_after_cooldown:
                                    logger.log(f"[RECOVERY] Đã mở lại Chrome, tiếp tục từ vendor {idx}/{total_run}.")
                                    reopening_after_cooldown = False

                            vendor = vendors[idx - 1]
                            prefix = f"[{idx}/{total_run}]"
                            vendor_dir = resolve_vendor_dir(output_dir, vendor)

                            if idx != start_index or not resume:
                                flag_state = {
                                    "current_index": idx,
                                    "current_stt": vendor["stt"],
                                    "current_menu_done": False,
                                    "current_general_done": False,
                                }
                            else:
                                flag_state["current_index"] = idx
                                flag_state["current_stt"] = vendor["stt"]
                            save_flag(flag_file, flag_state)

                            logger.log(f"{prefix} START: {vendor['title']}", console=False)
                            logger.console(f"{prefix} Đang chạy: {vendor['title']}")

                            (
                                vendor_succeeded,
                                vendor_menu_saved,
                                vendor_general_saved,
                                vendor_skipped_empty,
                                last_error,
                                circuit_trip_reason,
                                retries_used,
                                next_request_after,
                            ) = await _process_vendor_with_retry(
                                crawler=active_crawler,
                                http_client=http_client,
                                vendor=vendor,
                                flag_state=flag_state,
                                flag_file=flag_file,
                                prefix=prefix,
                                vendor_dir=vendor_dir,
                                config=config,
                                logger=logger,
                                restart_browser_cb=_restart_browser,
                            )

                            stats["total_menu_saved"] += vendor_menu_saved
                            stats["total_general_saved"] += vendor_general_saved
                            processed_in_session += 1

                            if circuit_trip_reason:
                                record_vendor_failure(logger.log_file, vendor, circuit_trip_reason, retries_used)
                                stats["failed"] += 1
                                stats["failed_vendors"].append({
                                    "stt": vendor["stt"],
                                    "title": vendor["title"],
                                    "reason": circuit_trip_reason,
                                })
                                stats["circuit_breaker_reason"] = circuit_trip_reason
                                save_flag(flag_file, flag_state)
                                logger.log(
                                    f"[CIRCUIT BREAKER] Dừng khẩn cấp tại vị trí {idx} (stt={vendor['stt']}): "
                                    f"{circuit_trip_reason}. Kiểm tra Google/CAPTCHA trước khi chạy lại."
                                )
                                stopped_by_circuit_breaker = True
                                break

                            if vendor_skipped_empty:
                                stats["skipped_empty"] += 1
                                consecutive_failures = 0
                                logger.console(f"{prefix} BỎ QUA (0 ảnh): {vendor['title']}")
                            elif vendor_succeeded:
                                stats["success"] += 1
                                consecutive_failures = 0
                                logger.log(f"{prefix} SUCCESS", console=False)
                                logger.console(
                                    f"{prefix} THÀNH CÔNG (Menu: {vendor_menu_saved}, General: {vendor_general_saved}): "
                                    f"{vendor['title']}"
                                )
                            else:
                                failure_reason = last_error or "Lỗi không xác định"
                                record_vendor_failure(logger.log_file, vendor, failure_reason, retries_used)
                                stats["failed"] += 1
                                if consecutive_failures == 0:
                                    failure_streak_start = flag_state.copy()
                                consecutive_failures += 1
                                stats["failed_vendors"].append({
                                    "stt": vendor["stt"],
                                    "title": vendor["title"],
                                    "reason": failure_reason,
                                })
                                logger.log(
                                    f"{prefix} [Vendor {vendor['stt']}] FAILED: {vendor['title']} | "
                                    f"{failure_reason} | {retries_used} retry"
                                )
                                if consecutive_failures == consecutive_limit and failure_streak_start is not None:
                                    retry_file = save_retry_flag(flag_file, failure_streak_start)
                                    logger.log(f"[CHECKPOINT] Đã lưu cờ chạy bù từ đầu chuỗi lỗi tại {retry_file}.")

                            next_idx = idx + 1
                            flag_state = {
                                "current_index": next_idx,
                                "current_stt": vendors[next_idx - 1]["stt"] if next_idx <= total_run else None,
                                "current_menu_done": False,
                                "current_general_done": False,
                            }
                            save_flag(flag_file, flag_state)

                            is_last_in_run = next_idx > total_run
                            if not is_last_in_run and consecutive_failures >= consecutive_limit:
                                await _close_crawler_safely(batch_stack, PROFILE_DIR, logger)
                                active_crawler = None
                                pause_sec = max(failure_cooldown, next_request_after - time.monotonic())
                                if batch_pos == len(batch_indices):
                                    batch_pause = batch_pause_sec + random.uniform(0.0, batch_pause_jitter)
                                    pause_sec = max(pause_sec, batch_pause)
                                logger.log(
                                    f"[RECOVERY] {consecutive_failures} vendor liên tiếp thất bại. "
                                    f"Đã đóng Chrome, nghỉ {pause_sec:.1f}s rồi tiếp tục từ vị trí {next_idx}/{total_run}."
                                )
                                await asyncio.sleep(pause_sec)
                                consecutive_failures = 0
                                reopening_after_cooldown = True
                                continue

                            if not is_last_in_run and (remaining := next_request_after - time.monotonic()) > 0:
                                logger.log(f"{prefix} Chờ {remaining:.1f}s trước khi chuyển vendor để tôn trọng giới hạn tải.")
                                await asyncio.sleep(remaining)
                            if not is_last_in_run and (batch_pos < len(batch_indices) or batch_pause_sec <= 0):
                                if vendor_menu_saved == 0 and vendor_general_saved == 0:
                                    sleep_sec = max(0.0, float(config.get("empty_vendor_delay_sec", 2.0)))
                                else:
                                    base_delay = float(config["delay_between_vendors_sec"])
                                    jitter = random.uniform(0.0, max(0.0, float(config["delay_jitter_sec"])))
                                    sleep_sec = max(0.0, base_delay + jitter)
                                if sleep_sec > 0:
                                    await asyncio.sleep(sleep_sec)
                    finally:
                        await _close_crawler_safely(batch_stack, PROFILE_DIR, logger)

                    if stopped_by_circuit_breaker:
                        break

                    if batch_idx < len(pending_batches) and not reopening_after_cooldown:
                        pause_sec = max(0.0, batch_pause_sec + random.uniform(0.0, batch_pause_jitter))
                        if pause_sec > 0:
                            logger.log(
                                f"[COOLDOWN] Đã xử lý {processed_in_session} quán trong phiên. "
                                f"Đã đóng Chrome, nghỉ giải lao {pause_sec:.1f}s trước khi mở lại..."
                            )
                            await asyncio.sleep(pause_sec)

    except (KeyboardInterrupt, asyncio.CancelledError):
        save_flag(flag_file, flag_state)
        logger.log("[STOP] Đã nhận tín hiệu dừng từ người dùng. File cờ đã được lưu để chạy tiếp.")
        _close_log_popup(popup_proc)

    elapsed = time.monotonic() - start_time
    logger.raw("\n" + "=" * 65)
    logger.raw("THỐNG KÊ PHIÊN CHẠY JSON CRAWLER")
    logger.raw("=" * 65)
    logger.raw(f"  Tổng vendor trong JSON      : {stats['total_input']}")
    logger.raw(f"  Số vendor xử lý phiên này   : {stats['selected']}")
    logger.raw(f"  Thành công                  : {stats['success']}")
    logger.raw(f"  Bỏ qua (0 ảnh)              : {stats['skipped_empty']}")
    logger.raw(f"  Thất bại                    : {stats['failed']}")
    logger.raw(f"  Bỏ qua (lỗi dữ liệu JSON)   : {stats['skipped_invalid']}")
    logger.raw(f"  Bỏ qua (đã xong khi resume) : {stats['skipped_resumed']}")
    logger.raw(f"  Tổng ảnh Menu đã tải        : {stats['total_menu_saved']}")
    logger.raw(f"  Tổng ảnh General đã tải     : {stats['total_general_saved']}")
    logger.raw(f"  Thời gian chạy              : {_format_duration(elapsed)}")
    logger.raw(f"  File cờ (Resume)            : {os.path.abspath(flag_file)}")
    if stats["circuit_breaker_reason"]:
        logger.raw(f"  Circuit Breaker kích hoạt   : {stats['circuit_breaker_reason']}")
    if stats["failed_vendors"]:
        logger.raw("  Danh sách vendor lỗi:")
        for fv in stats["failed_vendors"]:
            logger.raw(f"    - [stt={fv['stt']}] {fv['title']}: {fv['reason']}")
    logger.raw("=" * 65)

    return 2 if stats["circuit_breaker_reason"] else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="JSON-Driven Google Maps Image Crawler")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Đường dẫn file cấu hình JSON")
    parser.add_argument("--input", help="Ghi đè đường dẫn file JSON đầu vào")
    parser.add_argument("--output", help="Ghi đè thư mục lưu ảnh đầu ra")
    parser.add_argument("--limit", type=int, help="Giới hạn số vendor tối đa trong lần chạy này")
    parser.add_argument("--test", action="store_true", help="Bật chế độ chạy thử theo test_mode_limit")
    parser.add_argument("--no-resume", action="store_true", help="Chạy lại từ đầu, bỏ qua file cờ cũ")
    parser.add_argument("--no-menu", action="store_true", help="Tắt cào ảnh Menu")
    parser.add_argument("--no-general", action="store_true", help="Tắt cào ảnh General")
    parser.add_argument("--no-popup", action="store_true", help="Không bật cửa sổ Terminal riêng xem crawler.log")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config(args.config)

    if args.input:
        config["input_json"] = args.input
    if args.output:
        config["output_dir"] = args.output
    if args.limit is not None:
        config["max_vendors_per_run"] = args.limit
    if args.test:
        config["test_mode"] = True
    if args.no_resume:
        config["resume"] = False
    if args.no_menu:
        config["enable_menu"] = False
    if args.no_general:
        config["enable_general"] = False
    if args.no_popup:
        config["popup_log"] = False

    logger = CrawlLogger(config["log_file"], overwrite=False)
    exit_code = asyncio.run(run_batch_crawler(config, logger))
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
