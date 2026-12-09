# CRAWL AI - GOOGLE MAPS MENU & GENERAL IMAGES CRAWLER

Crawl AI tải ảnh thực đơn (**Menu**) và ảnh chung (**General**) từ Google Maps. Có thể tải ảnh một quán hoặc chạy theo danh sách JSON. Ảnh General được lấy từ thư viện mang tên quán đang xử lý, với giới hạn mặc định 35 ảnh mỗi quán khi chạy theo cấu hình dự án.

---

## CẤU TRÚC THƯ MỤC DỰ ÁN

```text
Crawl_Ai/
├── crawl_images.py                 # Core crawler Google Maps (chạy lẻ hoặc làm module dùng lại)
├── json_crawler.py                 # Bộ điều phối cào hàng loạt từ danh sách JSON
├── durable_crawler.py              # Chạy dài, lưu hàng chờ chạy bù (Linux/WSL)
├── multi_worker.py                 # Điều phối 1–3 worker có profile và checkpoint riêng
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

### 1. Tải dự án và cài đặt

Cần Python **3.11 trở lên**, Git và kết nối Internet. Máy cần mở được cửa sổ Chromium để đăng nhập Google lần đầu. Các lệnh cài đặt bên dưới lấy nhánh `feat/crawl-multi-worker`. Nếu đã có dự án, chạy `git fetch origin` rồi dùng `git switch feat/crawl-multi-worker` trước khi tạo môi trường Python. Nếu lần đầu lấy nhánh và Git chưa tự chọn được nhánh từ xa, dùng `git switch --track origin/feat/crawl-multi-worker`.

**Windows PowerShell**

```powershell
git clone --branch feat/crawl-multi-worker https://github.com/giahuy823/Crawl_Ai.git
Set-Location Crawl_Ai
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\crawl4ai-setup.exe
```

**Linux, macOS hoặc WSL có giao diện đồ họa**

```bash
git clone --branch feat/crawl-multi-worker https://github.com/giahuy823/Crawl_Ai.git
cd Crawl_Ai
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/crawl4ai-setup
```

### 2. Đăng nhập Google

Bước này dùng cho luồng cào thông thường. Với multi-worker, xem mục [chạy multi-worker](#chạy-multi-worker-trên-linux-hoặc-wsl-2) để tạo profile cho từng worker.

Trên Windows, chạy `.\.venv\Scripts\python.exe login_account.py`. Trên Linux, macOS hoặc WSL, chạy `./.venv/bin/python login_account.py`.

Đăng nhập trong Chromium vừa mở, hoàn tất xác minh nếu Google yêu cầu, rồi quay lại terminal nhấn **Enter**. Script lưu phiên đăng nhập trong `chrome_profile/` và tạo cờ `chrome_profile/.activated`. Thực hiện bước này trên từng máy hoặc khi Google yêu cầu đăng nhập lại.

---

## CÁCH SỬ DỤNG

### Cào hàng loạt từ JSON

Mặc định crawler đọc `data/input/vendors.json`. Tệp mẫu trong repo có 1.000 vendor. Để dùng danh sách khác, lưu tệp JSON dạng mảng và truyền đường dẫn bằng `--input`. Mỗi phần tử cần có `title` và `url` Google Maps. Có thể thêm `stt`, `phone`, `address` và `cuisineType` để lưu vào thông tin quán.

```json
[
  {
    "stt": "1",
    "title": "Tên nhà hàng",
    "url": "https://www.google.com/maps/place/Ten+Nha+Hang/"
  }
]
```

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe json_crawler.py
```

**Linux, macOS hoặc WSL**

```bash
./.venv/bin/python json_crawler.py
```

Ảnh lưu trong `output/`, log lưu tại `data/logs/crawler.log`. Có thể thay đổi tùy chọn trong `config/crawler_config.json`. Các ví dụ dưới đây dùng Python của môi trường ảo. Trên Windows, thay `./.venv/bin/python` bằng `.\.venv\Scripts\python.exe`.

```bash
# Chạy thử trên bản cài mới, mặc định giới hạn một quán
./.venv/bin/python json_crawler.py --test

# Chạy danh sách riêng theo cấu hình riêng
./.venv/bin/python json_crawler.py --config config/mon-an.json --input data/input/mon-an.json

# Chỉ tải Menu hoặc chỉ tải General
./.venv/bin/python json_crawler.py --no-general
./.venv/bin/python json_crawler.py --no-menu
```

`--test` dùng cờ của cấu hình đang chọn và giới hạn theo `test_mode_limit`. Tùy chọn `--limit 50` giới hạn phạm vi ở **50 vendor hợp lệ đầu tiên**. Khi đổi danh sách, tạo bản sao của tệp cấu hình rồi dùng đường dẫn `flag_file` riêng để mỗi danh sách có tiến độ riêng.

