import asyncio
from contextlib import AsyncExitStack, nullcontext
from io import BytesIO
import os
import re
import json
import sys
import time
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
import httpx
from PIL import Image, ImageOps
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
from crawler_http_diagnostics import BODY_SCAN_BYTES, HttpDiagnostics
from crawler_retry import CrawlFailure, RetryPolicy, VendorAttempt, connection_failure, http_failure, record_vendor_failure

from multi_worker_control import TrafficPaused, atomic_json, current_traffic, sync_directory

# ==============================================================================
# 1. CẤU HÌNH HỆ THỐNG
# ==============================================================================
TARGET_URL = "https://www.google.com/maps/place/SIRYANO+Restaurant+%26+Cafe+(HALAL)/@10.7892935,106.6971549,17z/data=!4m15!1m8!3m7!1s0x317529b60a171b21:0x8b22687aed78d501!2sSIRYANO+Restaurant+%26+Cafe+(HALAL)!8m2!3d10.7892882!4d106.6997352!10e9!16s%2Fg%2F11ykp32qxt!3m5!1s0x317529b60a171b21:0x8b22687aed78d501!8m2!3d10.7892882!4d106.6997352!16s%2Fg%2F11ykp32qxt?authuser=0&hl=en&entry=ttu&g_ep=EgoyMDI2MTEyMy4wIKXMDSoASAFQAw%3D%3D"
SAVE_DIR = "downloaded_images"
MAX_GENERAL_IMAGES = 25
PROFILE_DIR = os.path.abspath("./chrome_profile")
FLAG_FILE = os.path.join(PROFILE_DIR, ".activated")

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}


def create_image_http_client(download_concurrency: int) -> httpx.AsyncClient:
    connections = max(1, int(download_concurrency))
    return httpx.AsyncClient(
        headers=DEFAULT_HEADERS,
        limits=httpx.Limits(
            max_connections=connections,
            max_keepalive_connections=connections,
            keepalive_expiry=30.0,
        ),
    )


# ==============================================================================
# 2. CÁC HÀM TIỆN ÍCH LỌC, TẢI ẢNH VÀ PHÁT HIỆN CHẶN
# ==============================================================================
def is_valid_image(url: str) -> bool:
    u = (url or "").lower()
    path_junk = [
        "/a/", "/a-/", "/ogw/", "default-user",
        "/maps/vt", "vt/pb=", "gstatic.com",
    ]
    if not u or u.endswith(".svg") or any(k in u for k in path_junk):
        return False
    # Ảnh thật trên CDN Google Maps có mã base64 ngẫu nhiên (vd: chứa 'ad-'), tránh lọc nhầm.
    photo_cdn = (
        "googleusercontent.com/grass-cs/",
        "googleusercontent.com/gps-cs-s/",
        "googleusercontent.com/gpms-cs-s/",
        "googleusercontent.com/p/",
    )
    if any(prefix in u for prefix in photo_cdn):
        return True
    token_junk = ["logo", "icon", "avatar", "banner", "ad-", "pixel"]
    return not any(k in u for k in token_junk)


def sanitize_vendor_name(vendor_name: str) -> str:
    clean = re.sub(r'[\\/*?:"<>|]', "", vendor_name or "").strip()
    if not clean or clean in (".", "..") or not clean.strip(". "):
        return "Restaurant"
    return clean


def detect_block_reason(
    status_code: int | None = None,
    page_url: str = "",
    body_text: str = ""
) -> str | None:
    if status_code == 429:
        return "HTTP 429 (Too Many Requests)"
    if status_code == 403:
        return "HTTP 403 (Forbidden)"

    url_lower = (page_url or "").lower()
    if "/sorry/" in url_lower or "sorry/index" in url_lower:
        return "Google chuyển hướng sang trang CAPTCHA (/sorry/)"
    if "accounts.google.com" in url_lower and ("signin" in url_lower or "servicelogin" in url_lower or "challenge" in url_lower):
        return "Phiên đăng nhập Google hết hạn hoặc yêu cầu xác minh tài khoản"

    text_lower = (body_text or "").lower()
    block_markers = [
        "unusual traffic from your computer",
        "detected unusual traffic",
        "our systems have detected unusual traffic",
        "verify you are human",
        "verify it's you",
        "i'm not a robot",
    ]
    for marker in block_markers:
        if marker in text_lower:
            return f"Google yêu cầu xác minh / CAPTCHA ({marker})"

    return None


def _normalize_resolution_param(resolution: str | None) -> str:
    val = (resolution or "s0").strip().lstrip("=")
    if re.fullmatch(r"[sw]\d+", val):
        return val
    return "s0"


def _normalize_image_format(image_format: str | None) -> str:
    fmt = (image_format or "webp").strip().lower().lstrip(".")
    if fmt in ("jpg", "jpeg"):
        return "jpg"
    return "webp"


def _process_image_bytes(raw_bytes: bytes, image_format: str, quality: int, compress: bool) -> bytes:
    """Chuyển đổi/tối ưu ảnh giữ nguyên 100% kích thước pixel gốc và hướng xoay EXIF."""
    fmt = _normalize_image_format(image_format)
    if fmt == "jpg" and not compress:
        return raw_bytes
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            buf = BytesIO()
            if fmt == "webp":
                if img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGB")
                img.save(buf, format="WEBP", quality=quality, method=2)
                return buf.getvalue()
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            optimized = buf.getvalue()
            if len(optimized) < len(raw_bytes):
                return optimized
    except Exception:
        pass
    return raw_bytes


def _decoded_image(data: bytes, image_format: str, quality: int, compress: bool) -> bytes:
    with Image.open(BytesIO(data)) as image:
        image.load()
    return _process_image_bytes(data, image_format, quality, compress)


async def _fetch_image(
    client: httpx.AsyncClient,
    img_url: str,
    timeout: float,
    compress: bool,
    jpeg_quality: int,
    image_format: str,
    *,
    diagnostics: HttpDiagnostics | None = None,
    category: str | None = None,
) -> tuple[bytes | None, CrawlFailure | None]:
    started = time.perf_counter()
    response = None
    request_ms = None

    def report(failure: CrawlFailure, exception: Exception | None = None) -> CrawlFailure:
        if diagnostics is not None:
            diagnostics.record(
                phase="image", category=category, url=img_url,
                elapsed_ms=request_ms if request_ms is not None else (time.perf_counter() - started) * 1000,
                status=response.status_code if response is not None else failure.status,
                headers=response.headers if response is not None else None,
                body=response.content if response is not None else None,
                final_url=str(response.url) if response is not None else None,
                exception=exception, error_type=failure.error_type,
            )
        return failure

    async def fetch():
        nonlocal response, request_ms
        resp = await client.get(img_url, timeout=timeout, follow_redirects=True)
        response = resp
        request_ms = (time.perf_counter() - started) * 1000
        body_text = ""
        if "text/html" in resp.headers.get("content-type", "").lower() or resp.content[:2000].lstrip()[:1] == b"<":
            body_text = resp.content[:2000].decode("utf-8", errors="replace")
        challenge = detect_block_reason(page_url=str(resp.url), body_text=body_text)
        if challenge:
            return None, report(CrawlFailure(challenge, "blocked", status=resp.status_code, stop_batch=True))
        if resp.status_code != 200:
            error_body = resp.content[:BODY_SCAN_BYTES].decode("utf-8", "replace") if resp.status_code == 503 else ""
            return None, report(http_failure(resp.status_code, resp.headers.get("retry-after"), error_body=error_body))
        try:
            data = await asyncio.to_thread(_decoded_image, resp.content, image_format, jpeg_quality, compress)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            return None, report(CrawlFailure(
                "Phản hồi HTTP 200 không chứa ảnh đọc được", "invalid_image", retryable=True
            ), exc)
        return data, None

    async def fetch_with_errors():
        try:
            return await asyncio.wait_for(fetch(), timeout=max(10.0, float(timeout) + 15.0))
        except (TimeoutError, httpx.TimeoutException) as exc:
            return None, report(CrawlFailure("Tải ảnh quá thời gian", "timeout", retryable=True), exc)
        except (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError) as exc:
            failure = connection_failure(str(exc))
            if failure.error_type == "tls_error":
                return None, report(failure, exc)
            return None, report(CrawlFailure(str(exc) or type(exc).__name__, "network", retryable=True), exc)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            return None, report(CrawlFailure(str(exc) or type(exc).__name__, "download_error"), exc)

    traffic = current_traffic.get()
    with traffic.request("image") if traffic else nullcontext() as outcome:
        result = await fetch_with_errors()
        if outcome:
            outcome(result[1])
        return result


