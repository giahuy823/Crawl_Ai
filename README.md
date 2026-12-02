# CRAWL AI - GOOGLE MAPS MENU & GENERAL IMAGES CRAWLER

Tool tự động cào ảnh thực đơn (**Menu**) và ảnh chung (**General**) từ Google Maps bằng Crawl4AI, nâng độ phân giải ảnh gốc không cắt xén (`=s0`), hỗ trợ chạy đơn lẻ hoặc chạy hàng loạt từ file JSON đầu vào với cơ chế giới hạn tốc độ, retry, circuit breaker và resume.

---

## CẤU TRÚC THƯ MỤC DỰ ÁN

```text
Crawl_Ai/
├── crawl_images.py                 # Core crawler Google Maps (chạy lẻ hoặc làm module dùng lại)
├── json_crawler.py                 # Bộ điều phối cào hàng loạt từ danh sách JSON
├── login_account.py                # Script đăng nhập tài khoản Google lần đầu
├── requirements.txt                # Danh sách thư viện Python
├── config/
│   └── crawler_config.json         # Cấu hình tập trung cho json_crawler.py
├── data/
│   ├── input/
│   │   └── vendors.json            # File JSON danh sách vendor đầu vào
│   ├── progress/
│   │   └── crawler_flag.json       # File cờ checkpoint gọn nhẹ phục vụ Resume
│   └── logs/
│       └── crawler.log             # Log chi tiết các phiên chạy
└── output/                         # Thư mục ảnh đầu ra khi chạy json_crawler.py
    └── <Tên_Vendor>/
        ├── vendor_info.json
        ├── menu/
        └── general/
```

---

## HƯỚNG DẪN CÀI ĐẶT TRÊN MÁY MỚI

### 1. Tạo môi trường ảo & cài đặt thư viện
Mở Terminal (PowerShell hoặc CMD) tại thư mục dự án và chạy:

```bash
# Tạo môi trường ảo Python
python -m venv venv

# Kích hoạt môi trường ảo (Windows PowerShell)
.\venv\Scripts\activate

# Cài đặt thư viện
pip install -r requirements.txt

# Cài đặt trình duyệt Chromium tương thích cho Crawl4AI
crawl4ai-setup
```

### 2. Kích hoạt tài khoản Google (Chỉ làm 1 lần đầu trên mỗi máy)
> **Lưu ý:** Cookie đăng nhập Chrome trên Windows được mã hóa theo phần cứng (DPAPI) của từng máy, nên mỗi máy cần đăng nhập 1 lần để tạo session trong `chrome_profile/`.

```bash
python login_account.py
```
- Đăng nhập tài khoản Google trên cửa sổ trình duyệt vừa mở (hoàn tất xác thực 2 bước nếu có).
- Khi thấy avatar tài khoản xuất hiện ở góc trên, quay lại Terminal và nhấn **ENTER**.

---

## CÁCH SỬ DỤNG

### Cách 1: Cào hàng loạt từ JSON (Khuyên dùng)

1. Chuẩn bị file JSON danh sách vendor (mặc định tại `data/input/vendors.json`), mỗi phần tử gồm các trường chính như `stt`, `title`, `url`, `phone`, `address`, `cuisineType`.
2. Chỉnh thông số nếu cần trong `config/crawler_config.json`.
3. Chạy lệnh:

```bash
# Chạy thử với số lượng vendor trong test_mode_limit (mặc định 1 vendor)
python json_crawler.py --test

# Chạy toàn bộ danh sách theo config/crawler_config.json
python json_crawler.py

# Chỉ định file JSON đầu vào / thư mục đầu ra / giới hạn số lượng
python json_crawler.py --input data/input/vendors.json --output output --limit 50

# Chạy lại từ đầu (bỏ qua trạng thái resume cũ)
python json_crawler.py --no-resume

# Chỉ cào Menu hoặc chỉ cào General
python json_crawler.py --no-general
python json_crawler.py --no-menu
```

### Cách 2: Cào 1 URL trực tiếp bằng `crawl_images.py`

Mở `crawl_images.py`, cập nhật `TARGET_URL` và chạy:
```bash
python crawl_images.py
```
*(Ảnh tải theo cách này lưu tại `downloaded_images/<Tên_Vendor>/menu` và `general`).*

---

## CẤU HÌNH TRONG `config/crawler_config.json`