### Cào một URL bằng `crawl_images.py`

Mở `crawl_images.py`, cập nhật `TARGET_URL` thành URL Google Maps của quán rồi chạy:
```bash
./.venv/bin/python crawl_images.py
```
*(Ảnh tải theo cách này lưu tại `downloaded_images/<Tên_Vendor>/menu` và `general`).*

---

## CẤU HÌNH TRONG `config/crawler_config.json`

| Khóa cấu hình | Ý nghĩa | Mặc định |
|---|---|---|
| `input_json` | Đường dẫn file JSON đầu vào | `data/input/vendors.json` |
| `output_dir` | Thư mục lưu ảnh đầu ra | `output` |
| `flag_file` | Tệp lưu vị trí và các nhóm ảnh đã hoàn thành của quán hiện tại | `data/progress/crawler_flag.json` |
| `log_file` | Tệp nhật ký, nối thêm nội dung qua các lần chạy | `data/logs/crawler.log` |
| `max_vendors_per_run` | Giới hạn phạm vi từ đầu danh sách hợp lệ (`0` = toàn bộ) | `0` |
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
| `retry_jitter_sec` | Số giây ngẫu nhiên cộng thêm vào mỗi khoảng chờ thử lại | `1.0` |
| `page_timeout_ms` | Timeout tải trang Google Maps (ms) | `60000` |
| `download_timeout_sec` | Timeout tải từng ảnh (giây) | `25.0` |
| `enable_menu` | Bật/tắt cào ảnh Menu | `true` |
| `enable_general` | Bật/tắt cào ảnh General | `true` |
| `max_general_images` | Số ảnh General tối đa mỗi vendor | `35` |
| `skip_empty_vendor` | Bỏ qua không tạo thư mục nếu vendor không có ảnh Menu lẫn General (`0` ảnh) | `true` |
| `popup_log` | Tự động bật cửa sổ PowerShell riêng hiển thị chi tiết `crawler.log` theo thời gian thực (`--no-popup` để tắt) | `true` |
| `resume` | Tiếp tục từ vị trí trong file cờ (`crawler_flag.json`) | `true` |
| `consecutive_failure_limit` | Số vendor lỗi liên tiếp trước khi crawler đóng Chrome để nghỉ | `5` |
| `consecutive_failure_cooldown_sec` | Số giây nghỉ trước khi mở lại Chrome và tiếp tục | `300` |

---

## CỜ TIẾN ĐỘ VÀ CỜ CHẠY BÙ

### Tiếp tục sau khi dừng

`json_crawler.py` ghi cờ chính vào `data/progress/crawler_flag.json`. `current_index` là **vị trí trong danh sách hợp lệ**, tính từ 1. `current_stt` là STT ghi trong tệp JSON. Hai cờ `current_menu_done` và `current_general_done` ghi nhóm ảnh nào đã xong ở quán hiện tại.

Khi cần dừng, nhấn **Ctrl+C**. Để tiếp tục, chạy lại cùng lệnh, dùng cùng thứ tự vendor, thư mục ảnh và `flag_file`, với `resume: true`. Nếu muốn chạy lại từ đầu mà vẫn giữ mốc cũ, dùng một đường dẫn `flag_file` mới trong bản sao cấu hình.

### Khi nào xuất hiện cờ chạy bù

- Với lỗi tạm thời như tải trang chưa hoàn chỉnh, crawler mặc định có **1 lượt đầu và 3 lượt thử lại**. Ba khoảng nghỉ lần lượt khoảng **5–6, 10–11 và 20–21 giây**. Nếu Google yêu cầu chờ lâu hơn qua `Retry-After`, crawler dùng mốc đó.
- Khi **5 quán liên tiếp** vẫn thất bại, crawler tạo cờ `data/progress/crawler_flag-retry-from-<vị trí>.json` trỏ tới quán **đầu chuỗi lỗi**. Nếu trùng tên, tệp mới có thêm hậu tố. Crawler đóng Chromium, nghỉ theo cấu hình và tiếp tục lượt chạy chính.
- Danh sách từng quán lỗi và lý do nằm trong `data/logs/failed_vendors.jsonl`. CAPTCHA, yêu cầu xác minh hoặc HTTP 403 khiến phiên dừng để người dùng kiểm tra. Crawler giữ tiến độ đã ghi cho phiên tiếp theo.

### Dùng cờ chạy bù trên máy cá nhân