def _save_image(path: str, data: bytes) -> None:
    # Exclusive creation keeps a retry from overwriting an existing image.
    if current_traffic.get():
        target = os.path.dirname(path)
        with NamedTemporaryFile(dir=target, prefix=".crawl-ai-", suffix=".tmp", delete=False) as staging:
            try:
                staging.write(data)
                staging.flush()
                os.fsync(staging.fileno())
                staging.close()
                os.link(staging.name, path)
                sync_directory(target)
            finally:
                os.unlink(staging.name)
        return
    handle = open(path, "xb")
    try:
        with handle:
            handle.write(data)
    except OSError:
        os.unlink(path)
        raise


async def download_image_with_status(
    client: httpx.AsyncClient,
    img_url: str,
    save_path: str,
    timeout: float = 25.0,
    compress: bool = False,
    jpeg_quality: int = 85,
    image_format: str = "jpg",
) -> tuple[bool, int | None, str | None]:
    data, failure = await _fetch_image(client, img_url, timeout, compress, jpeg_quality, image_format)
    if failure:
        return False, failure.status, failure.reason
    try:
        _save_image(save_path, data)
    except OSError as exc:
        return False, None, str(exc)
    return True, 200, None


async def download_image(
    client: httpx.AsyncClient,
    img_url: str,
    save_path: str,
    timeout: float = 25.0
) -> bool:
    ok, _, _ = await download_image_with_status(client, img_url, save_path, timeout=timeout)
    return ok


def clean_image_list(raw_urls: list, resolution: str = "s0") -> list:
    res_param = _normalize_resolution_param(resolution)
    cleaned = []
    seen = set()
    for u in raw_urls:
        clean = u.split('&quot;')[0].split('"')[0].split("'")[0]
        if not is_valid_image(clean):
            continue
        if "googleusercontent.com" in clean:
            if "=" in clean:
                clean = re.sub(r'=w\d+.*|=s\d+.*', f'={res_param}', clean)
            else:
                clean = f"{clean}={res_param}"
        base = clean.split("=")[0] if "googleusercontent" in clean else clean.split("?")[0]
        if base not in seen:
            seen.add(base)
            cleaned.append(clean)
    return cleaned


def _extract_image_base(url: str) -> str:
    return url.split("=")[0] if "googleusercontent" in url else url.split("?")[0]


def _read_output_json(path: str, default: list | dict) -> list | dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return default
    if not isinstance(data, type(default)) or (isinstance(data, list) and not all(
        isinstance(item, dict) and isinstance(item.get("file_name"), str) and isinstance(item.get("url"), str)
        for item in data
    )):
        raise ValueError(f"JSON không hợp lệ: {path}")
    return data


def _write_output_json(path: str, data: list | dict) -> None:
    if current_traffic.get():
        atomic_json(path, data, indent=2)
        return
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=os.path.dirname(path), delete=False) as handle:
        temporary = handle.name
        try:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.close()
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def _indexed_image_exists(entry: dict, directory: str) -> bool:
    name = entry.get("file_name")
    if not isinstance(name, str) or not name or os.path.basename(name) != name:
        return False
    target_path = os.path.join(directory, name)
    for attempt in range(4):
        try:
            with Image.open(target_path) as image:
                image.verify()
            return True
        except PermissionError:
            if attempt == 3:
                return False
            time.sleep(0.03)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            return False
    return False


def recover_image_index(index_path: str, entries: list[dict]) -> list[dict]:
    """Reconcile the last image write in an isolated worker, including after SIGKILL."""
    journal_path = index_path + ".pending"
    pending = _read_output_json(journal_path, {})
    if not pending:
        return entries
    if _indexed_image_exists(pending, os.path.dirname(index_path)):
        if any(entry["file_name"] == pending["file_name"] and entry["url"] != pending["url"] for entry in entries):
            raise ValueError(f"Ảnh đang ghi xung đột chỉ mục: {journal_path}")
        entries = [entry for entry in entries if entry["url"] != pending["url"]] + [pending]
        entries.sort(key=lambda entry: int(re.search(r"_(\d+)\.[^.]+$", entry["file_name"])[1]))
        _write_output_json(index_path, entries)
    os.unlink(journal_path)
    sync_directory(os.path.dirname(index_path))
    return entries


def _prioritize_failure(failures: list[CrawlFailure]) -> CrawlFailure | None:
    if not failures:
        return None
    best = max(failures, key=lambda failure: (
        failure.stop_batch, failure.retryable, failure.status == 429,
        failure.error_type == "gateway_upstream", failure.retry_after
    ))
    return CrawlFailure(
        best.reason, best.error_type, best.retryable, best.status,
        max(failure.retry_after for failure in failures), best.stop_batch,
    )