| Khóa cấu hình | Ý nghĩa | Mặc định |
|---|---|---|
| `input_json` | Đường dẫn file JSON đầu vào | `data/input/vendors.json` |
| `output_dir` | Thư mục lưu ảnh đầu ra | `output` |
| `flag_file` | File cờ checkpoint phục vụ Resume (xóa để chạy lại từ đầu) | `data/progress/crawler_flag.json` |
| `log_file` | File log phiên chạy (ghi đè mới ở mỗi lần chạy) | `data/logs/crawler.log` |
| `max_vendors_per_run` | Số vendor tối đa mỗi lần chạy (`0` = không giới hạn) | `0` |
| `test_mode` | Bật/tắt chế độ chạy thử | `false` |
| `test_mode_limit` | Số vendor đầu tiên khi bật `test_mode` | `1` |
| `delay_between_vendors_sec` | Thời gian nghỉ cơ bản giữa các vendor có tải ảnh (giây) | `3.5` |
| `delay_jitter_sec` | Khoảng ngẫu nhiên cộng thêm vào thời gian nghỉ (giây) | `1.5` |
| `empty_vendor_delay_sec` | Thời gian chờ an toàn khi vendor không có ảnh để tránh quét trang dồn dập (giây) | `2.0` |
| `batch_pause_every` | Số vendor xử lý trong phiên trước mỗi lần đóng Chrome nghỉ giải lao (`0` = tắt) | `100` |
| `batch_pause_sec` | Thời gian nghỉ giải lao sau mỗi cụm vendor (giây) | `120.0` |
| `batch_pause_jitter_sec` | Khoảng ngẫu nhiên cộng thêm vào thời gian nghỉ giải lao (giây) | `0.0` |
| `delay_between_images_sec` | Thời gian nghỉ nhẹ sau mỗi lượt tải ảnh (giây) | `0.15` |
| `download_concurrency` | Số luồng tải ảnh đồng thời từ CDN (`asyncio.Semaphore`) | `3` |
| `menu_resolution` | Độ phân giải ảnh Menu từ Google CDN (`s2048` = 2048px nét, không `-p` crop) | `s2048` |
| `general_resolution` | Độ phân giải ảnh General từ Google CDN (`s1600` = nét 2K, không crop) | `s1600` |
| `image_format` | Định dạng ảnh lưu ra ổ đĩa (`webp` hoặc `jpg`) | `webp` |
| `compress_images` | Nén tối ưu ảnh bằng Pillow giữ nguyên 100% kích thước pixel và hướng xoay EXIF | `true` |
| `menu_jpeg_quality` | Chất lượng nén ảnh Menu (1–95) | `85` |
| `general_jpeg_quality` | Chất lượng nén ảnh General (1–95) | `82` |
| `max_retries` | Số lần thử lại tối đa khi gặp lỗi tạm thời | `3` |
| `backoff_base_sec` | Thời gian chờ cơ sở cho Exponential Backoff (giây) | `5.0` |
| `page_timeout_ms` | Timeout tải trang Google Maps (ms) | `60000` |
| `download_timeout_sec` | Timeout tải từng ảnh (giây) | `25.0` |
| `enable_menu` | Bật/tắt cào ảnh Menu | `true` |
| `enable_general` | Bật/tắt cào ảnh General | `true` |
| `max_general_images` | Số ảnh General tối đa mỗi vendor | `25` |
| `skip_empty_vendor` | Bỏ qua không tạo thư mục nếu vendor không có ảnh Menu lẫn General (`0` ảnh) | `true` |
| `popup_log` | Tự động bật cửa sổ PowerShell riêng hiển thị chi tiết `crawler.log` theo thời gian thực (`--no-popup` để tắt) | `true` |
| `resume` | Tiếp tục từ vị trí trong file cờ (`crawler_flag.json`) | `true` |
| `consecutive_failure_limit` | Số vendor lỗi liên tiếp tối đa trước khi Circuit Breaker dừng tool | `5` |

---

## CƠ CHẾ AN TOÀN & PHỤC HỒI (RESUME)

- **Rate Limiting & Batch Cooldown**: Tự động nghỉ giữa các vendor (`delay_between_vendors_sec + jitter`), giãn cách tải từng ảnh, và sau mỗi `batch_pause_every` quán sẽ tự đóng trình duyệt Chrome, nghỉ `batch_pause_sec` rồi mở mới lại để giảm tải và xả RAM.
- **Retry & Exponential Backoff**: Chỉ thử lại khi gặp lỗi tạm thời (timeout, lỗi mạng). Không thử lại vô hạn.
- **Circuit Breaker**: Tự động lưu file cờ và dừng phiên chạy nếu phát hiện **CAPTCHA / Unusual Traffic**, **HTTP 429 / 403**, **phiên đăng nhập Google hết hạn**, hoặc lỗi liên tiếp vượt ngưỡng `consecutive_failure_limit`. Tool không tự vượt CAPTCHA; người vận hành kiểm tra nguyên nhân trước khi chạy lại.
- **Resume gọn nhẹ bằng File Cờ (`data/progress/crawler_flag.json`)**: Chỉ lưu con trỏ vị trí hiện tại (`current_index`, `current_stt`) và 2 cờ `current_menu_done` / `current_general_done`. Khi chạy lại sẽ bỏ qua các quán trước vị trí hiện tại và cào tiếp phần còn dở. **Xóa file cờ này (hoặc dùng `--no-resume`) để chạy lại từ đầu.**

---

## CẤU TRÚC KẾT QUẢ TẢI VỀ

```text
output/
└── <Tên_Nhà_Cung_Cấp>/
    ├── vendor_info.json              # Thông tin vendor (tên, url, stt, sđt, địa chỉ, số lượng ảnh)
    ├── menu/                         # Ảnh thực đơn Menu (carousel ngang, =s2048 không bị crop)
    │   ├── menu_page_01.webp
    │   ├── ...
    │   └── menu_images_info.json
    └── general/                      # Ảnh chung của quán
        ├── general_01.webp
        ├── ...
        └── general_images_info.json
```

---

## Acknowledgement & Citation

This project is built using [Crawl4AI](https://github.com/unclecode/crawl4ai):

```bibtex
@software{crawl4ai2024,
  author = {UncleCode},
  title = {Crawl4AI: Open-source LLM Friendly Web Crawler & Scraper},
  year = {2024},
  publisher = {GitHub},
  journal = {GitHub Repository},
  howpublished = {\url{https://github.com/unclecode/crawl4ai}}
}
```

> **UncleCode. (2024).** *Crawl4AI: Open-source LLM Friendly Web Crawler & Scraper* [Computer software]. GitHub. https://github.com/unclecode/crawl4ai