1. Mở `data/progress/` và chọn tệp `crawler_flag-retry-from-*.json` cần chạy. Ví dụ, tệp `crawler_flag-retry-from-83.json` bắt đầu ở vị trí 83.
2. Sao chép `config/crawler_config.json` thành `config/crawler_config_retry.json`. Trong bản sao, đặt `flag_file` thành đường dẫn tới cờ bù đã chọn và giữ `resume: true`. Giữ cùng danh sách vendor theo thứ tự cũ và cùng `output_dir`.
3. Chạy lệnh dưới đây. Tiến độ mới được ghi vào cờ bù đang chọn, nên cờ chính vẫn dùng được để tiếp tục phiên trước.

```powershell
.\.venv\Scripts\python.exe json_crawler.py --config config/crawler_config_retry.json
```

Crawler chạy từ vị trí trong cờ tới cuối phạm vi. Ví dụ, nếu cờ bắt đầu ở vị trí 83 và chỉ cần xem lại 5 dòng tiếp theo tính cả dòng 83, thêm `--limit 87`. Nếu chỉ muốn chạy các quán thực sự lỗi, tạo danh sách JSON riêng theo `failed_vendors.jsonl` và dùng một `flag_file` mới bắt đầu ở vị trí 1.

---

## PHIÊN DÀI VÀ CHẠY BÙ TỰ ĐỘNG TRÊN LINUX HOẶC WSL

`durable_crawler.py` dùng cơ chế khóa tệp của Linux và có thể chạy trong WSL. Để bắt đầu phiên dài trên máy cá nhân, hoàn tất bước đăng nhập trong cùng môi trường. Sao chép cấu hình thành `config/crawler_config_durable.json`, đặt `flag_file` thành một đường dẫn mới như `data/progress/durable_local_flag.json`, giữ `resume: true` và `test_mode: false`.

```bash
./.venv/bin/python durable_crawler.py \
  --config config/crawler_config_durable.json \
  --state data/progress/durable_local.json \
  --target 1000 --from-index 1 --through 1000 --supervise
```

Ví dụ trên cần ít nhất 1.000 vendor hợp lệ. Với danh sách ngắn hơn, giảm `--target` và `--through` theo số vendor hợp lệ. `--target` đặt phạm vi quản lý của tệp trạng thái. `--from-index` và `--through` chọn các vị trí xử lý trong lần chạy.

- Sau một vòng vẫn gặp lỗi tạm thời, quán được đưa vào hàng `retry` và tự chạy bù khi đến giờ. Tệp `--state` lưu trạng thái từng quán và thời điểm được thử tiếp. Cờ theo quán nằm trong thư mục cùng tên với đuôi `.flags`. Ví dụ, `durable_local.json` đi cùng thư mục `durable_local.flags/`.
- Khi quán đã vào hàng chạy bù, crawler chờ ít nhất **10 phút** trước lượt còn lại trong nhóm 1–6, và **15 phút** trước lượt 7–10. Thời gian nghỉ ngắn trong vòng cào đầu dùng cấu hình `max_retries` và `backoff_base_sec`. Khi 429 hoặc 503 kéo dài, crawler lưu mốc nghỉ của gateway và chỉ thử lại quán đang dùng để kiểm tra kết nối. Nếu `Retry-After` dài hơn, crawler chờ theo yêu cầu máy chủ.
- Crawler thử tối đa **10 lượt cho một quán**, tính cả lượt đầu. Đến giới hạn, tệp trạng thái ghi `retry_limit_reached: true`. Quán có ảnh đã lưu được chốt `done`. Quán có 0 ảnh đã lưu được chốt `empty`. Có thể đọc `reason` để biết lỗi cuối của quán.
- Chạy lại cùng lệnh để tiếp tục phiên. Giữ cùng danh sách vendor, cấu hình ảnh, đường dẫn đầu ra và tệp trạng thái. Nếu cần thử lại một quán còn trong hàng chờ, đặt cả `--from-index` và `--through` bằng vị trí quán trong danh sách, rồi giữ nguyên `--target` và `--state`.
- `--supervise` tự mở lại tiến trình sau một số lỗi trong khi máy vẫn hoạt động. Khi crawler báo cần xác minh Google, hoàn tất xác minh rồi khởi động trực tiếp với `--resume-after-review`. Với một phiên Cloud đã có tiến độ, dùng đúng `--profile-dir` và `--lock-file` của phiên. Nếu khởi tạo từ cờ chính có tiến độ, dùng `--history` để nhập các tệp lịch sử đã xác thực.

---

## Chạy multi-worker trên Linux hoặc WSL 2

