import asyncio
from contextlib import AsyncExitStack
from io import BytesIO
import os
import re
import json
import httpx
from PIL import Image, ImageOps
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode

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


# ==============================================================================
# 2. CÁC HÀM TIỆN ÍCH LỌC, TẢI ẢNH VÀ PHÁT HIỆN CHẶN
# ==============================================================================
def is_valid_image(url: str) -> bool:
    u = url.lower()
    junk = [
        "logo", "icon", "avatar", "banner", "ad-", "pixel",
        "/a/", "/a-/", "/ogw/", "default-user",
        "/maps/vt", "vt/pb=", "gstatic.com"
    ]
    if any(k in u for k in junk) or u.endswith(".svg"):
        return False
    return True


def sanitize_vendor_name(vendor_name: str) -> str:
    clean = re.sub(r'[\\/*?:"<>|]', "", vendor_name or "").strip()
    return clean or "Restaurant"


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


async def download_image_with_status(
    client: httpx.AsyncClient,
    img_url: str,
    save_path: str,
    timeout: float = 25.0,
    compress: bool = False,
    jpeg_quality: int = 85,
    image_format: str = "jpg",
) -> tuple[bool, int | None, str | None]:
    async def _fetch_and_save() -> tuple[bool, int | None, str | None]:
        resp = await client.get(img_url, timeout=timeout, follow_redirects=True)
        if resp.status_code == 200:
            content = await asyncio.to_thread(
                _process_image_bytes, resp.content, image_format, jpeg_quality, compress
            )
            with open(save_path, "wb") as f:
                f.write(content)
            return True, 200, None
        print(f"  [Lỗi HTTP {resp.status_code}] {img_url}")
        return False, resp.status_code, f"HTTP {resp.status_code}"

    try:
        return await asyncio.wait_for(_fetch_and_save(), timeout=max(10.0, float(timeout) + 15.0))
    except asyncio.TimeoutError:
        print(f"  [Lỗi Timeout] Tải ảnh quá thời gian ({img_url})")
        return False, None, "Download timeout"
    except Exception as e:
        print(f"  [Lỗi tải] {e}")
        return False, None, str(e)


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


def _load_existing_json_list(file_path: str) -> list:
    if not os.path.exists(file_path):
        return []
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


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
) -> tuple[list[dict], int, list[int], str | None]:
    """Tải song song có kiểm soát ảnh của một nhóm (menu/general) và kiểm tra mã lỗi HTTP."""
    if not urls:
        return [], 0, [], None

    ext = _normalize_image_format(image_format)
    sem = asyncio.Semaphore(max(1, int(concurrency)))
    stop_event = asyncio.Event()
    total = len(urls)
    results: list[dict | None] = [None] * total

    async def _worker(idx: int, img_url: str) -> tuple[int | None, str | None, bool]:
        if stop_event.is_set():
            return None, None, False
        async with sem:
            if stop_event.is_set():
                return None, None, False
            file_name = f"{file_prefix}_{idx:02d}.{ext}"
            save_path = os.path.join(target_dir, file_name)
            ok, status_code, _ = await download_image_with_status(
                http_client,
                img_url,
                save_path,
                timeout=download_timeout_sec,
                compress=compress,
                jpeg_quality=jpeg_quality,
                image_format=ext,
            )
            if not ok and status_code == 429 and not stop_event.is_set():
                await asyncio.sleep(5.0)
                ok, status_code, _ = await download_image_with_status(
                    http_client,
                    img_url,
                    save_path,
                    timeout=download_timeout_sec,
                    compress=compress,
                    jpeg_quality=jpeg_quality,
                    image_format=ext,
                )
            if ok:
                results[idx - 1] = {"file_name": file_name, "url": img_url}
                if verbose:
                    print(f"  [{label} {idx:02d}/{total:02d}] Đã lưu: {file_name}")
            elif status_code in (429, 403):
                stop_event.set()
                return status_code, detect_block_reason(status_code=status_code), False
            if delay_between_images_sec > 0 and not stop_event.is_set():
                await asyncio.sleep(delay_between_images_sec)
            return status_code, None, ok

    task_outputs = await asyncio.gather(*(_worker(idx, u) for idx, u in enumerate(urls, 1)))

    logs = [item for item in results if item is not None]
    errors = 0
    http_statuses = []
    block_reason = None

    for status_code, blk, ok in task_outputs:
        if status_code is not None:
            http_statuses.append(status_code)
        if blk and not block_reason:
            block_reason = blk
        if not ok and (status_code is not None or blk is not None):
            errors += 1
        elif not ok and not stop_event.is_set():
            errors += 1

    return logs, errors, http_statuses, block_reason


