import argparse
import asyncio
from contextlib import nullcontext
import os
import sys
from playwright.async_api import async_playwright
from multi_worker_control import profile_lock

PROFILE_DIR = os.path.abspath("./chrome_profile")

async def main(profile_dir=PROFILE_DIR):
    os.makedirs(profile_dir, exist_ok=True)
    print("=" * 65)
    print("KÍCH HOẠT TÀI KHOẢN CÀO DỮ LIỆU")
    print(f"Thư mục profile: {profile_dir}")
    print("=" * 65)

    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=profile_dir,
            headless=False,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox"
            ],
            ignore_default_args=["--enable-automation"]
        )

        page = context.pages[0] if context.pages else await context.new_page()
        
        print("\nĐang mở trang đăng nhập Google...")
        await page.goto("https://accounts.google.com/")

        print("\n" + "-" * 60)
        print("BUOC 1: Trên cửa sổ trình duyệt, hãy đăng nhập tài khoản Google.")
        print("BUOC 2: Hoàn tất xác minh 2 bước (nếu có).")
        print("BUOC 3: Khi thấy avatar tài khoản hiện ở góc trên,")
        print("        hãy quay lại terminal này và nhấn phím ENTER.")
        print("-" * 60 + "\n")

        input("Nhấn phím [ENTER] sau khi đã đăng nhập thành công...")

        with open(os.path.join(profile_dir, ".activated"), "w", encoding="utf-8") as f:
            f.write("activated")

        print("\nKÍCH HOẠT THÀNH CÔNG.")
        print("Bây giờ bạn có thể chạy: python crawl_images.py")
        
        await context.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Kích hoạt một Chrome profile.")
    parser.add_argument("--profile-dir", default=None, help="Đường dẫn thư mục profile Chrome.")
    parser.add_argument("--worker", type=int, choices=(1, 2, 3), help="Tự chọn profile cho worker 1, 2 hoặc 3 theo config.")
    parser.add_argument("--config", default=os.path.join(os.path.dirname(__file__), "config", "crawler_config.json"))
    args = parser.parse_args()
    if args.profile_dir:
        target_dir = args.profile_dir
    elif args.worker:
        import json
        profiles_base = os.path.join("data", "multi_worker", "local-profiles")
        if os.path.isfile(args.config):
            try:
                with open(args.config, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                profiles_base = cfg.get("multi_worker_profiles_dir") or profiles_base
            except Exception:
                pass
        if not os.path.isabs(profiles_base):
            profiles_base = os.path.join(os.path.dirname(os.path.abspath(__file__)), profiles_base)
        target_dir = os.path.join(profiles_base, f"chrome_profile_worker_{args.worker:02d}")
    else:
        target_dir = PROFILE_DIR
    profile = os.path.realpath(target_dir)
    os.makedirs(profile, exist_ok=True)
    try:
        with profile_lock(profile):
            asyncio.run(main(profile))
    except BlockingIOError:
        parser.error(f"Profile đang được một tiến trình khác sử dụng: {profile}")