`multi_worker.py` hỗ trợ 1–3 worker trên Linux. Trên Windows, dùng Ubuntu trong **WSL 2 có WSLg** để mở cửa sổ Chromium. Nếu chưa có WSL, mở PowerShell với quyền quản trị và chạy `wsl --install -d Ubuntu`, rồi mở Ubuntu sau khi cài xong. Chạy toàn bộ lệnh multi-worker trong terminal Ubuntu, kể cả lệnh cài Python và đăng nhập. Có thể dùng PowerShell với `json_crawler.py` nếu chỉ cần chạy luồng thông thường.

### 1. Kiểm tra môi trường

Thực hiện phần cài đặt Linux trên nhánh `feat/crawl-multi-worker`. Nếu dùng Ubuntu hoặc Debian và máy chưa có Python, Git hoặc gói tạo môi trường ảo, cài trước bằng `sudo apt install git python3 python3-venv`. Trong WSL, đặt repo trong hệ thống tệp Linux, ví dụ `~/Crawl_Ai`.

Mở terminal ở thư mục repo và kiểm tra chương trình nhận lệnh. Trên Ubuntu hoặc Debian, nếu Chromium báo thiếu thư viện hệ thống, có thể chạy `./.venv/bin/python -m playwright install --with-deps chromium`.

```bash
./.venv/bin/python --version
./.venv/bin/python multi_worker.py --help
```

### 2. Chọn danh sách và đăng nhập hai profile

