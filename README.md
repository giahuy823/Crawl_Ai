# CRAWL AI — Google Maps Menu & General Images Crawler (Mac Edition)

Crawl AI tự động tải ảnh thực đơn (**Menu**) và ảnh chung (**General**) từ Google Maps sang định dạng `.webp`, hỗ trợ chạy **1–3 worker cô lập** có checkpoint riêng, tự động chạy bù khi lỗi mạng/429/503 và hỗ trợ `--resume` trên **macOS**, **Windows** và **Linux**.

---

## 1. Cấu trúc dự án

```text
Crawl_Ai/
├── multi_worker.py              # Điều phối 1–3 worker độc lập (--workers, --from-index, --limit, --resume)
├── multi_worker_control.py      # Khóa tiến trình (fcntl / msvcrt), atomic_json, điều phối rate-limit 429/503
├── durable_crawler.py           # Vòng lặp bền vững cho từng worker (checkpoint, retry, hàng đợi chạy bù)
├── json_crawler.py              # Đọc/kiểm tra vendors.json, ghi log, điều phối tải ảnh
├── crawl_images.py              # Logic cào Google Maps (Menu & General), tải ảnh, xuất vendor_info.json
├── login_account.py             # Đăng nhập tài khoản Google và kích hoạt profile Chrome cho từng worker
├── setup-macs.command           # Script cài đặt tự động cho macOS
├── setup_windows.bat            # Script cài đặt tự động cho Windows
├── scripts/
│   ├── setup_linux.sh           # Script cài đặt tự động cho Linux
│   └── export_output.sh         # Đóng gói kết quả (.tar.gz) trên Linux/macOS
├── config/
│   └── crawler_config.json      # Cấu hình chung (input_json, run_dir, profiles_dir, giới hạn ảnh, độ trễ)
├── data/
│   ├── input/vendors.json       # Danh sách nhà hàng đầu vào
│   └── multi_worker/            # Dữ liệu các phiên chạy & Chrome profile (không đẩy lên Git)
└── requirements.txt             # Danh sách thư viện Python
```

---

## 2. Cài đặt trên macOS

### Yêu cầu
- **macOS** (Apple Silicon M1/M2/M3/M4 hoặc Intel)
- **Python 3.11 – 3.13** *(nếu máy chưa có hoặc đang dùng Python 3.14/3.15, `setup-macs.command` sẽ tự tải Python 3.12 qua `uv` trong thư mục user, không cần `sudo`)*
- **Git** và kết nối Internet

### Bước 1: Tải code nhánh `Huy-MacEdition`
```bash
git clone --branch Huy-MacEdition https://github.com/giahuy823/Crawl_Ai.git
cd Crawl_Ai
```

### Bước 2: Chạy script cài đặt tự động
Lần đầu tiên trong Terminal, cấp quyền chạy rồi thực thi `setup-macs.command`:
```bash
chmod +x setup-macs.command
./setup-macs.command
```
*(Từ các lần sau có thể bấm đúp trực tiếp `setup-macs.command` trong Finder. Nếu macOS báo Gatekeeper chặn file tải về, bấm chuột phải → **Open** hoặc chạy `xattr -d com.apple.quarantine setup-macs.command`.)*

Script sẽ tự động:
1. Tìm Python `3.11–3.13` (hoặc tự tải Python 3.12 qua `uv` không cần mật khẩu) và tạo môi trường ảo `venv/`.
2. Cài đặt thư viện trong `requirements.txt`.
3. Cài đặt trình duyệt Chromium của Playwright và chạy `crawl4ai-setup`.
4. Kiểm tra cú pháp Python, đọc thử `config/crawler_config.json` + `data/input/vendors.json` và chạy bộ unit test.

---

## 3. Đăng nhập Chrome Profile cho từng Worker

Mỗi worker cần một Chrome profile riêng để giữ phiên Google Maps ổn định:

```bash
./venv/bin/python login_account.py --worker 1
./venv/bin/python login_account.py --worker 2
```