async def _download_image_batch(
    http_client: httpx.AsyncClient,
    urls: list[str],
    target_dir: str,
    file_prefix: str,
    label: str,
    download_timeout_sec: float,
    delay_between_images_sec: float,
    verbose: bool,
    concurrency: int = 3,
    compress: bool = True,
    jpeg_quality: int = 85,
    image_format: str = "webp",
    *,
    index_path: str,
    existing_entries: list[dict],
    attempt: VendorAttempt,
    diagnostics: HttpDiagnostics | None = None,
) -> tuple[list[dict], int, int, list[int], CrawlFailure | None]:
    """Reuse indexed images and persist successful downloads before the next attempt."""
    ext = _normalize_image_format(image_format)
    traffic = current_traffic.get()
    if traffic:
        existing_entries = recover_image_index(index_path, existing_entries)
    indexed = {entry.get("url") for entry in existing_entries if _indexed_image_exists(entry, target_dir)}
    occupied = set(os.listdir(target_dir)) | {entry.get("file_name") for entry in existing_entries}
    ordinal = re.compile(rf"{re.escape(file_prefix)}_(\d+)\.[^.]+", re.IGNORECASE)
    # Keep the original ordinal on a fresh run or when filling a gap left by a retry.
    names = set(f"{file_prefix}_{idx:02d}.{ext}" for idx in range(1, len(urls) + 1))
    next_index = len(urls) + 1
    jobs = []
    for idx, url in enumerate(urls, 1):
        if url in indexed:
            continue
        name = f"{file_prefix}_{idx:02d}.{ext}"
        if name in occupied:
            while (name := f"{file_prefix}_{next_index:02d}.{ext}") in occupied or name in names:
                next_index += 1
            next_index += 1
        occupied.add(name)
        jobs.append((idx, url, name))

    sem = asyncio.Semaphore(max(1, int(concurrency)))
    stop_event = asyncio.Event()
    saved: dict[int, dict] = {}
    statuses = []
    failures = []

    def merged_index() -> list[dict]:
        added = {record["url"]: record for _, record in sorted(saved.items())}
        existing = []
        for entry in existing_entries:
            replacement = added.pop(entry.get("url"), None)
            existing.append({**entry, **replacement} if replacement else entry)
        records = existing + list(added.values())
        if not saved:
            return records

        def file_order(entry: dict) -> float:
            match = ordinal.fullmatch(entry["file_name"])
            return int(match[1]) if match else float("inf")

        return sorted(records, key=file_order)

    async def worker(idx: int, url: str, name: str) -> None:
        async with sem:
            if stop_event.is_set():
                return
            key = (label, url)
            failure = attempt.permanent_images.get(key)
            if failure is None:
                try:
                    data, failure = await _fetch_image(
                        http_client, url, download_timeout_sec, compress, jpeg_quality, ext,
                        diagnostics=diagnostics, category=label,
                    )
                except TrafficPaused:
                    stop_event.set()
                    raise
                if failure is None:
                    try:
                        record = {"file_name": name, "url": url}
                        if traffic:
                            # Record ownership first so a crash after publishing the image can be repaired.
                            _write_output_json(index_path + ".pending", record)
                        _save_image(os.path.join(target_dir, name), data)
                        saved[idx] = record
                        _write_output_json(index_path, merged_index())
                        if traffic:
                            os.unlink(index_path + ".pending")
                            sync_directory(target_dir)
                    except OSError as exc:
                        saved.pop(idx, None)
                        if traffic:
                            stop_event.set()
                        failure = CrawlFailure(f"Không ghi được ảnh hoặc JSON: {exc}", "output_error")
                    else:
                        statuses.append(200)
                        if verbose:
                            print(f"  [{label} {idx:02d}/{len(urls):02d}] Đã lưu: {name}")
            if failure:
                failures.append(failure)
                if failure.status is not None:
                    statuses.append(failure.status)
                if not failure.retryable:
                    attempt.permanent_images[key] = failure
                if failure.defer_remaining_images() or (traffic and failure.status == 503):
                    stop_event.set()
            if delay_between_images_sec > 0 and not stop_event.is_set():
                await asyncio.sleep(delay_between_images_sec)

    await asyncio.gather(*(worker(*job) for job in jobs))
    logs = merged_index()
    if not os.path.exists(index_path):
        _write_output_json(index_path, logs)
    return logs, len(saved), len(jobs) - len(saved), statuses, _prioritize_failure(failures)


# ==============================================================================
# 3. MODULE CÀO DỮ LIỆU GOOGLE MAPS
# ==============================================================================
def create_browser_config(
    profile_dir: str = PROFILE_DIR,
    headless: bool = True,
    verbose: bool = True,
) -> BrowserConfig:
    extra_args = [
        "--disk-cache-size=52428800",
        "--media-cache-size=52428800",
    ]
    if sys.platform == "darwin":
        # Match Playwright's launch_persistent_context on macOS so saved login cookies decrypt.
        extra_args.append("--use-mock-keychain")
    return BrowserConfig(
        headless=headless,
        ignore_https_errors=False,
        user_data_dir=profile_dir,
        use_managed_browser=True,
        viewport_width=1280,
        viewport_height=800,
        user_agent_mode="random",
        verbose=verbose,
        extra_args=extra_args,
    )


