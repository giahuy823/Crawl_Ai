import argparse
import asyncio
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit
from playwright.async_api import async_playwright
from multi_worker_control import profile_lock

PROFILE_DIR = os.path.abspath("./chrome_profile")


def review_url(root, worker_id, profile):
    manifest = json.loads((root / "manifest.json").read_bytes())
    worker = next((w for w in manifest["workers"] if w["id"] == worker_id), None)
    if not worker or Path(worker["profile"]).resolve() != Path(profile).resolve():
        raise ValueError("Profile không khớp với worker của lô.")
    directory = root / "workers" / f"worker_{worker_id:02}"
    state = json.loads((directory / "state.json").read_bytes())
    review_path = directory / "review.json"
    review = json.loads(review_path.read_bytes()) if review_path.exists() else {}
    index = state.get("review") or (review.get("vendor") or {}).get("index")
    if not index or not 1 <= index <= len(state["rows"]):
        raise ValueError("Worker chưa có vendor chờ xác minh.")
    traffic = json.loads((root / "traffic.json").read_bytes())
    deadline = max(traffic["until"], review.get("until", 0), state.get("blocked_until", 0))
    if deadline > time.time():
        raise ValueError(f"Hãy đợi thêm {int(deadline - time.time()) + 1} giây trước khi mở Maps.")
    url = state["rows"][index - 1]["vendor"]["url"]
    target = urlsplit(url)
    if target.scheme != "https" or target.hostname not in {
        "google.com", "www.google.com", "maps.google.com", "maps.app.goo.gl",
        "google.com.vn", "www.google.com.vn", "maps.google.com.vn", "goo.gl",
    }:
        raise ValueError("Cần URL Google Maps HTTPS hợp lệ để mở xác minh.")
    return url


async def main(profile_dir=PROFILE_DIR, *, notebook=False, review=None):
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

        try:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(review or "https://accounts.google.com/", wait_until="domcontentloaded")
            if review:
                print("Hoàn tất xác minh thủ công trên Google Maps.")
            else:
                print("Đăng nhập Google và hoàn tất xác minh. Đợi đến khi thấy avatar tài khoản.")
            if notebook:
                print("CRAWL_AI_WAIT_FOR_CONFIRMATION", flush=True)
            try:
                input("" if notebook else "Nhấn ENTER sau khi hoàn tất...")
            except EOFError:
                raise SystemExit("Đã hủy thao tác.")
        finally:
            await context.close()

        if not review:
            Path(profile_dir, ".activated").write_text("activated", encoding="utf-8")
            print("KÍCH HOẠT THÀNH CÔNG.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Kích hoạt một Chrome profile.")
    parser.add_argument("--profile-dir", default=None, help="Đường dẫn thư mục profile Chrome.")
    parser.add_argument("--worker", type=int, choices=(1, 2, 3), help="Tự chọn profile cho worker 1, 2 hoặc 3 theo config.")
    parser.add_argument("--config", default=os.path.join(os.path.dirname(__file__), "config", "crawler_config.json"))
    parser.add_argument("--review-dir", type=Path, help="Mở vendor chờ xác minh của --worker trong lô này.")
    parser.add_argument("--notebook", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.review_dir and not args.worker:
        parser.error("--review-dir cần --worker.")
    if args.profile_dir:
        target_dir = args.profile_dir
    elif args.worker:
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
            url = review_url(args.review_dir, args.worker, profile) if args.review_dir else None
            asyncio.run(main(profile, notebook=args.notebook, review=url))
    except (ValueError, FileNotFoundError) as exc:
        parser.error(str(exc))
    except BlockingIOError:
        parser.error(f"Profile đang được một tiến trình khác sử dụng: {profile}")