Chỉ cần **một tệp JSON nguồn** theo định dạng ở mục [cào hàng loạt từ JSON](#cào-hàng-loạt-từ-json). Ví dụ dưới đây dùng danh sách mẫu trong repo và chỉ lấy 10 dòng hợp lệ đầu tiên. Có thể đổi `INPUT` sang tệp của bạn. Supervisor loại trùng theo định danh địa điểm hoặc URL chuẩn hóa rồi chia các quán theo thứ tự thành những nhóm gần bằng nhau. Với 10 địa điểm duy nhất, hai worker nhận 5 và 5.

```bash
INPUT="$PWD/data/input/vendors.json"
RUN_DIR="$PWD/data/multi_worker/pilot-2"
PROFILES="$PWD/data/multi_worker/local-profiles"

./.venv/bin/python login_account.py --profile-dir "$PROFILES/chrome_profile_worker_01"
./.venv/bin/python login_account.py --profile-dir "$PROFILES/chrome_profile_worker_02"
```

Với mỗi lệnh, đăng nhập Google trong Chromium vừa mở và hoàn tất xác minh nếu có. Kiểm tra avatar tài khoản đã xuất hiện, quay lại terminal nhấn **Enter** và đợi script đóng Chromium. `.activated` ghi nhận lần kích hoạt, còn phiên đăng nhập có thể hết hạn. Mỗi worker dùng một thư mục profile riêng. Chạy lại lệnh đăng nhập cho profile cần xác minh sau khi worker đã thoát và nhả khóa.

### 3. Chạy thử và xem đầu ra

```bash
./.venv/bin/python multi_worker.py \
  --run-dir "$RUN_DIR" \
  --profiles-dir "$PROFILES" \
  --input "$INPUT" \
  --workers 2 \
  --limit 10
```

`--limit` tính trên số dòng hợp lệ **trước khi loại trùng**. Cần ít nhất một địa điểm duy nhất cho mỗi worker. Mặc định dùng `config/crawler_config.json`. Có thể chỉ định tệp khác bằng `--config` khi tạo phiên. Mỗi worker có bản cấu hình riêng, được supervisor gắn đường dẫn input, output, cờ và log của worker.

| Đường dẫn bên trong `RUN_DIR` | Nội dung |
| --- | --- |
| `assignments/worker_01.json`, `assignments/worker_02.json` | Phân công gồm STT, vị trí nguồn, vị trí riêng và tên thư mục đích của từng quán trong phiên 2 worker mới |
| `workers/worker_01/vendors.json`, `workers/worker_02/vendors.json` | Danh sách mỗi worker thực sự đọc |
| `workers/worker_0N/checkpoint.json` | Cờ tiến độ chung của worker |
| `workers/worker_0N/state.flags/vendor-<vị trí>.json` | Cờ chi tiết của từng quán theo vị trí riêng |
| `workers/worker_0N/state.json` | Kết quả từng quán và hàng chạy bù, với `status: retry` và `eligible_at` là thời điểm sớm nhất có thể thử lại |
| `workers/worker_0N/logs/` | Nhật ký riêng của từng worker |
| `manifest.json`, `traffic.json` | Cấu hình phiên, trạng thái worker, cooldown chung và yêu cầu xác minh |
| `merged/` | Nơi chứa ảnh chính của phiên 2 worker mới |
| `merged-checksums.json` | Kích thước và SHA-256 của ảnh và metadata sau khi phiên ghi trực tiếp được xác minh |

`worker_0N` là `worker_01`, `worker_02` hoặc `worker_03`. Với phiên 2 worker mới, supervisor chốt thư mục từng quán theo tên và vị trí nguồn để tránh ghi trùng. Ảnh được ghi thẳng vào `merged/` trong lúc chạy. Chỉ dùng thư mục này như bộ kết quả hoàn chỉnh khi `--status` báo `complete` và `merge.status` là `verified`. Phiên đã tạo theo cấu trúc cũ và phiên 1 hoặc 3 worker vẫn lưu trong `workers/worker_0N/output/` rồi sao chép khi hợp nhất. Thư mục `data/multi_worker/` được Git bỏ qua, gồm profile đăng nhập, checkpoint, log và ảnh của các ví dụ trên.

### 4. Theo dõi, dừng và chạy tiếp

Trong terminal thứ hai, mở lại thư mục repo rồi đặt lại biến `RUN_DIR`. Dùng từng lệnh tương ứng với thao tác cần thực hiện.

```bash
RUN_DIR="$PWD/data/multi_worker/pilot-2"

# Xem tiến độ
./.venv/bin/python multi_worker.py --run-dir "$RUN_DIR" --status

# Yêu cầu dừng và chờ lệnh chạy ở terminal đầu thoát
./.venv/bin/python multi_worker.py --run-dir "$RUN_DIR" --stop

# Tiếp tục từ checkpoint sau khi supervisor cũ đã thoát
./.venv/bin/python multi_worker.py --run-dir "$RUN_DIR" --resume
```

`--resume` đọc phân công và cấu hình đã lưu. Giữ nguyên thư mục phiên, profile và các tệp do supervisor tạo. Quán đang chờ chạy bù vẫn thuộc worker ban đầu và dùng lại ảnh hợp lệ trong chỉ mục. Giới hạn là **10 lượt/quán**. Các lượt thuộc hàng chạy bù chờ **10 phút** ở nhóm lượt 1–6 và **15 phút** ở nhóm lượt 7–10. Nếu có `Retry-After` hoặc cooldown chung, crawler có thể phải chờ lâu hơn. `--resume --worker-id 2` chỉ tiếp tục phần của worker 02 sau khi supervisor cũ đã thoát. Với phiên ghi trực tiếp, `--merge` xác minh lại `merged/` tại chỗ sau khi mọi quán đã chốt.

Nếu Google yêu cầu xác minh, xem worker nào được ghi trong `traffic.json`. Đợi cả phiên dừng, mở lại đúng profile bằng `login_account.py`, hoàn tất xác minh, đóng Chromium rồi dùng `--resume --acknowledge-review` trên cùng `RUN_DIR`.

### 5. Thử với ba worker

Dùng **thư mục phiên mới** vì số worker và phân công đã được chốt khi tạo phiên. Có thể tái sử dụng profile 01 và 02 nếu chúng đang rảnh. Tạo thêm profile 03 và đăng nhập trước khi chạy.

```bash
./.venv/bin/python login_account.py --profile-dir "$PROFILES/chrome_profile_worker_03"

./.venv/bin/python multi_worker.py \
  --run-dir "$PWD/data/multi_worker/pilot-3" \
  --profiles-dir "$PROFILES" \
  --input "$INPUT" \
  --workers 3 \
  --limit 10
```

Với 10 địa điểm duy nhất, phiên ba worker chia **4–3–3**. Nhánh này cho phép tối đa **hai lượt mở và thu thập URL Maps đồng thời** ở chế độ đúng 2 worker. Chế độ 1 hoặc 3 worker dùng **một lượt Maps tại một thời điểm**. Với cấu hình mặc định, hai lần bắt đầu mở Maps trong phiên 2 worker cách nhau ít nhất **3,5 giây**. Mỗi worker tải ảnh tuần tự. HTTP 429, HTTP 503 và `Retry-After` dùng cooldown chung cho cả phiên. Mọi profile trên cùng máy vẫn có thể dùng chung IP.

Dùng `./.venv/bin/python tests/run_multi_worker_pilot.py --maps-overlap` để kiểm tra hai lượt tải trang chồng thời gian với dữ liệu giả lập trên máy. Dùng `--direct-recovery` với cùng script để kiểm tra ghi trực tiếp, retry, worker bị dừng đột ngột và resume trên 12 quán giả lập. Để tiếp tục lô cào cũ, dùng `durable_crawler.py` với lệnh và checkpoint của lô đó.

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