def build_js_code(
    enable_menu: bool = True,
    enable_general: bool = True,
    max_general_images: int = MAX_GENERAL_IMAGES
) -> str:
    enable_menu_js = "true" if enable_menu else "false"
    enable_general_js = "true" if enable_general else "false"
    max_general_js = max(1, int(max_general_images))

    return f"""
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const waitUntil = async (fn, maxMs = 3000, stepMs = 250) => {{
        const start = Date.now();
        while (Date.now() - start < maxMs) {{
            if (fn()) return true;
            await sleep(stepMs);
        }}
        return false;
    }};
    const ENABLE_MENU = {enable_menu_js};
    const ENABLE_GENERAL = {enable_general_js};
    const MAX_GENERAL_LIMIT = {max_general_js};

    const isValidImageUrl = (url) => {{
        if (!url) return false;
        const u = url.toLowerCase();
        const pathJunk = [
            '/a/', '/a-/', '/ogw/', 'default-user',
            '/maps/vt', 'vt/pb=', 'gstatic.com'
        ];
        if (u.endsWith('.svg') || pathJunk.some(k => u.includes(k))) return false;
        const photoCdn = [
            'googleusercontent.com/grass-cs/',
            'googleusercontent.com/gps-cs-s/',
            'googleusercontent.com/gpms-cs-s/',
            'googleusercontent.com/p/'
        ];
        if (photoCdn.some(prefix => u.includes(prefix))) return true;
        const tokenJunk = ['logo', 'icon', 'avatar', 'banner', 'ad-', 'pixel'];
        return !tokenJunk.some(k => u.includes(k));
    }};
    const extractImageBase = (url) => {{
        const clean = (url || '').split('&quot;')[0].split('"')[0].split("'")[0];
        return clean.includes('googleusercontent') ? clean.split('=')[0] : clean.split('?')[0];
    }};

    // Module 1: Đợi khung thông tin quán render, xử lý Popup và Tên nhà cung cấp
    await waitUntil(() => !!(
        document.querySelector('h1') &&
        (
            document.querySelector('button[role="tab"], div[role="tab"]') ||
            document.querySelector('button[jsaction*="heroHeaderImage"], button[aria-label*="Photo of"], button[aria-label*="Ảnh về"], button.aoRNLd')
        )
    ), 4500, 200);

    const dismissBtn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim().toLowerCase() === 'dismiss');
    if (dismissBtn) {{ dismissBtn.click(); await sleep(350); }}

    let vendorName = '';
    const h1 = document.querySelector('h1');
    if (h1 && h1.innerText.trim()) {{
        vendorName = h1.innerText.trim();
    }} else {{
        const m = window.location.href.match(/place\\/([^\\/@]+)/);
        if (m) vendorName = decodeURIComponent(m[1].replace(/\\+/g, ' '));
    }}
    if (!vendorName) vendorName = 'Restaurant';

    if (window.logDebug) {{
        await window.logDebug(`Nhà cung cấp: ${{vendorName}}`);
    }}

    // Module 2: Thu thập ảnh Menu (Thanh cuộn ngang)
    const collectedMenuMap = new Map();
    const addMenuUrl = (url) => {{
        const clean = (url || '').split('&quot;')[0].split('"')[0].split("'")[0];
        if (!isValidImageUrl(clean)) return;
        const base = extractImageBase(clean);
        if (base && !collectedMenuMap.has(base)) {{
            collectedMenuMap.set(base, clean);
        }}
    }};
    let clickedMenuTab = false;

    if (ENABLE_MENU) {{
        const isHeadingCandidate = (el) => {{
            if (!el || el.closest('[role="tablist"], [role="tab"], button, a')) return false;
            const cls = typeof el.className === 'string' ? el.className : '';
            if (cls.includes('Io6YTe') || cls.includes('LRkQ2') || cls.includes('Gpq6kf')) return false;
            return true;
        }};

        const findMenuHeading = () => {{
            const matchHeading = (selector) => Array.from(document.querySelectorAll(selector)).find(el => {{
                if (!isHeadingCandidate(el)) return false;
                const t = el.textContent.trim().toLowerCase();
                const r = el.getBoundingClientRect();
                return (t === 'menu' || t === 'thực đơn') && r.top >= 110 && r.top < 600;
            }});
            return matchHeading('h2') || matchHeading('div, span');
        }};

        let menuBtn = Array.from(document.querySelectorAll('button, div[role="tab"]')).find(b => {{
            const txt = (b.textContent || '').trim().toLowerCase();
            return (txt === 'menu' || txt === 'thực đơn') && !b.className.includes('wR3cXd');
        }});
        if (!menuBtn && findMenuHeading()) {{
            menuBtn = Array.from(document.querySelectorAll('button')).find(b => {{
                const txt = (b.textContent || '').trim().toLowerCase();
                return txt === 'see more' || txt === 'xem thêm';
            }});
        }}
        if (menuBtn) {{
            clickedMenuTab = true;
            menuBtn.click();
            await waitUntil(() => !!findMenuHeading() || !!document.querySelector('div.cRLbXd, div.dryRY'), 3500, 250);
            await sleep(400);
        }}

        const getMenuBounds = () => {{
            const menuHeading = findMenuHeading();
            const topLimit = menuHeading ? menuHeading.getBoundingClientRect().top : 120;

            const hlHeading = Array.from(document.querySelectorAll('h2, div, span')).find(el => {{
                if (!isHeadingCandidate(el)) return false;
                const t = el.textContent.trim().toLowerCase();
                const r = el.getBoundingClientRect();
                return (t === 'highlights' || t === 'món nổi bật' || t === 'phổ biến') && r.top > Math.max(200, topLimit + 20);
            }});

            const bottomLimit = hlHeading ? hlHeading.getBoundingClientRect().top : (topLimit + 280);

            return {{ topLimit, bottomLimit }};
        }};

        const getMenuCarouselEl = () => {{
            const {{ topLimit, bottomLimit }} = getMenuBounds();
            return Array.from(document.querySelectorAll('div.cRLbXd, div.dryRY')).find(c => {{
                const r = c.getBoundingClientRect();
                return r.top >= topLimit - 20 && r.bottom <= bottomLimit + 30 && r.width > 100;
            }});
        }};

        const hasMenuSection = clickedMenuTab || !!findMenuHeading() || !!getMenuCarouselEl();

        if (hasMenuSection) {{
            const collectFromMenuCarouselOnly = () => {{
                const {{ topLimit, bottomLimit }} = getMenuBounds();
                const carousel = getMenuCarouselEl();

                if (carousel) {{
                    carousel.querySelectorAll('img').forEach(img => {{
                        if (img.src && img.src.includes('googleusercontent.com')) {{
                            addMenuUrl(img.src);
                        }}
                    }});
                }}

                document.querySelectorAll('button.K4UgGe').forEach(b => {{
                    const r = b.getBoundingClientRect();
                    if (r.top >= topLimit - 20 && r.bottom <= bottomLimit + 20) {{
                        const img = b.querySelector('img');
                        if (img && img.src && img.src.includes('googleusercontent.com')) {{
                            addMenuUrl(img.src);
                        }}
                    }}
                }});

                document.querySelectorAll('img').forEach(img => {{
                    if (!img.src || !img.src.includes('googleusercontent.com')) return;
                    const r = img.getBoundingClientRect();
                    if (r.top >= topLimit - 10 && r.bottom <= bottomLimit + 10 && r.width > 40 && r.height > 40) {{
                        addMenuUrl(img.src);
                    }}
                }});
            }};

            collectFromMenuCarouselOnly();

            const getMenuNextBtn = () => {{
                const {{ topLimit, bottomLimit }} = getMenuBounds();
                const candidateBtns = Array.from(document.querySelectorAll('button')).filter(b => {{
                    const r = b.getBoundingClientRect();
                    return r.top >= topLimit - 20 && r.bottom <= bottomLimit + 30 && r.width > 0;
                }});

                return candidateBtns.find(b => {{
                    const r = b.getBoundingClientRect();
                    const aria = (b.getAttribute('aria-label') || '').toLowerCase();
                    const txt = b.textContent.trim();

                    if (aria.includes('prev') || aria.includes('trước') || txt === '' || r.left < 200) {{
                        return false;
                    }}

                    const isNext = aria.includes('next') || aria.includes('tiếp') || txt === '' || txt === '' || b.className.includes('cPtXLb') || b.className.includes('XMkGfe');
                    return isNext && r.left >= 250;
                }});
            }};

            let prevCount = collectedMenuMap.size;
            let unchanged = 0;
            for (let step = 0; step < 40; step++) {{
                const {{ topLimit, bottomLimit }} = getMenuBounds();
                const carousel = getMenuCarouselEl();

                let hoverX = 300;
                let hoverY = Math.round((topLimit + bottomLimit) / 2);
                if (carousel) {{
                    const cr = carousel.getBoundingClientRect();
                    hoverX = Math.round(cr.left + cr.width / 2);
                    hoverY = Math.round(cr.top + cr.height / 2);
                    carousel.dispatchEvent(new MouseEvent('mouseover', {{ bubbles: true }}));
                    if (carousel.parentElement) {{
                        carousel.parentElement.dispatchEvent(new MouseEvent('mouseover', {{ bubbles: true }}));
                    }}
                }}

                if (window.moveMouse) await window.moveMouse(hoverX, hoverY);
                if (window.wheelScroll) await window.wheelScroll(500, 0);

                await sleep(200);

                const nextBtn = getMenuNextBtn();
                if (nextBtn) {{
                    nextBtn.click();
                }}

                if (carousel) {{
                    carousel.scrollLeft += 350;
                    carousel.dispatchEvent(new WheelEvent('wheel', {{ deltaX: 450, deltaY: 0, bubbles: true, cancelable: true }}));
                }}

                await sleep(650);
                collectFromMenuCarouselOnly();

                if (collectedMenuMap.size === prevCount) {{
                    unchanged++;
                    if (!getMenuNextBtn() && unchanged >= 2) {{
                        break;
                    }}
                    if (unchanged >= 4) {{
                        const finalBtn = getMenuNextBtn();
                        if (finalBtn) {{
                            finalBtn.click();
                            await sleep(800);
                            collectFromMenuCarouselOnly();
                        }}
                        if (collectedMenuMap.size === prevCount) {{
                            break;
                        }}
                    }}
                }} else {{
                    unchanged = 0;
                    prevCount = collectedMenuMap.size;
                }}
            }}
        }}

        if (window.logDebug) {{
            await window.logDebug(`[Menu Carousel] Da thu thap: ${{collectedMenuMap.size}} anh.`);
        }}
    }}

    // Module 3: Chỉ mở thư viện ảnh có nhãn khớp nhà hàng hiện tại.
    const normalizeLabel = text => (text || '').normalize('NFC').trim().toLowerCase().replace(/\\s+/g, ' ');
    const ownerName = normalizeLabel(vendorName);
    const isVisible = el => el?.getClientRects().length &&
        !el.closest('[inert],[hidden],[aria-hidden="true"]') && getComputedStyle(el).visibility === 'visible';
    const controlLabel = el => normalizeLabel(el.getAttribute('aria-label') || el.innerText);
    const photoOwner = el => normalizeLabel(el.getAttribute('aria-label'))
        .match(/^(?:photos?(?: and videos| & videos)? of|ảnh(?: và video)? (?:của|về)) (.+)$/)?.[1];
    const findPlacePanel = () => Array.from(document.querySelectorAll('[role="main"][aria-label]')).find(el =>
        isVisible(el) && normalizeLabel(el.getAttribute('aria-label')) === ownerName);
    const findGallery = () => Array.from(document.querySelectorAll('[role="main"][aria-label],[role="dialog"][aria-label]'))
        .find(el => isVisible(el) && photoOwner(el) === ownerName);
    const isAllTab = el => ['all', 'tất cả'].includes(controlLabel(el));
    const findAllTab = root => Array.from(root?.querySelectorAll('button,[role="tab"]') || [])
        .find(el => isVisible(el) && isAllTab(el));

    const openGallery = async () => {{
        const openedGallery = findGallery();
        if (openedGallery) return openedGallery;

        if (clickedMenuTab) {{
            const tabs = Array.from(findPlacePanel()?.querySelectorAll('[role="tab"]') || []).filter(isVisible);
            const overview = tabs.find(el => [
                `overview of ${{ownerName}}`, `tổng quan về ${{ownerName}}`, `tổng quan của ${{ownerName}}`
            ].includes(normalizeLabel(el.getAttribute('aria-label')))) || tabs.find(el =>
                el.getAttribute('aria-selected') !== 'true' && ['overview', 'tổng quan'].includes(controlLabel(el)));
            overview?.click();
        }}

        const findHero = () => {{
            const place = findPlacePanel();
            if (!place) return null;
            const controls = Array.from(place.querySelectorAll('button'));
            return controls.find(el => isVisible(el) && photoOwner(el) === ownerName) ||
                controls.find(el => isVisible(el) && !el.closest('.Ymd7jc[role="link"][aria-label]') &&
                    !photoOwner(el) && (el.matches('button.aoRNLd,button[jsaction*="heroHeaderImage"],button.zEjzpe') ||
                        /^(see photos|xem ảnh)\\b/u.test(controlLabel(el))));
        }};
        const findInlineAllTab = () => {{
            const regions = findPlacePanel()?.querySelectorAll('[role="region"][aria-label]') || [];
            const photoRegion = Array.from(regions).find(el => isVisible(el) && photoOwner(el) === ownerName);
            return findAllTab(photoRegion);
        }};
        await waitUntil(() => findGallery() || findHero() || findInlineAllTab(), 3500, 200);
        if (findGallery()) return findGallery();

        const trigger = findHero();
        trigger?.click();
        if (trigger) await waitUntil(findGallery, 9000, 250);
        if (findGallery()) return findGallery();

        const allTab = findInlineAllTab();
        allTab?.click();
        if (allTab) await waitUntil(findGallery, 3500, 250);
        return findGallery();
    }};

    // Module 4: Thu thập và cuộn dọc bên trong thư viện đã xác nhận.
    const collectedGeneralMap = new Map();
    let generalGalleryStatus = ENABLE_GENERAL ? 'unavailable' : 'disabled';
    const addGeneralUrl = (url) => {{
        if (collectedGeneralMap.size >= MAX_GENERAL_LIMIT || !isValidImageUrl(url)) return;
        const base = extractImageBase(url);
        if (base && !collectedMenuMap.has(base) && !collectedGeneralMap.has(base)) {{
            collectedGeneralMap.set(base, url);
        }}
    }};

    if (ENABLE_GENERAL) {{
        const gallery = await openGallery();
        if (gallery) {{
            const active = gallery.querySelector('[role="tab"][aria-selected="true"]');
            const allTab = findAllTab(gallery);
            if (allTab && active && !isAllTab(active)) {{
                allTab.click();
                await sleep(550);
            }}

            const mediaIn = root => findGallery() === gallery ? Array.from(root.querySelectorAll(
                'img,[style*="googleusercontent.com"],[style*="streetviewpixels"]'
            )).filter(el => isVisible(el) && !el.closest('.Ymd7jc[role="link"][aria-label]')) : [];
            const imageUrl = el => el.tagName === 'IMG'
                ? (el.width > 50 && el.height > 50 ? el.src : '')
                : (el.style.backgroundImage.match(/url\\(["']?(https:\\/\\/[^"'\\)]+)["']?\\)/)?.[1] || '');
            const isGalleryPhoto = url => /^https:\\/\\/(?:[\\w-]+\\.)*googleusercontent\\.com\\//i.test(url) &&
                isValidImageUrl(url);
            const hasMedia = () => mediaIn(gallery).some(el => {{
                const url = imageUrl(el);
                return isGalleryPhoto(url) || /streetviewpixels[^/]*\\.googleapis\\.com\\//i.test(url);
            }});
            const isScrollable = el => isVisible(el) && el.clientHeight > 80 &&
                el.scrollHeight > el.clientHeight + 2 && /auto|scroll/.test(getComputedStyle(el).overflowY);
            const findScrollableFeed = () => {{
                const media = mediaIn(gallery);
                return [gallery, ...gallery.querySelectorAll('div,[role="feed"]')]
                    .filter(isScrollable)
                    .map(el => ({{el, count: media.filter(item => el.contains(item)).length}}))
                    .filter(candidate => candidate.count > 0)
                    .sort((a, b) => b.count - a.count || Number(a.el.contains(b.el)) - Number(b.el.contains(a.el)))[0]?.el;
            }};
            const collectGeneral = feed => mediaIn(feed).forEach(el => {{
                const url = imageUrl(el);
                if (isGalleryPhoto(url)) addGeneralUrl(url);
            }});

            await waitUntil(hasMedia, 4000, 250);
            if (hasMedia()) {{
                await waitUntil(findScrollableFeed, 6000, 250);
                if (hasMedia()) generalGalleryStatus = 'ready';
                const generalFeed = findScrollableFeed() || gallery;
                collectGeneral(generalFeed);

                const maxGeneralScrollSteps = Math.min(80, Math.max(10, Math.ceil(MAX_GENERAL_LIMIT / 2)));
                let unchangedGen = 0;
                for (let gStep = 0; gStep < maxGeneralScrollSteps && isScrollable(generalFeed); gStep++) {{
                    if (collectedGeneralMap.size >= MAX_GENERAL_LIMIT || findGallery() !== gallery) break;
                    const beforeCount = collectedGeneralMap.size;
                    const beforeTop = generalFeed.scrollTop;
                    if (window.moveMouse && window.wheelScroll) {{
                        const box = generalFeed.getBoundingClientRect();
                        const x = Math.round(Math.min(window.innerWidth - 3, Math.max(2, box.left + box.width * 0.6)));
                        const y = Math.round(Math.min(window.innerHeight - 3, Math.max(2, box.top + box.height * 0.6)));
                        await window.moveMouse(x, y);
                        await window.wheelScroll(0, 900);
                    }} else {{
                        generalFeed.scrollTop += 900;
                    }}
                    await sleep(550);
                    collectGeneral(generalFeed);
                    if (collectedGeneralMap.size === beforeCount) {{
                        await sleep(650);
                        collectGeneral(generalFeed);
                    }}

                    if (generalFeed.scrollTop === beforeTop && collectedGeneralMap.size === beforeCount) break;
                    unchangedGen = collectedGeneralMap.size === beforeCount ? unchangedGen + 1 : 0;
                    if (unchangedGen >= 3) break;
                }}
            }}
        }}

        if (window.logDebug) {{
            await window.logDebug(`[General] ${{generalGalleryStatus}}, ${{collectedGeneralMap.size}} ảnh duy nhất.`);
        }}
    }}

    // Module 5: Trả dữ liệu về Python
    if (window.saveCrawlData) {{
        await window.saveCrawlData({{
            vendor_name: vendorName,
            menu_urls: Array.from(collectedMenuMap.values()),
            general_urls: Array.from(collectedGeneralMap.values()),
            general_gallery_status: generalGalleryStatus
        }});
    }}

    return {{
        vendor_name: vendorName,
        menu_count: collectedMenuMap.size,
        general_count: collectedGeneralMap.size
    }};
    """


