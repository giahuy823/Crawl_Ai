# CRAWL AI - GOOGLE MAPS MENU & GENERAL IMAGES CRAWLER

Crawl AI tải ảnh thực đơn (**Menu**) và ảnh chung (**General**) từ Google Maps. Có thể tải ảnh một quán hoặc chạy theo danh sách JSON. Ảnh General được lấy từ thư viện mang tên quán đang xử lý, với giới hạn mặc định 35 ảnh mỗi quán khi chạy theo cấu hình dự án.

---

## Google Colab

[Mở Crawl_Ai_Colab.ipynb trên Colab](https://colab.research.google.com/github/giahuy823/Crawl_Ai/blob/Codex_Cloud_Huy/Crawl_Ai_Colab.ipynb) hoặc tải [notebook](Crawl_Ai_Colab.ipynb) lên Colab. Với repo riêng tư, cấp quyền đọc GitHub và dùng Colab Secrets theo hướng dẫn trong notebook.

- **Hosted** chạy Chromium ở chế độ khách bằng `--guest`. Ảnh và checkpoint được ghi trực tiếp vào `MyDrive/Crawl_Ai/multi_worker/<tên lô>/`. Cache, khóa tiến trình và profile khách nằm trên máy ảo. Chỉ mở một runtime cho mỗi lô. Nếu mất máy ảo, mở lại notebook, kết nối cùng Drive, nhập tên lô cũ rồi bấm **Tiếp tục**. Drive có thể mất thời gian đồng bộ các tệp cuối.
- **Local Runtime** phù hợp khi cần đăng nhập hoặc xử lý CAPTCHA. Kết nối [Jupyter local](https://research.google.com/colaboratory/local-runtimes.html) từ thư mục repo trên máy có giao diện, chọn Local và đăng nhập từng worker ở ô 4. Dữ liệu được lưu tại `data/multi_worker/`. Nếu có CAPTCHA, chọn **Xác minh** ở ô 4, hoàn tất trong Chromium rồi bấm **Tiếp tục sau xác minh** cho đúng worker ở ô 5. Hosted dừng worker khi cần xác minh. Hai chế độ lưu đường dẫn tuyệt đối riêng, hãy tiếp tục lô trên cùng chế độ đã chọn.
- **Mặc định** là `lo-test`, 1 worker, 10 bản ghi đầu, khoảng cách tối thiểu ngẫu nhiên 3–4 giây giữa các lần mở Maps và giữa các lần tải ảnh. Có thể đặt khoảng này qua CLI bằng `--request-interval 3 4`. Thời gian thực tế có thể dài hơn do tải trang, retry và cooldown.
- **Lô 3** cần danh sách đủ 4.000 bản ghi. Trên Hosted, đặt tệp tại `MyDrive/Crawl_Ai/input/vendors.json`, chọn tên lô mới, `from_index = 2001`, `limit = 2000`. Tệp mẫu trong repo có 1.000 bản ghi. Bấm **Bắt đầu** để tạo lô, **Xem tiến độ** để cập nhật và **Dừng** trước khi ngắt runtime.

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
| `delay_between_vendors_sec` | Thời gian nghỉ cơ bản giữa các vendor có tải ảnh (giây) | `3.0` |
| `delay_jitter_sec` | Khoảng ngẫu nhiên cộng thêm vào thời gian nghỉ (giây) | `1.5` |
| `empty_vendor_delay_sec` | Thời gian chờ sau vendor không có ảnh (giây) | `2.5` |
| `batch_pause_every` | Số vendor xử lý trong phiên trước mỗi lần đóng Chrome nghỉ giải lao (`0` = tắt) | `100` |
| `batch_pause_sec` | Thời gian nghỉ giải lao sau mỗi cụm vendor (giây) | `120.5` |
| `batch_pause_jitter_sec` | Khoảng ngẫu nhiên cộng thêm vào thời gian nghỉ giải lao (giây) | `0.0` |
| `delay_between_images_sec` | Thời gian nghỉ sau mỗi lượt tải ảnh (giây) | `0.65` |
| `durable_min_delay_between_images_sec` | Worker dùng giá trị lớn hơn giữa mức sàn này và `delay_between_images_sec`. Với nhiều worker, cùng khoảng nghỉ cũng áp dụng giữa hai lượt bắt đầu tải ảnh của cả lô. | `1.25` |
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

## Chạy multi-worker trên Windows 11 (PowerShell)

`multi_worker.py` chạy trực tiếp trên **Windows 11** bằng Python thuần (PowerShell hoặc CMD), hỗ trợ 1–3 worker có profile và checkpoint riêng mà không cần WSL 2 hay Ubuntu.

### 1. Khởi tạo môi trường Python trên Window

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

Kiểm tra nhanh CLI:

```powershell
.\.venv\Scripts\python.exe --version
.\.venv\Scripts\python.exe multi_worker.py --help
```

### 2. Đăng nhập profile (tự đọc mặc định từ `config/crawler_config.json`)

Mỗi worker dùng một thư mục Chrome profile riêng cố định trong dự án (`multi_worker_profiles_dir`, mặc định `data\multi_worker\local-profiles`). Có thể dùng cờ ngắn `--worker 1/2/3` hoặc truyền `--profile-dir` thủ công:

```powershell
.\.venv\Scripts\python.exe login_account.py --worker 1
.\.venv\Scripts\python.exe login_account.py --worker 2
```

*(Hoặc truyền đường dẫn tùy chỉnh: `--profile-dir "$PWD\data\multi_worker\local-profiles\chrome_profile_worker_01"`.)*

Với mỗi lệnh, đăng nhập Google trong cửa sổ Chromium vừa mở (hoàn tất xác minh nếu có). Khi thấy avatar tài khoản xuất hiện, quay lại PowerShell nhấn **Enter** để lưu `.activated` và đóng trình duyệt.

### 3. Chạy 2 worker với 10 nhà hàng đầu tiên

Nếu không truyền `--run-dir`, `--profiles-dir`, `--input`, tool tự lấy theo [crawler_config.json](file:///D:/Tool_Vigo/Crawl_Ai/config/crawler_config.json) (`multi_worker_run_dir = data/multi_worker/active`):

```powershell
.\.venv\Scripts\python.exe multi_worker.py --workers 2 --limit 10
```

*(Nếu muốn tách thư mục phiên riêng — ví dụ đổi từ 2 lên 3 worker — chỉ cần truyền thêm `--run-dir "$PWD\data\multi_worker\pilot-3"`.)*

`--limit` tính trên số dòng hợp lệ **trước khi loại trùng**. Supervisor loại trùng theo định danh địa điểm hoặc URL chuẩn hóa rồi chia đều cho các worker (với 10 địa điểm duy nhất, hai worker nhận 5 và 5).

| Đường dẫn bên trong `$RUN_DIR` | Nội dung |
| --- | --- |
| `assignments\worker_01.json`, `assignments\worker_02.json` | Phân công gồm STT, vị trí nguồn, vị trí riêng và tên thư mục đích của từng quán |
| `workers\worker_01\vendors.json`, `workers\worker_02\vendors.json` | Danh sách mỗi worker thực sự đọc |
| `workers\worker_0N\checkpoint.json` | Cờ tiến độ chung của worker |
| `workers\worker_0N\state.flags\vendor-<vị trí>.json` | Cờ chi tiết của từng quán |
| `workers\worker_0N\state.json` | Kết quả từng quán và hàng chờ chạy bù |
| `workers\worker_0N\review.json` | CAPTCHA đang chờ xác minh và mốc `Retry-After` riêng của worker |
| `workers\worker_0N\logs\` | Nhật ký riêng của từng worker |
| `manifest.json`, `traffic.json` | Cấu hình phiên, trạng thái worker và giới hạn lưu lượng chung |
| `merged\` | Nơi chứa ảnh chính của phiên 2 worker mới |
| `merged-checksums.json` | Kích thước và SHA-256 của ảnh và metadata sau khi xác minh |

Ảnh của phiên multi-worker (`1`, `2` hoặc `3` worker) đều được ghi trực tiếp vào `$RUN_DIR\merged\`. Chế độ `2` hoặc `3` worker dùng tối đa **`2` lượt mở Google Maps song song** (giới hạn an toàn cho 1 IP). Chỉ dùng thư mục `merged\` như kết quả hoàn chỉnh khi `--status` báo `complete` và `merge.status` là `verified`.

### 4. Theo dõi, dừng và chạy tiếp

Mở cửa sổ PowerShell thứ hai tại thư mục repo:

```powershell
# Theo dõi tiến độ (tự đọc multi_worker_run_dir trong config, hoặc truyền thêm --run-dir "...")
.\.venv\Scripts\python.exe multi_worker.py --status

# Yêu cầu dừng êm (chờ worker lưu checkpoint rồi thoát)
.\.venv\Scripts\python.exe multi_worker.py --stop

# Chạy tiếp từ checkpoint sau khi phiên cũ đã thoát
.\.venv\Scripts\python.exe multi_worker.py --resume
```

- `--resume --worker-id 2`: chỉ tiếp tục riêng worker 02. Khi dùng `--acknowledge-review` để tiếp tục sau CAPTCHA, lệnh này có thể gửi yêu cầu cho supervisor đang chạy.
- `--merge`: kiểm tra và xác minh lại `merged\` tại chỗ sau khi tất cả quán đã chốt.

### 5. Xử lý lỗi thường gặp trên Windows

- **Lỗi `Profile đang được một tiến trình khác sử dụng`**: một worker hoặc cửa sổ `login_account.py` khác đang giữ profile/cổng CDP đó. Hãy đóng trình duyệt hoặc chạy `--stop` chờ phiên cũ thoát hẳn trước khi mở lại.
- **Lỗi `Phiên đã tồn tại. Dùng --resume...`**: thư mục `--run-dir` đã có `manifest.json` từ lần chạy trước. Dùng `--resume` để chạy tiếp, hoặc chọn đường dẫn `--run-dir` mới nếu muốn cào phiên mới.
- **Google yêu cầu xác minh (CAPTCHA / review)**: dùng `--status` để xem `review` và `retry_not_before` của từng worker. CAPTCHA và `Retry-After` của trang xác minh chỉ áp dụng cho worker gặp lỗi. Thời gian chờ chung vẫn áp dụng cho HTTP 429/503 thông thường. Khi worker cần xác minh đã nhả khóa profile, mở `login_account.py --profile-dir "$PROFILES\chrome_profile_worker_0N"` để xác minh thủ công rồi đóng Chromium. Chạy `multi_worker.py --run-dir "$RUN_DIR" --resume --worker-id N --acknowledge-review` với số worker đã xác minh. Có thể gửi lệnh trong khi supervisor đang chạy worker khác. Worker khác đang chờ xác minh vẫn giữ nguyên checkpoint.
- **Đường dẫn có dấu cách hoặc tiếng Việt**: luôn đặt biến đường dẫn trong dấu ngoặc kép `"..."` khi truyền vào PowerShell (ví dụ `"$RUN_DIR"`, `"$PROFILES"`).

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
