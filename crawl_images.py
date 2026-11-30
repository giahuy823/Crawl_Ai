import asyncio
import os
import re
import json
import httpx
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode

# ==============================================================================
# 1. CẤU HÌNH HỆ THỐNG
# ==============================================================================
TARGET_URL = "https://www.google.com/maps/place/Nh%C3%A0+h%C3%A0ng+M%C3%93N+NGON+%C4%90%C3%80+L%E1%BA%A0T/data=!4m7!3m6!1s0x317113b0fb6cf135:0xbc548a27f312acfb!8m2!3d11.9388116!4d108.4454041!16s%2Fg%2F11tf8c62f_!19sChIJNfFs-7ATcTER-6wS8yeKVLw?authuser=0&hl=en&g_ep=EgoyMDI2MTEyMi4wIJJjKgBIAVAD&rclk=1"
SAVE_DIR = "downloaded_images"
MAX_GENERAL_IMAGES = 25
PROFILE_DIR = os.path.abspath("./chrome_profile")
FLAG_FILE = os.path.join(PROFILE_DIR, ".activated")


# ==============================================================================
# 2. CÁC HÀM TIỆN ÍCH LỌC VÀ TẢI ẢNH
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


async def download_image(client: httpx.AsyncClient, img_url: str, save_path: str) -> bool:
    try:
        resp = await client.get(img_url, timeout=25.0, follow_redirects=True)
        if resp.status_code == 200:
            with open(save_path, "wb") as f:
                f.write(resp.content)
            return True
        else:
            print(f"  [Lỗi HTTP {resp.status_code}] {img_url}")
    except Exception as e:
        print(f"  [Lỗi tải] {e}")
    return False


def clean_image_list(raw_urls: list) -> list:
    cleaned = []
    seen = set()
    for u in raw_urls:
        clean = u.split('&quot;')[0].split('"')[0].split("'")[0]
        if not is_valid_image(clean):
            continue
        if "googleusercontent.com" in clean:
            if "=" in clean:
                clean = re.sub(r'=w\d+.*|=s\d+.*', '=s0', clean)
            else:
                clean = clean + '=s0'
        base = clean.split("=")[0] if "googleusercontent" in clean else clean.split("?")[0]
        if base not in seen:
            seen.add(base)
            cleaned.append(clean)
    return cleaned