class _MapsNavigationStopped(Exception):
    """Stop a failed navigation before Crawl4AI waits or extracts images."""


def _attach_crawler_hooks(crawler: AsyncWebCrawler, state: dict) -> None:
    crawler._crawl_ai_state = state
    if getattr(crawler, "_crawl_ai_hook_installed", False):
        return

    async def after_goto_hook(page, context, **kwargs):
        active_state = getattr(crawler, "_crawl_ai_state", {})
        response = kwargs.get("response")
        status = getattr(response, "status", None)
        headers = getattr(response, "headers", {})
        active_state["page_status_code"] = status
        active_state["final_url"] = page.url
        nav_ms = (time.perf_counter() - active_state["started"]) * 1000

        challenge = detect_block_reason(page_url=page.url)
        body_text = ""
        if not challenge and (status is None or status < 400 or status in (403, 429, 503)):
            try:
                body_text = await asyncio.wait_for(
                    page.evaluate(
                        "() => (document.body && document.body.innerText ? document.body.innerText.slice(0, 2000) : '')"
                    ),
                    timeout=2.0 if status in (429, 503) else 10.0,
                )
            except Exception:
                body_text = ""
            challenge = detect_block_reason(body_text=body_text)

        failure = None
        if challenge:
            failure = CrawlFailure(challenge, "blocked", status=status, stop_batch=True)
        elif status is not None and status >= 400:
            failure = http_failure(status, headers.get("retry-after"), error_body=body_text)
        if failure:
            active_state["failure"] = failure
            if diagnostics := active_state.get("diagnostics"):
                diagnostics.record(
                    phase="maps", url=active_state["url"], final_url=page.url, status=status,
                    headers=headers, body=body_text.encode("utf-8") if body_text else None,
                    elapsed_ms=nav_ms, error_type=failure.error_type,
                )
            print(f"[Google Maps] Dừng trước bước cào ảnh: {failure.reason}")
            if retry_after := headers.get("retry-after"):
                print(f"[Google Maps] Retry-After: {retry_after}.")
            raise _MapsNavigationStopped(failure.reason)

        if getattr(page, "_crawl_ai_hooks_bound", False):
            return

        async def save_data(data):
            cur_state = getattr(crawler, "_crawl_ai_state", {})
            cur_state["payload"] = data
            if cur_state.get("verbose", True):
                print(f"[Data] Đã nhận dữ liệu từ quán: {data.get('vendor_name')}")
                print(f"  Ảnh thực đơn Menu: {len(data.get('menu_urls', []))} ảnh")
                print(f"  Ảnh chung (General): {len(data.get('general_urls', []))} ảnh")

        async def log_debug(msg):
            cur_state = getattr(crawler, "_crawl_ai_state", {})
            if cur_state.get("verbose", True):
                print(f"  [Debug] {msg}")

        async def move_mouse(x, y):
            try:
                await asyncio.wait_for(page.mouse.move(x, y), timeout=5.0)
            except Exception:
                pass

        async def wheel_scroll(dx, dy):
            try:
                await asyncio.wait_for(page.mouse.wheel(dx, dy), timeout=5.0)
            except Exception:
                pass

        for fn_name, fn_impl in [
            ("moveMouse", move_mouse),
            ("wheelScroll", wheel_scroll),
            ("logDebug", log_debug),
            ("saveCrawlData", save_data),
        ]:
            try:
                await page.expose_function(fn_name, fn_impl)
            except Exception:
                pass

        page._crawl_ai_hooks_bound = True

    crawler.crawler_strategy.set_hook("after_goto", after_goto_hook)
    crawler._crawl_ai_hook_installed = True


