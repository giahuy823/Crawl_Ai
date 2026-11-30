import os
import asyncio
from playwright.async_api import async_playwright

PROFILE_DIR = os.path.abspath("./chrome_profile")
FLAG_FILE = os.path.join(PROFILE_DIR, ".activated")

async def main():
    os.makedirs(PROFILE_DIR, exist_ok=True)
    print("=" * 65)
    print("KÍCH HOẠT TÀI KHOẢN CÀO DỮ LIỆU")
    print(f"Thư mục profile: {PROFILE_DIR}")
    print("=" * 65)

    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=PROFILE_DIR,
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

        with open(FLAG_FILE, "w", encoding="utf-8") as f:
            f.write("activated")

        print("\nKÍCH HOẠT THÀNH CÔNG.")
        print("Bây giờ bạn có thể chạy: python crawl_images.py")
        
        await context.close()

if __name__ == "__main__":
    asyncio.run(main())