# ==============================================================================
# 3. MODULE CÀO DỮ LIỆU GOOGLE MAPS
# ==============================================================================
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

    browser_cfg = BrowserConfig(
        headless=True,
        user_data_dir=PROFILE_DIR,
        use_managed_browser=True,
        viewport_width=1280,
        viewport_height=800,
        user_agent_mode="random"
    )

    js_code = """
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    
    // Module 1: Xử lý Popup và Tên nhà cung cấp
    const dismissBtn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim().toLowerCase() === 'dismiss');
    if (dismissBtn) { dismissBtn.click(); await sleep(500); }

    let vendorName = '';
    const h1 = document.querySelector('h1');
    if (h1 && h1.innerText.trim()) {
        vendorName = h1.innerText.trim();
    } else {
        const m = window.location.href.match(/place\\/([^\\/@]+)/);
        if (m) vendorName = decodeURIComponent(m[1].replace(/\\+/g, ' '));
    }
    if (!vendorName) vendorName = 'Restaurant';

    if (window.logDebug) {
        await window.logDebug(`Nhà cung cấp: ${vendorName}`);
    }

    // Module 2: Thu thập ảnh Menu (Thanh cuộn ngang)
    const collectedMenuSet = new Set();

    let menuBtn = Array.from(document.querySelectorAll('button, div[role="tab"]')).find(b => {
        const txt = (b.textContent || '').trim().toLowerCase();
        return (txt === 'menu' || txt === 'thực đơn') && !b.className.includes('wR3cXd');
    });
    if (!menuBtn) {
        menuBtn = Array.from(document.querySelectorAll('button')).find(b => {
            const txt = (b.textContent || '').trim().toLowerCase();
            return txt === 'see more' || txt === 'xem thêm';
        });
    }
    if (menuBtn) {
        menuBtn.click();
        await sleep(3500);
    }

    const getMenuBounds = () => {
        const menuHeading = Array.from(document.querySelectorAll('h2, div, span')).find(el => {
            const t = el.textContent.trim().toLowerCase();
            const r = el.getBoundingClientRect();
            return (t === 'menu' || t === 'thực đơn') && r.top > 150 && r.top < 600;
        });
        
        const hlHeading = Array.from(document.querySelectorAll('h2, div, span')).find(el => {
            const t = el.textContent.trim().toLowerCase();
            const r = el.getBoundingClientRect();
            return (t === 'highlights' || t === 'món nổi bật' || t === 'phổ biến') && r.top > 250;
        });

        const topLimit = menuHeading ? menuHeading.getBoundingClientRect().top : 250;
        const bottomLimit = hlHeading ? hlHeading.getBoundingClientRect().top : (topLimit + 280);

        return { topLimit, bottomLimit };
    };

    const getMenuCarouselEl = () => {
        const { topLimit, bottomLimit } = getMenuBounds();
        return Array.from(document.querySelectorAll('div.cRLbXd, div.dryRY')).find(c => {
            const r = c.getBoundingClientRect();
            return r.top >= topLimit - 20 && r.bottom <= bottomLimit + 30 && r.width > 100;
        });
    };

    const collectFromMenuCarouselOnly = () => {
        const { topLimit, bottomLimit } = getMenuBounds();
        const carousel = getMenuCarouselEl();

        if (carousel) {
            carousel.querySelectorAll('img').forEach(img => {
                if (img.src && img.src.includes('googleusercontent.com')) {
                    collectedMenuSet.add(img.src);
                }
            });
        }

        document.querySelectorAll('button.K4UgGe').forEach(b => {
            const r = b.getBoundingClientRect();
            if (r.top >= topLimit - 20 && r.bottom <= bottomLimit + 20) {
                const img = b.querySelector('img');
                if (img && img.src && img.src.includes('googleusercontent.com')) {
                    collectedMenuSet.add(img.src);
                }
            }
        });

        document.querySelectorAll('img').forEach(img => {
            if (!img.src || !img.src.includes('googleusercontent.com')) return;
            const r = img.getBoundingClientRect();
            if (r.top >= topLimit - 10 && r.bottom <= bottomLimit + 10 && r.width > 40 && r.height > 40) {
                collectedMenuSet.add(img.src);
            }
        });
    };

    collectFromMenuCarouselOnly();

    const getMenuNextBtn = () => {
        const { topLimit, bottomLimit } = getMenuBounds();
        const candidateBtns = Array.from(document.querySelectorAll('button')).filter(b => {
            const r = b.getBoundingClientRect();
            return r.top >= topLimit - 20 && r.bottom <= bottomLimit + 30 && r.width > 0;
        });

        return candidateBtns.find(b => {
            const r = b.getBoundingClientRect();
            const aria = (b.getAttribute('aria-label') || '').toLowerCase();
            const txt = b.textContent.trim();

            if (aria.includes('prev') || aria.includes('trước') || txt === '' || r.left < 200) {
                return false;
            }

            const isNext = aria.includes('next') || aria.includes('tiếp') || txt === '' || txt === '' || b.className.includes('cPtXLb') || b.className.includes('XMkGfe');
            return isNext && r.left >= 250;
        });
    };

    let prevCount = collectedMenuSet.size;
    let unchanged = 0;
    for (let step = 0; step < 40; step++) {
        const { topLimit, bottomLimit } = getMenuBounds();
        const carousel = getMenuCarouselEl();

        let hoverX = 300;
        let hoverY = Math.round((topLimit + bottomLimit) / 2);
        if (carousel) {
            const cr = carousel.getBoundingClientRect();
            hoverX = Math.round(cr.left + cr.width / 2);
            hoverY = Math.round(cr.top + cr.height / 2);
            carousel.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
            if (carousel.parentElement) {
                carousel.parentElement.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
            }
        }

        if (window.moveMouse) await window.moveMouse(hoverX, hoverY);
        if (window.wheelScroll) await window.wheelScroll(500, 0);

        await sleep(250);

        const nextBtn = getMenuNextBtn();
        if (nextBtn) {
            nextBtn.click();
        }

        if (carousel) {
            carousel.scrollLeft += 350;
            carousel.dispatchEvent(new WheelEvent('wheel', { deltaX: 450, deltaY: 0, bubbles: true, cancelable: true }));
        }

        await sleep(800);
        collectFromMenuCarouselOnly();

        if (collectedMenuSet.size === prevCount) {
            unchanged++;
            if (unchanged >= 5) {
                const finalBtn = getMenuNextBtn();
                if (finalBtn) {
                    finalBtn.click();
                    await sleep(1000);
                    collectFromMenuCarouselOnly();
                }
                if (collectedMenuSet.size === prevCount) {
                    break;
                }
            }
        } else {
            unchanged = 0;
            prevCount = collectedMenuSet.size;
        }
    }

    if (window.logDebug) {
        await window.logDebug(`[Menu Carousel] Da thu thap: ${collectedMenuSet.size} anh.`);
    }

    // Module 3: Thu thập thêm ảnh Menu từ kho ảnh (nếu có)
    let overviewBtn = Array.from(document.querySelectorAll('button, div[role="tab"]')).find(b => {
        const txt = (b.textContent || '').trim().toLowerCase();
        return txt === 'overview' || txt === 'tổng quan';
    });
    if (overviewBtn) {
        overviewBtn.click();
        await sleep(2000);
    }

    const heroBtn = document.querySelector('button[aria-label*="Photo of"]') ||
                    document.querySelector('button[aria-label*="Ảnh về"]') ||
                    document.querySelector('button.aoRNLd') ||
                    document.querySelector('button[jsaction*="heroHeaderImage"]') ||
                    document.querySelector('div.AeaXub');
    if (heroBtn) {
        heroBtn.click();
        await sleep(3000);
    }

    const galleryMenuChip = Array.from(document.querySelectorAll('button, div[role="tab"]')).find(b => {
        const txt = (b.textContent || '').trim().toLowerCase();
        const aria = (b.getAttribute('aria-label') || '').toLowerCase();
        return (txt === 'menu' || txt === 'thực đơn' || aria === 'menu' || aria === 'thực đơn') && !b.className.includes('wR3cXd');
    });

    if (galleryMenuChip) {
        galleryMenuChip.click();
        await sleep(2500);

        const photoFeed = document.querySelector('div[role="feed"]') ||
                          document.querySelector('div.m6QErb.DxyBCb') ||
                          document.querySelector('div[aria-label*="Photos"]');
        if (photoFeed) {
            for (let i = 0; i < 8; i++) {
                photoFeed.scrollTop += 900;
                await sleep(700);

                photoFeed.querySelectorAll('img').forEach(img => {
                    if (img.src && img.src.includes('googleusercontent.com') && img.width > 50 && img.height > 50) {
                        collectedMenuSet.add(img.src);
                    }
                });
            }
        }
    }

    if (window.logDebug) {
        await window.logDebug(`[Tong hop Menu] Da thu thap tong cong: ${collectedMenuSet.size} anh.`);
    }

    // Module 4: Thu thập ảnh chung (General)
    const collectedGeneralSet = new Set();

    const allChip = Array.from(document.querySelectorAll('button, div[role="tab"]')).find(b => {
        const txt = (b.textContent || '').trim().toLowerCase();
        const aria = (b.getAttribute('aria-label') || '').toLowerCase();
        return (txt === 'all' || txt === 'tất cả' || aria === 'all' || aria === 'tất cả') && !b.className.includes('wR3cXd');
    });

    if (allChip) {
        allChip.click();
        await sleep(2500);
    }

    const generalFeed = document.querySelector('div[role="feed"]') ||
                        document.querySelector('div.m6QErb.DxyBCb') ||
                        document.querySelector('div[aria-label*="Photos"]') ||
                        document.querySelector('div[role="main"]');

    if (generalFeed) {
        for (let gStep = 0; gStep < 10; gStep++) {
            generalFeed.scrollTop += 900;
            await sleep(700);

            generalFeed.querySelectorAll('img').forEach(img => {
                if (img.src && img.src.includes('googleusercontent.com') && img.width > 50 && img.height > 50) {
                    if (!collectedMenuSet.has(img.src)) {
                        collectedGeneralSet.add(img.src);
                    }
                }
            });
            generalFeed.querySelectorAll('div[style*="googleusercontent.com"], a[style*="googleusercontent.com"]').forEach(div => {
                const m = (div.style.backgroundImage || '').match(/url\\(["']?(https:\\/\\/[^"'\\)]+)["']?\\)/);
                if (m && !collectedMenuSet.has(m[1])) {
                    collectedGeneralSet.add(m[1]);
                }
            });

            if (collectedGeneralSet.size >= 25) break;
        }
    }

    if (window.logDebug) {
        await window.logDebug(`[General] Da thu thap: ${collectedGeneralSet.size} anh.`);
    }

    // Module 5: Trả dữ liệu về Python
    if (window.saveCrawlData) {
        await window.saveCrawlData({
            vendor_name: vendorName,
            menu_urls: Array.from(collectedMenuSet),
            general_urls: Array.from(collectedGeneralSet)
        });
    }

    return {
        vendor_name: vendorName,
        menu_count: collectedMenuSet.size,
        general_count: collectedGeneralSet.size
    };
    """

    run_cfg = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        js_code=js_code if "google.com/maps" in TARGET_URL else None,
        wait_for="css:img",
        delay_before_return_html=2.0
    )

    crawl_payload = {}
    async with AsyncWebCrawler(config=browser_cfg) as crawler:
        async def after_goto_hook(page, context, **kwargs):
            async def save_data(data):
                nonlocal crawl_payload
                crawl_payload = data
                print(f"[Data] Đã nhận dữ liệu từ quán: {data.get('vendor_name')}")
                print(f"  Ảnh thực đơn Menu: {len(data.get('menu_urls', []))} ảnh")
                print(f"  Ảnh chung (General): {len(data.get('general_urls', []))} ảnh")

            async def log_debug(msg):
                print(f"  [Debug] {msg}")

            async def move_mouse(x, y):
                await page.mouse.move(x, y)

            async def wheel_scroll(dx, dy):
                await page.mouse.wheel(dx, dy)

            await page.expose_function("moveMouse", move_mouse)
            await page.expose_function("wheelScroll", wheel_scroll)
            await page.expose_function("logDebug", log_debug)
            await page.expose_function("saveCrawlData", save_data)

        crawler.crawler_strategy.set_hook("after_goto", after_goto_hook)

        result = await crawler.arun(url=TARGET_URL, config=run_cfg)

        if not result.success:
            print(f"[Lỗi] Cào trang thất bại: {result.error_message}")
            return

        raw_menu = crawl_payload.get("menu_urls", [])
        raw_general = crawl_payload.get("general_urls", [])
        vendor_name = crawl_payload.get("vendor_name", "Restaurant")

        menu_urls = clean_image_list(raw_menu)
        general_urls = clean_image_list(raw_general)[:MAX_GENERAL_IMAGES]

        clean_vendor_name = re.sub(r'[\\/*?:"<>|]', "", vendor_name).strip()
        vendor_dir = os.path.join(SAVE_DIR, clean_vendor_name)
        menu_dir = os.path.join(vendor_dir, "menu")
        general_dir = os.path.join(vendor_dir, "general")

        os.makedirs(menu_dir, exist_ok=True)
        os.makedirs(general_dir, exist_ok=True)

        for d in [menu_dir, general_dir]:
            for old_file in os.listdir(d):
                try:
                    os.remove(os.path.join(d, old_file))
                except Exception:
                    pass

        print(f"\nKET QUA QUET ANH [{clean_vendor_name.upper()}]:")
        print(f"  Thư mục lưu: {os.path.abspath(vendor_dir)}")
        print(f"  Số lượng ảnh Menu: {len(menu_urls)} ảnh")
        print(f"  Số lượng ảnh Chung: {len(general_urls)} ảnh")

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        menu_logs = []
        general_logs = []

        async with httpx.AsyncClient(headers=headers) as http_client:
            if menu_urls:
                print(f"\n[1/2] Đang lưu ảnh Menu vào: {menu_dir}")
                for idx, img_url in enumerate(menu_urls, 1):
                    file_name = f"menu_page_{idx:02d}.jpg"
                    save_path = os.path.join(menu_dir, file_name)
                    if await download_image(http_client, img_url, save_path):
                        print(f"  [Menu {idx:02d}/{len(menu_urls):02d}] Đã lưu: {file_name}")
                        menu_logs.append({"file_name": file_name, "url": img_url})

            if general_urls:
                print(f"\n[2/2] Đang lưu ảnh Chung vào: {general_dir}")
                for idx, img_url in enumerate(general_urls, 1):
                    file_name = f"general_{idx:02d}.jpg"
                    save_path = os.path.join(general_dir, file_name)
                    if await download_image(http_client, img_url, save_path):
                        print(f"  [General {idx:02d}/{len(general_urls):02d}] Đã lưu: {file_name}")
                        general_logs.append({"file_name": file_name, "url": img_url})

        menu_json_path = os.path.join(menu_dir, "menu_images_info.json")
        with open(menu_json_path, "w", encoding="utf-8") as f:
            json.dump(menu_logs, f, ensure_ascii=False, indent=2)

        general_json_path = os.path.join(general_dir, "general_images_info.json")
        with open(general_json_path, "w", encoding="utf-8") as f:
            json.dump(general_logs, f, ensure_ascii=False, indent=2)

        summary_path = os.path.join(vendor_dir, "vendor_info.json")
        with open(summary_path, "w", encoding="utf-8") as f:
            json.dump({
                "vendor_name": vendor_name,
                "target_url": TARGET_URL,
                "total_menu_images": len(menu_logs),
                "total_general_images": len(general_logs),
                "resolution": "s0 (Original full uncropped)"
            }, f, ensure_ascii=False, indent=2)

        print(f"\nHOAN TAT.")
        print(f"  Thư mục nhà cung cấp: {os.path.abspath(vendor_dir)}")
        print(f"    |-- menu/ ({len(menu_logs)} ảnh)")
        print(f"    \\-- general/ ({len(general_logs)} ảnh)")


if __name__ == "__main__":
    asyncio.run(main())