async def _load_maps_payload(
    crawler: AsyncWebCrawler,
    target_url: str,
    enable_menu: bool,
    enable_general: bool,
    max_general_images: int,
    page_timeout_ms: int,
    verbose: bool,
    diagnostics: HttpDiagnostics | None = None,
) -> tuple[dict | None, CrawlFailure | None]:
    try:
        address = urlsplit(target_url)
        if address.scheme not in ("http", "https") or not address.hostname:
            raise ValueError("URL không có host")
    except ValueError as exc:
        return None, CrawlFailure(f"URL không hợp lệ: {exc}", "invalid_input")

    state = {
        "payload": None, "page_status_code": None, "final_url": "", "failure": None, "verbose": verbose,
        "url": target_url, "diagnostics": diagnostics,
    }
    _attach_crawler_hooks(crawler, state)
    js_code = build_js_code(
        enable_menu=enable_menu,
        enable_general=enable_general,
        max_general_images=max_general_images,
    )
    run_cfg = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        js_code=js_code if "google.com/maps" in target_url else None,
        wait_for="css:h1",
        page_timeout=page_timeout_ms,
        delay_before_return_html=0.2,
        max_retries=0,
        verbose=verbose,
    )
    timeout = max(45.0, page_timeout_ms / 1000.0 + 45.0)
    state["started"] = time.perf_counter()

    def report(failure: CrawlFailure, exception: Exception | None = None, headers=None) -> CrawlFailure:
        if diagnostics is not None:
            diagnostics.record(
                phase="maps", url=target_url, final_url=state["final_url"],
                status=failure.status or state["page_status_code"], headers=headers,
                elapsed_ms=(time.perf_counter() - state["started"]) * 1000,
                exception=exception, error_type=failure.error_type,
            )
        return failure

    try:
        result = await asyncio.wait_for(crawler.arun(url=target_url, config=run_cfg), timeout=timeout)
    except TimeoutError as exc:
        return None, state["failure"] or report(CrawlFailure(
            f"Quá thời gian cào trang ({timeout:.0f}s) - trình duyệt/CDP không phản hồi",
            "browser_hang",
            retryable=True,
        ), exc)
    except Exception as exc:
        return None, state["failure"] or report(connection_failure(str(exc) or type(exc).__name__), exc)

    status = state["page_status_code"] or getattr(result, "redirected_status_code", None) or getattr(result, "status_code", None)
    if state["failure"]:
        return None, state["failure"]
    challenge = detect_block_reason(page_url=getattr(result, "redirected_url", "") or "")
    if challenge:
        return None, report(CrawlFailure(challenge, "blocked", status=status, stop_batch=True))
    if status is not None and status >= 400:
        headers = getattr(result, "response_headers", None) or {}
        return None, report(http_failure(status, headers.get("retry-after")), headers=headers)
    if not result.success:
        return None, report(connection_failure(result.error_message or "Cào trang thất bại"))
    payload = state["payload"]
    if not isinstance(payload, dict) or not all(isinstance(payload.get(key), list) for key in ("menu_urls", "general_urls")):
        if not run_cfg.js_code:
            return None, CrawlFailure("URL không được luồng lấy ảnh Google Maps hỗ trợ", "invalid_input")
        return None, CrawlFailure("Trang tải chưa hoàn chỉnh hoặc chưa trả dữ liệu ảnh", "incomplete_page", retryable=True)
    return payload, None