- Khi cửa sổ Chromium mở lên, đăng nhập tài khoản Google (hoàn tất 2FA nếu có).
- Quay lại Terminal và nhấn **Enter** để lưu cờ `.activated`.
- Profile mặc định được lưu tại `data/multi_worker/local-profiles/chrome_profile_worker_01` và `02` (chỉ cần đăng nhập 1 lần và tái sử dụng cho các lô sau).

---

## 4. Hướng dẫn chạy Multi-Worker trên macOS

### Chạy một lô mới (ví dụ 1.000 quán đầu)
```bash
./venv/bin/python multi_worker.py --run-dir data/multi_worker/Lo1 --workers 2 --from-index 1 --limit 1000
```

### Chạy lô nối tiếp (ví dụ từ quán #1001 đến #2000)
```bash
./venv/bin/python multi_worker.py --run-dir data/multi_worker/Lo2 --workers 2 --from-index 1001 --limit 1000
```

- `--from-index`: vị trí bắt đầu trong `vendors.json` (đếm từ `1`).
- `--limit`: số bản ghi lấy từ vị trí `--from-index` (tính cả bản ghi `invalid` nếu có; bản ghi thiếu `stt`/`title`/`url` sẽ tự động được bỏ qua và ghi `[SKIP_INVALID]`).
- Nếu không truyền `--run-dir`, chương trình dùng thư mục mặc định `multi_worker_run_dir` trong `config/crawler_config.json` (`data/multi_worker/active`).

### Theo dõi, dừng và chạy tiếp (`--resume`)
Mở một cửa sổ Terminal khác tại thư mục `Crawl_Ai`:

```bash
# Xem tiến độ chi tiết (JSON)
./venv/bin/python multi_worker.py --run-dir data/multi_worker/Lo1 --status

# Dừng an toàn (lưu toàn bộ checkpoint hiện tại)
./venv/bin/python multi_worker.py --run-dir data/multi_worker/Lo1 --stop

# Chạy tiếp từ checkpoint (KHÔNG truyền lại --from-index hay --limit)
./venv/bin/python multi_worker.py --run-dir data/multi_worker/Lo1 --resume
```

Nếu phiên tạm dừng ở trạng thái `review` (Google yêu cầu xác minh/CAPTCHA):
1. Mở lại profile của worker bị `review` bằng `login_account.py --worker <1|2>` để xác minh thủ công.
2. Chạy tiếp với cờ xác nhận:
   ```bash
   ./venv/bin/python multi_worker.py --run-dir data/multi_worker/Lo1 --resume --acknowledge-review
   ```

---

## 5. Cấu trúc thư mục kết quả (`merged/`)

Ảnh tải xong được lưu trực tiếp vào `<run-dir>/merged/` theo tên `<stt> - <Tên nhà hàng>` (giữ nguyên `stt` dạng chuỗi như `121`, `121.1`):

```text
data/multi_worker/Lo1/merged/
├── 1 - Nhà Hàng Hải Sản Trung Hà/
│   ├── vendor_info.json
│   ├── menu/
│   │   ├── menu_images_info.json
│   │   └── menu_page_01.webp
│   └── general/
│       ├── general_images_info.json
│       └── general_01.webp
└── 121.1 - Nhà hàng B/
    └── ...
```

- Quán hợp lệ nhưng hoàn tất với `0` ảnh sẽ tự động được bỏ qua (không tạo thư mục trong `merged/`).
- Quán lỗi tạm thời (`incomplete_page` tối đa **3 lượt**, lỗi mạng/timeout/`429`/`503` tối đa **4 lượt**) được tự động đưa vào hàng đợi chạy bù.
- Khi toàn bộ lô hoàn tất, hệ thống tự chạy bước `[Xác minh]` đối chiếu toàn bộ ảnh/JSON và tạo `merged-checksums.json`.

---

## 6. Ghi chú cho Windows & Linux

- **Windows:** chạy `.\setup_windows.bat` để cài đặt, và thay `./venv/bin/python` bằng `.\venv\Scripts\python.exe` trong các lệnh trên.
- **Linux:** chạy `bash scripts/setup_linux.sh` để cài đặt (tạo `.venv/`), chạy với `./.venv/bin/python`, và đóng gói kết quả bằng `bash scripts/export_output.sh <run-dir>`.
