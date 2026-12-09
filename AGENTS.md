# Crawl_Ai — Codex Cloud (Linux) Guide

## 1. Cấu trúc project
- `multi_worker.py`: Điều phối 1–3 worker cô lập (`--workers`, `--from-index`, `--limit`, `--run-dir`, `--status`, `--stop`, `--resume`, `--merge`, `--acknowledge-review`).
- `multi_worker_control.py`: Khóa tiến trình (`fcntl.flock` trên Linux / `msvcrt` trên Windows), `atomic_json()`, điều phối `Traffic` (rate-limit, cooldown 429/503, probe).
- `durable_crawler.py`: Vòng lặp cào bền vững cho từng worker (`Ledger`, `state.json`, `state.flags/`, `checkpoint.json`, retry 4 lượt / 3 lượt `incomplete_page`, hàng đợi chạy bù).
- `json_crawler.py`: Đọc/kiểm tra `vendors.json`, logger (`CrawlLogger`), gọi `crawl_single_vendor`.
- `crawl_images.py`: Logic cào Google Maps (Menu & General), tải ảnh, nén `.webp`, xuất `vendor_info.json`.
- `login_account.py`: Kích hoạt profile Chrome thủ công (`.activated`).
- `config/crawler_config.json`: Cấu hình chung (`input_json`, `multi_worker_run_dir`, `multi_worker_profiles_dir`, giới hạn ảnh, độ trễ).
- `data/input/vendors.json`: Danh sách nhà hàng đầu vào.
- `scripts/setup_linux.sh`: Cài đặt môi trường `.venv`, Playwright Chromium và kiểm tra hệ thống trên Linux.
- `scripts/export_output.sh`: Đóng gói `merged/` + `manifest.json` + `merged-checksums.json` thành `.tar.gz` trong `exports/` để tải về local.

## 2. Cài đặt & kiểm tra trên Linux
```bash
bash scripts/setup_linux.sh
```
Kiểm tra nhanh unit test (không chạy cào thật):
```bash
.venv/bin/python -m unittest tests.test_durable_crawler tests.test_multi_worker
```

## 3. Lệnh chạy Multi-Worker (Linux)
- Khởi tạo lô mới từ vị trí bất kỳ (`1`-based):
  ```bash
  .venv/bin/python multi_worker.py --workers 2 --run-dir data/multi_worker/batch_01 --from-index 101 --limit 100
  ```
- Theo dõi tiến độ:
  ```bash
  .venv/bin/python multi_worker.py --run-dir data/multi_worker/batch_01 --status
  ```
- Dừng an toàn / chạy tiếp từ checkpoint (không truyền `--from-index` khi `--resume`):
  ```bash
  .venv/bin/python multi_worker.py --run-dir data/multi_worker/batch_01 --stop
  .venv/bin/python multi_worker.py --run-dir data/multi_worker/batch_01 --resume
  ```
- Sau khi xác minh CAPTCHA/review thủ công:
  ```bash
  .venv/bin/python multi_worker.py --run-dir data/multi_worker/batch_01 --resume --acknowledge-review
  ```
- Đóng gói kết quả để tải về trước khi kết thúc phiên Cloud:
  ```bash
  bash scripts/export_output.sh data/multi_worker/batch_01
  ```

## 4. Nguyên tắc bắt buộc (KHÔNG tự ý thay đổi)
- **Không** sửa logic cào Google Maps, phân loại Menu/General, chuẩn hóa URL ảnh hoặc `crawl_images.py` nếu không được yêu cầu rõ ràng.
- **Không** thay đổi cơ chế retry (`MAX_VENDOR_TRIES`, `GALLERY_UNAVAILABLE_MAX_TRIES`, hàng đợi chạy bù, cooldown 429/503) và cấu trúc checkpoint (`state.json`, `checkpoint.json`, `state.flags/`, `manifest.json`).
- **Không** xóa dữ liệu phiên đang chạy hoặc tự reset checkpoint.
- **Không** đưa Chrome profile, cookie, mật khẩu, `.env`, `data/multi_worker/`, `output/`, `exports/` hoặc log vào Git.
- **Không** tự động hóa đăng nhập Google hoặc chạy cào hàng loạt để kiểm thử.