async def _run_vendor_crawl(
    crawler: AsyncWebCrawler,
    http_client: httpx.AsyncClient,
    target_url: str,
    attempt: VendorAttempt,
    vendor_name_override: str | None = None,
    save_dir: str = SAVE_DIR,
    vendor_dir_override: str | None = None,
    max_general_images: int = MAX_GENERAL_IMAGES,
    enable_menu: bool = True,
    enable_general: bool = True,
    menu_resolution: str = "s2048",
    general_resolution: str = "s1600",
    image_format: str = "webp",
    compress_images: bool = True,
    menu_jpeg_quality: int = 85,
    general_jpeg_quality: int = 82,
    download_concurrency: int = 3,
    skip_empty_vendor: bool = False,
    page_timeout_ms: int = 60000,
    download_timeout_sec: float = 25.0,
    delay_between_images_sec: float = 0.0,
    vendor_metadata: dict | None = None,
    verbose: bool = True,
    diagnostics: HttpDiagnostics | None = None,
) -> dict:
    attempt.failure = None
    if attempt.payload is None:
        traffic = current_traffic.get()
        with traffic.request("maps") if traffic else nullcontext() as outcome:
            attempt.payload, attempt.failure = await _load_maps_payload(
                crawler, target_url, enable_menu, enable_general, max_general_images, page_timeout_ms, verbose,
                diagnostics=diagnostics,
            )
            if outcome:
                outcome(attempt.failure)
    if attempt.failure:
        failure = attempt.failure
        return {
            "success": False,
            "vendor_name": vendor_name_override or "Restaurant",
            "target_url": target_url,
            "vendor_dir": "",
            "menu_count": 0,
            "general_count": 0,
            "menu_errors": 0,
            "general_errors": 0,
            "http_statuses": [failure.status] if failure.status is not None else [],
            "block_reason": failure.reason if failure.error_type == "blocked" else None,
            "error": failure.reason,
            "error_type": failure.error_type,
        }

    crawl_payload = attempt.payload
    gallery_failure = None
    if enable_general and crawl_payload.get("general_gallery_status") == "unavailable":
        attempt.payload = None
        gallery_failure = CrawlFailure(
            "Chưa mở được thư viện ảnh của nhà hàng", "incomplete_page", retryable=True,
        )
    raw_menu = crawl_payload.get("menu_urls", [])
    raw_general = crawl_payload.get("general_urls", [])
    vendor_name = vendor_name_override or crawl_payload.get("vendor_name", "Restaurant")

    clean_vendor_name = sanitize_vendor_name(vendor_name)
    vendor_dir = vendor_dir_override or os.path.join(save_dir, clean_vendor_name)
    menu_dir = os.path.join(vendor_dir, "menu")
    general_dir = os.path.join(vendor_dir, "general")

    menu_json_path = os.path.join(menu_dir, "menu_images_info.json")
    general_json_path = os.path.join(general_dir, "general_images_info.json")

    menu_res_param = _normalize_resolution_param(menu_resolution)
    general_res_param = _normalize_resolution_param(general_resolution)
    img_ext = _normalize_image_format(image_format)

    menu_urls = clean_image_list(raw_menu, resolution=menu_res_param) if enable_menu else []
    known_menu_bases = {_extract_image_base(u) for u in menu_urls}
    existing_menu_logs = _read_output_json(menu_json_path, [])
    existing_general_logs = _read_output_json(general_json_path, [])
    summary_path = os.path.join(vendor_dir, "vendor_info.json")
    previous_summary = _read_output_json(summary_path, {})

    if enable_general and not enable_menu:
        for existing_item in existing_menu_logs:
            if existing_item.get("url"):
                known_menu_bases.add(_extract_image_base(existing_item["url"]))

    general_urls = []
    if enable_general:
        for u in clean_image_list(raw_general, resolution=general_res_param):
            if _extract_image_base(u) not in known_menu_bases:
                general_urls.append(u)
        general_urls = general_urls[:max_general_images]

    if skip_empty_vendor and not menu_urls and not general_urls and not existing_menu_logs and not existing_general_logs:
        attempt.failure = gallery_failure
        if verbose and not gallery_failure:
            print(f"\nBO QUA [{clean_vendor_name.upper()}]: 0 ảnh (không tạo thư mục).")
        return {
            "success": gallery_failure is None,
            "skipped_empty": gallery_failure is None,
            "vendor_name": vendor_name,
            "target_url": target_url,
            "vendor_dir": vendor_dir,
            "menu_count": 0,
            "general_count": 0,
            "menu_saved_this_run": 0,
            "general_saved_this_run": 0,
            "menu_errors": 0,
            "general_errors": int(gallery_failure is not None),
            "http_statuses": [],
            "block_reason": None,
            "error": gallery_failure.reason if gallery_failure else None,
            "error_type": gallery_failure.error_type if gallery_failure else None,
        }

    os.makedirs(menu_dir, exist_ok=True)
    os.makedirs(general_dir, exist_ok=True)

    if verbose:
        print(f"\nKET QUA QUET ANH [{clean_vendor_name.upper()}]:")
        print(f"  Thư mục lưu: {os.path.abspath(vendor_dir)}")
        print(f"  Số lượng ảnh Menu: {len(menu_urls)} ảnh")
        print(f"  Số lượng ảnh Chung: {len(general_urls)} ảnh")

    menu_logs = existing_menu_logs
    general_logs = existing_general_logs
    menu_saved = general_saved = 0
    menu_errors = general_errors = 0
    http_statuses = []
    menu_failure = general_failure = None

    if enable_menu:
        if menu_urls and verbose:
            print(f"\n[1/2] Đang lưu ảnh Menu vào: {menu_dir}")
        menu_logs, menu_saved, menu_errors, menu_statuses, menu_failure = await _download_image_batch(
            http_client=http_client,
            urls=menu_urls,
            target_dir=menu_dir,
            file_prefix="menu_page",
            label="Menu",
            download_timeout_sec=download_timeout_sec,
            delay_between_images_sec=delay_between_images_sec,
            verbose=verbose,
            concurrency=download_concurrency,
            compress=compress_images,
            jpeg_quality=menu_jpeg_quality,
            image_format=img_ext,
            index_path=menu_json_path,
            existing_entries=existing_menu_logs,
            attempt=attempt,
            diagnostics=diagnostics,
        )
        http_statuses.extend(menu_statuses)

    defer_general = menu_failure and (
        menu_failure.defer_remaining_images() or (current_traffic.get() and menu_failure.status == 503)
    )
    if gallery_failure:
        general_errors = 1
        general_failure = gallery_failure
    elif enable_general and defer_general:
        indexed_general = {entry["url"] for entry in general_logs if _indexed_image_exists(entry, general_dir)}
        general_errors = sum(url not in indexed_general for url in general_urls)
    elif enable_general:
        if general_urls and verbose:
            print(f"\n[2/2] Đang lưu ảnh Chung vào: {general_dir}")
        general_logs, general_saved, general_errors, gen_statuses, general_failure = await _download_image_batch(
            http_client=http_client,
            urls=general_urls,
            target_dir=general_dir,
            file_prefix="general",
            label="General",
            download_timeout_sec=download_timeout_sec,
            delay_between_images_sec=delay_between_images_sec,
            verbose=verbose,
            concurrency=download_concurrency,
            compress=compress_images,
            jpeg_quality=general_jpeg_quality,
            image_format=img_ext,
            index_path=general_json_path,
            existing_entries=existing_general_logs,
            attempt=attempt,
            diagnostics=diagnostics,
        )
        http_statuses.extend(gen_statuses)

    failure = _prioritize_failure([item for item in (menu_failure, general_failure) if item])
    attempt.failure = failure
    menu_count = sum(_indexed_image_exists(item, menu_dir) for item in menu_logs)
    general_count = sum(_indexed_image_exists(item, general_dir) for item in general_logs)
    summary_data = {
        "vendor_name": vendor_name,
        "target_url": target_url,
        "total_menu_images": menu_count,
        "total_general_images": general_count,
        "image_format": img_ext,
        "resolution": f"menu={menu_res_param}, general={general_res_param} ({img_ext.upper()}, Full uncropped)",
    }
    if vendor_metadata:
        for key in ("stt", "phone", "address", "cuisineType"):
            if key in vendor_metadata and vendor_metadata[key] not in (None, ""):
                summary_data[key] = vendor_metadata[key]

    summary_data.update(previous_summary)
    summary_data["total_menu_images"] = menu_count
    summary_data["total_general_images"] = general_count
    if summary_data != previous_summary:
        _write_output_json(summary_path, summary_data)

    if verbose and not failure:
        print("\nHOAN TAT.")
        print(f"  Thư mục nhà cung cấp: {os.path.abspath(vendor_dir)}")
        print(f"    |-- menu/ ({menu_count} ảnh)")
        print(f"    \\-- general/ ({general_count} ảnh)")

    return {
        "success": failure is None,
        "skipped_empty": False,
        "vendor_name": vendor_name,
        "target_url": target_url,
        "vendor_dir": vendor_dir,
        "menu_count": menu_count,
        "general_count": general_count,
        "menu_saved_this_run": menu_saved,
        "general_saved_this_run": general_saved,
        "menu_errors": menu_errors,
        "general_errors": general_errors,
        "http_statuses": http_statuses,
        "block_reason": failure.reason if failure and failure.error_type == "blocked" else None,
        "error": failure.reason if failure else None,
        "error_type": failure.error_type if failure else None,
    }