# ==============================================================================
# 3. MODULE CÀO DỮ LIỆU GOOGLE MAPS
# ==============================================================================
def create_browser_config(
    profile_dir: str = PROFILE_DIR,
    headless: bool = True,
    verbose: bool = True,
) -> BrowserConfig:
    return BrowserConfig(
        headless=headless,
        user_data_dir=profile_dir,
        use_managed_browser=True,
        viewport_width=1280,
        viewport_height=800,
        user_agent_mode="random",
        verbose=verbose,
        extra_args=[
            "--disk-cache-size=52428800",
            "--media-cache-size=52428800",
        ],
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
        const junk = [
            'logo', 'icon', 'avatar', 'banner', 'ad-', 'pixel',
            '/a/', '/a-/', '/ogw/', 'default-user',
            '/maps/vt', 'vt/pb=', 'gstatic.com'
        ];
        return !u.endsWith('.svg') && !junk.some(k => u.includes(k));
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

    // Module 3: Mở kho ảnh cho phần General (Menu chỉ cuộn ngang ở Module 2, không cuộn dọc)
    const countFeedMedia = (el) => {{
        if (!el) return 0;
        return el.querySelectorAll('img').length + el.querySelectorAll('[style*="googleusercontent.com"]').length;
    }};

    const findGalleryFeed = () => {{
        const candidates = [
            document.querySelector('div[role="feed"]'),
            ...Array.from(document.querySelectorAll('div.m6QErb.DxyBCb')),
            document.querySelector('div[aria-label*="Photos"]'),
            document.querySelector('div[aria-label*="Ảnh"]'),
        ].filter(Boolean);
        return (
            candidates.find(el => el.scrollHeight > el.clientHeight && countFeedMedia(el) > 0) ||
            candidates.find(el => countFeedMedia(el) > 0) ||
            candidates[0] ||
            null
        );
    }};

    if (ENABLE_GENERAL) {{
        const findHeroTrigger = () => (
            document.querySelector('button[aria-label*="Photo of"]') ||
            document.querySelector('button[aria-label*="Ảnh về"]') ||
            document.querySelector('button.aoRNLd') ||
            document.querySelector('button[jsaction*="heroHeaderImage"]') ||
            document.querySelector('button.zEjzpe') ||
            Array.from(document.querySelectorAll('button')).find(b => {{
                const txt = (b.textContent || '').trim().toLowerCase();
                return txt.includes('see photos') || txt.includes('xem ảnh');
            }}) ||
            document.querySelector('div.AeaXub')
        );

        let overviewBtn = Array.from(document.querySelectorAll('button, div[role="tab"]')).find(b => {{
            const txt = (b.textContent || '').trim().toLowerCase();
            return txt === 'overview' || txt === 'tổng quan';
        }});
        if (overviewBtn && clickedMenuTab) {{
            overviewBtn.click();
            await waitUntil(() => !!findHeroTrigger(), 3000, 200);
            await sleep(300);
        }} else {{
            await waitUntil(() => !!findHeroTrigger(), 3000, 200);
        }}

        const heroBtn = findHeroTrigger();
        if (heroBtn) {{
            heroBtn.click();
            await waitUntil(() => {{
                const f = findGalleryFeed();
                return !!f && countFeedMedia(f) > 0;
            }}, 3500, 250);
            await sleep(350);
        }}
    }}

    // Module 4: Thu thập ảnh chung (General)
    const collectedGeneralMap = new Map();
    const addGeneralUrl = (url) => {{
        const clean = (url || '').split('&quot;')[0].split('"')[0].split("'")[0];
        if (!isValidImageUrl(clean)) return;
        const base = extractImageBase(clean);
        if (base && !collectedMenuMap.has(base) && !collectedGeneralMap.has(base)) {{
            collectedGeneralMap.set(base, clean);
        }}
    }};

    if (ENABLE_GENERAL) {{
        const allChip = Array.from(document.querySelectorAll('button, div[role="tab"]')).find(b => {{
            const txt = (b.textContent || '').trim().toLowerCase();
            const aria = (b.getAttribute('aria-label') || '').toLowerCase();
            return (txt === 'all' || txt === 'tất cả' || aria === 'all' || aria === 'tất cả') && !b.className.includes('wR3cXd');
        }});

        if (allChip) {{
            allChip.click();
            await waitUntil(() => {{
                const f = findGalleryFeed();
                return !!f && countFeedMedia(f) > 0;
            }}, 2500, 250);
            await sleep(350);
        }}

        const generalFeed = findGalleryFeed();

        const collectGeneralFromFeed = (feed) => {{
            if (!feed) return;
            feed.querySelectorAll('img').forEach(img => {{
                if (img.src && img.src.includes('googleusercontent.com') && img.width > 50 && img.height > 50) {{
                    addGeneralUrl(img.src);
                }}
            }});
            feed.querySelectorAll('[style*="googleusercontent.com"]').forEach(el => {{
                const m = (el.style.backgroundImage || '').match(/url\\(["']?(https:\\/\\/[^"'\\)]+)["']?\\)/);
                if (m) {{
                    addGeneralUrl(m[1]);
                }}
            }});
        }};

        if (generalFeed) {{
            collectGeneralFromFeed(generalFeed);
            const maxGeneralScrollSteps = Math.min(80, Math.max(10, Math.ceil(MAX_GENERAL_LIMIT / 2)));
            let unchangedGen = 0;
            for (let gStep = 0; gStep < maxGeneralScrollSteps; gStep++) {{
                if (collectedGeneralMap.size >= MAX_GENERAL_LIMIT) break;
                const beforeCount = collectedGeneralMap.size;
                const beforeTop = generalFeed.scrollTop;
                generalFeed.scrollTop += 900;
                await sleep(550);
                collectGeneralFromFeed(generalFeed);
                if (collectedGeneralMap.size === beforeCount) {{
                    await sleep(650);
                    collectGeneralFromFeed(generalFeed);
                }}

                if (collectedGeneralMap.size >= MAX_GENERAL_LIMIT) break;
                if (generalFeed.scrollTop === beforeTop && collectedGeneralMap.size === beforeCount) {{
                    break;
                }}
                unchangedGen = (collectedGeneralMap.size === beforeCount) ? (unchangedGen + 1) : 0;
                if (unchangedGen >= 3) break;
            }}
        }}

        if (window.logDebug) {{
            await window.logDebug(`[General] Da thu thap: ${{collectedGeneralMap.size}} anh duy nhat.`);
        }}
    }}

    // Module 5: Trả dữ liệu về Python
    if (window.saveCrawlData) {{
        await window.saveCrawlData({{
            vendor_name: vendorName,
            menu_urls: Array.from(collectedMenuMap.values()),
            general_urls: Array.from(collectedGeneralMap.values())
        }});
    }}

    return {{
        vendor_name: vendorName,
        menu_count: collectedMenuMap.size,
        general_count: collectedGeneralMap.size
    }};
    """


def _attach_crawler_hooks(crawler: AsyncWebCrawler, state: dict) -> None:
    crawler._crawl_ai_state = state
    if getattr(crawler, "_crawl_ai_hook_installed", False):
        return

    async def after_goto_hook(page, context, **kwargs):
        active_state = getattr(crawler, "_crawl_ai_state", {})
        resp = kwargs.get("response")
        if resp is not None:
            active_state["page_status_code"] = getattr(resp, "status", None)
        active_state["final_url"] = page.url

        try:
            body_text = await asyncio.wait_for(
                page.evaluate(
                    "() => (document.body && document.body.innerText ? document.body.innerText.slice(0, 2000) : '')"
                ),
                timeout=10.0,
            )
        except Exception:
            body_text = ""

        block_reason = detect_block_reason(
            status_code=active_state.get("page_status_code"),
            page_url=active_state.get("final_url", ""),
            body_text=body_text
        )
        if block_reason:
            active_state["block_reason"] = block_reason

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


async def _run_vendor_crawl(
    crawler: AsyncWebCrawler,
    http_client: httpx.AsyncClient,
    target_url: str,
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
) -> dict:
    run_state = {
        "payload": {},
        "page_status_code": None,
        "final_url": "",
        "block_reason": None,
        "verbose": verbose,
    }
    _attach_crawler_hooks(crawler, run_state)

    js_code = build_js_code(
        enable_menu=enable_menu,
        enable_general=enable_general,
        max_general_images=max_general_images
    )
    run_cfg = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        js_code=js_code if "google.com/maps" in target_url else None,
        wait_for="css:h1",
        page_timeout=page_timeout_ms,
        delay_before_return_html=0.2,
        verbose=verbose,
    )

    arun_timeout_sec = max(45.0, (page_timeout_ms / 1000.0) + 45.0)
    try:
        result = await asyncio.wait_for(
            crawler.arun(url=target_url, config=run_cfg),
            timeout=arun_timeout_sec,
        )
    except asyncio.TimeoutError:
        err_msg = f"Quá thời gian cào trang ({arun_timeout_sec:.0f}s) - trình duyệt/CDP không phản hồi"
        if verbose:
            print(f"[Timeout] {err_msg}")
        return {
            "success": False,
            "vendor_name": vendor_name_override or "Restaurant",
            "target_url": target_url,
            "vendor_dir": "",
            "menu_count": 0,
            "general_count": 0,
            "menu_errors": 0,
            "general_errors": 0,
            "http_statuses": [],
            "block_reason": run_state.get("block_reason"),
            "error": err_msg,
            "error_type": "browser_hang",
        }
    except Exception as e:
        err_msg = str(e)
        err_type = "timeout" if "timeout" in err_msg.lower() else "network"
        return {
            "success": False,
            "vendor_name": vendor_name_override or "Restaurant",
            "target_url": target_url,
            "vendor_dir": "",
            "menu_count": 0,
            "general_count": 0,
            "menu_errors": 0,
            "general_errors": 0,
            "http_statuses": [],
            "block_reason": run_state.get("block_reason"),
            "error": err_msg,
            "error_type": err_type,
        }

    if run_state.get("block_reason"):
        return {
            "success": False,
            "vendor_name": vendor_name_override or "Restaurant",
            "target_url": target_url,
            "vendor_dir": "",
            "menu_count": 0,
            "general_count": 0,
            "menu_errors": 0,
            "general_errors": 0,
            "http_statuses": [run_state["page_status_code"]] if run_state.get("page_status_code") else [],
            "block_reason": run_state["block_reason"],
            "error": run_state["block_reason"],
            "error_type": "blocked",
        }

    if not result.success:
        err_msg = result.error_message or "Cào trang thất bại"
        err_lower = err_msg.lower()
        block_reason = detect_block_reason(
            status_code=run_state.get("page_status_code"),
            page_url=run_state.get("final_url", ""),
            body_text=err_msg
        )
        err_type = "blocked" if block_reason else ("timeout" if "timeout" in err_lower else "scrape_error")
        if verbose:
            print(f"[Lỗi] Cào trang thất bại: {err_msg}")
        return {
            "success": False,
            "vendor_name": vendor_name_override or "Restaurant",
            "target_url": target_url,
            "vendor_dir": "",
            "menu_count": 0,
            "general_count": 0,
            "menu_errors": 0,
            "general_errors": 0,
            "http_statuses": [run_state["page_status_code"]] if run_state.get("page_status_code") else [],
            "block_reason": block_reason,
            "error": err_msg,
            "error_type": err_type,
        }

    crawl_payload = run_state.get("payload", {})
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
    existing_menu_logs = [] if enable_menu else _load_existing_json_list(menu_json_path)
    existing_general_logs = [] if enable_general else _load_existing_json_list(general_json_path)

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
        if verbose:
            print(f"\nBO QUA [{clean_vendor_name.upper()}]: 0 ảnh (không tạo thư mục).")
        return {
            "success": True,
            "skipped_empty": True,
            "vendor_name": vendor_name,
            "target_url": target_url,
            "vendor_dir": vendor_dir,
            "menu_count": 0,
            "general_count": 0,
            "menu_saved_this_run": 0,
            "general_saved_this_run": 0,
            "menu_errors": 0,
            "general_errors": 0,
            "http_statuses": [],
            "block_reason": None,
            "error": None,
            "error_type": None,
        }

    os.makedirs(menu_dir, exist_ok=True)
    os.makedirs(general_dir, exist_ok=True)

    dirs_to_clear = []
    if enable_menu:
        dirs_to_clear.append(menu_dir)
    if enable_general:
        dirs_to_clear.append(general_dir)

    for d in dirs_to_clear:
        for old_file in os.listdir(d):
            try:
                os.remove(os.path.join(d, old_file))
            except Exception:
                pass

    if verbose:
        print(f"\nKET QUA QUET ANH [{clean_vendor_name.upper()}]:")
        print(f"  Thư mục lưu: {os.path.abspath(vendor_dir)}")
        print(f"  Số lượng ảnh Menu: {len(menu_urls)} ảnh")
        print(f"  Số lượng ảnh Chung: {len(general_urls)} ảnh")

    menu_logs = [] if enable_menu else existing_menu_logs
    general_logs = [] if enable_general else existing_general_logs
    menu_errors = 0
    general_errors = 0
    http_statuses = []
    block_reason = None

    if enable_menu:
        if menu_urls:
            if verbose:
                print(f"\n[1/2] Đang lưu ảnh Menu vào: {menu_dir}")
            menu_logs, menu_errors, menu_statuses, block_reason = await _download_image_batch(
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
            )
            http_statuses.extend(menu_statuses)

        with open(menu_json_path, "w", encoding="utf-8") as f:
            json.dump(menu_logs, f, ensure_ascii=False, indent=2)

    if enable_general and not block_reason:
        if general_urls:
            if verbose:
                print(f"\n[2/2] Đang lưu ảnh Chung vào: {general_dir}")
            general_logs, general_errors, gen_statuses, block_reason = await _download_image_batch(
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
            )
            http_statuses.extend(gen_statuses)

        with open(general_json_path, "w", encoding="utf-8") as f:
            json.dump(general_logs, f, ensure_ascii=False, indent=2)

    summary_path = os.path.join(vendor_dir, "vendor_info.json")
    summary_data = {
        "vendor_name": vendor_name,
        "target_url": target_url,
        "total_menu_images": len(menu_logs),
        "total_general_images": len(general_logs),
        "image_format": img_ext,
        "resolution": f"menu={menu_res_param}, general={general_res_param} ({img_ext.upper()}, Full uncropped)",
    }
    if vendor_metadata:
        for key in ("stt", "phone", "address", "cuisineType"):
            if key in vendor_metadata and vendor_metadata[key] not in (None, ""):
                summary_data[key] = vendor_metadata[key]

    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary_data, f, ensure_ascii=False, indent=2)

    if verbose and not block_reason:
        print("\nHOAN TAT.")
        print(f"  Thư mục nhà cung cấp: {os.path.abspath(vendor_dir)}")
        print(f"    |-- menu/ ({len(menu_logs)} ảnh)")
        print(f"    \\-- general/ ({len(general_logs)} ảnh)")

    return {
        "success": block_reason is None,
        "skipped_empty": False,
        "vendor_name": vendor_name,
        "target_url": target_url,
        "vendor_dir": vendor_dir,
        "menu_count": len(menu_logs),
        "general_count": len(general_logs),
        "menu_saved_this_run": len(menu_logs) if enable_menu else 0,
        "general_saved_this_run": len(general_logs) if enable_general else 0,
        "menu_errors": menu_errors,
        "general_errors": general_errors,
        "http_statuses": http_statuses,
        "block_reason": block_reason,
        "error": block_reason,
        "error_type": "blocked" if block_reason else None,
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
) -> dict:
    """Cào ảnh Menu và General cho một vendor, hỗ trợ tái sử dụng browser/HTTP session."""
    async with AsyncExitStack() as stack:
        active_crawler = crawler
        if active_crawler is None:
            browser_cfg = create_browser_config(profile_dir=profile_dir)
            active_crawler = await stack.enter_async_context(AsyncWebCrawler(config=browser_cfg))

        active_client = http_client
        if active_client is None:
            active_client = await stack.enter_async_context(httpx.AsyncClient(headers=DEFAULT_HEADERS))

        return await _run_vendor_crawl(
            crawler=active_crawler,
            http_client=active_client,
            target_url=target_url,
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
        )


async def main():
    if not os.path.exists(FLAG_FILE):
        print("\n" + "=" * 65)
        print("[CHƯA KÍCH HOẠT] Máy này chưa đăng nhập tài khoản Google.")
        print("Mỗi máy bắt buộc phải tự đăng nhập tài khoản trước.")
        print("Vui lòng mở terminal và chạy: python login_account.py")
        print("=" * 65 + "\n")
        return

    print("Bắt đầu cào ảnh Menu & General (Bản gốc =s0)...")
    print(f"Sử dụng profile: {PROFILE_DIR}")

    await crawl_single_vendor(
        target_url=TARGET_URL,
        save_dir=SAVE_DIR,
        max_general_images=MAX_GENERAL_IMAGES,
        profile_dir=PROFILE_DIR,
        verbose=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