async def crawl_single_vendor(
    target_url: str,
    vendor_name: str | None = None,
    save_dir: str = SAVE_DIR,
    vendor_dir_override: str | None = None,
    max_general_images: int = MAX_GENERAL_IMAGES,
    enable_menu: bool = True,
    enable_general: bool = True,
    menu_resolution: str = "s2048",
    general_resolution: str = "s1600",
    image_format: str = "webp",
    compress_images: bool = True,
    menu_jpeg_quality: int = 85,
    general_jpeg_quality: int = 82,
    download_concurrency: int = 3,
    skip_empty_vendor: bool = False,
    crawler: AsyncWebCrawler | None = None,
    http_client: httpx.AsyncClient | None = None,
    profile_dir: str = PROFILE_DIR,
    page_timeout_ms: int = 60000,
    download_timeout_sec: float = 25.0,
    delay_between_images_sec: float = 0.0,
    vendor_metadata: dict | None = None,
    verbose: bool = True,
    *,
    attempt: VendorAttempt | None = None,
    diagnostics: HttpDiagnostics | None = None,
) -> dict:
    """Cào ảnh Menu và General cho một vendor, hỗ trợ tái sử dụng browser/HTTP session."""
    async with AsyncExitStack() as stack:
        active_crawler = crawler
        if active_crawler is None:
            browser_cfg = create_browser_config(profile_dir=profile_dir)
            active_crawler = await stack.enter_async_context(AsyncWebCrawler(config=browser_cfg))

        active_client = http_client
        if active_client is None:
            active_client = await stack.enter_async_context(create_image_http_client(download_concurrency))

        return await _run_vendor_crawl(
            crawler=active_crawler,
            http_client=active_client,
            target_url=target_url,
            attempt=attempt if attempt is not None else VendorAttempt(),
            vendor_name_override=vendor_name,
            save_dir=save_dir,
            vendor_dir_override=vendor_dir_override,
            max_general_images=max_general_images,
            enable_menu=enable_menu,
            enable_general=enable_general,
            menu_resolution=menu_resolution,
            general_resolution=general_resolution,
            image_format=image_format,
            compress_images=compress_images,
            menu_jpeg_quality=menu_jpeg_quality,
            general_jpeg_quality=general_jpeg_quality,
            download_concurrency=download_concurrency,
            skip_empty_vendor=skip_empty_vendor,
            page_timeout_ms=page_timeout_ms,
            download_timeout_sec=download_timeout_sec,
            delay_between_images_sec=delay_between_images_sec,
            vendor_metadata=vendor_metadata,
            verbose=verbose,
            diagnostics=diagnostics,
        )


async def main() -> int:
    if not os.path.exists(FLAG_FILE):
        print("\n" + "=" * 65)
        print("[CHƯA KÍCH HOẠT] Máy này chưa đăng nhập tài khoản Google.")
        print("Mỗi máy bắt buộc phải tự đăng nhập tài khoản trước.")
        print("Vui lòng mở terminal và chạy: python login_account.py")
        print("=" * 65 + "\n")
        return 1

    print("Bắt đầu cào ảnh Menu & General (Bản gốc =s0)...")
    print(f"Sử dụng profile: {PROFILE_DIR}")

    config = _read_output_json(os.path.join(os.path.dirname(__file__), "config", "crawler_config.json"), {})
    log_file = config.get("log_file", "data/logs/crawler.log")
    policy = RetryPolicy.from_config(config)
    attempt = VendorAttempt()
    for index in range(policy.max_retries + 1):
        attempt.failure = None
        try:
            result = await crawl_single_vendor(
                target_url=TARGET_URL,
                save_dir=SAVE_DIR,
                max_general_images=MAX_GENERAL_IMAGES,
                skip_empty_vendor=bool(config.get("skip_empty_vendor", True)),
                profile_dir=PROFILE_DIR,
                verbose=True,
                attempt=attempt,
                diagnostics=HttpDiagnostics.beside_log(log_file, None, index + 1),
            )
            if result["success"]:
                return 0
            failure = attempt.failure or CrawlFailure(result["error"] or "Cào thất bại", "scrape_error")
        except Exception as exc:
            failure = connection_failure(str(exc) or type(exc).__name__)
        title = (attempt.payload or {}).get("vendor_name") or urlsplit(TARGET_URL).path.split("/")[3].replace("+", " ")
        print(f"[Vendor {title}] {failure.reason}")
        if not failure.retryable or index == policy.max_retries:
            record_vendor_failure(log_file, {"title": title, "url": TARGET_URL}, failure.reason, index)
            print(f"[Vendor {title}] FAILED sau {index} retry")
            return 1
        delay = policy.delay_for(index, failure.retry_after, rate_limited=failure.status == 429)
        print(f"[Vendor {title}] Retry {index + 1}/{policy.max_retries} sau {delay:.1f} giây")
        await asyncio.sleep(delay)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
