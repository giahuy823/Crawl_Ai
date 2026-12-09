# CRAWL AI - GOOGLE MAPS MENU & GENERAL IMAGES CRAWLER

Crawl AI tải ảnh thực đơn (**Menu**) và ảnh chung (**General**) từ Google Maps. Có thể tải ảnh một quán hoặc chạy theo danh sách JSON. Ảnh General được lấy từ thư viện mang tên quán đang xử lý, với giới hạn mặc định 35 ảnh mỗi quán khi chạy theo cấu hình dự án.

---

## CẤU TRÚC THƯ MỤC DỰ ÁN

```text
Crawl_Ai/
├── crawl_images.py                 # Core crawler Google Maps (chạy lẻ hoặc làm module dùng lại)
├── json_crawler.py                 # Bộ điều phối cào hàng loạt từ danh sách JSON
├── durable_crawler.py              # Chạy dài, lưu hàng chờ chạy bù (Linux/WSL)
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

Cần Python **3.11 trở lên**, Git và kết nối Internet. Máy cần mở được cửa sổ Chromium để đăng nhập Google lần đầu. Nếu đã tải dự án, mở terminal tại thư mục `Crawl_Ai` trên nhánh `feat/Huy` và thực hiện từ bước tạo môi trường Python.

**Windows PowerShell**

```powershell
git clone --branch feat/Huy https://github.com/giahuy823/Crawl_Ai.git
Set-Location Crawl_Ai
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\crawl4ai-setup.exe
```

**Linux, macOS hoặc WSL có giao diện đồ họa**

```bash
git clone --branch feat/Huy https://github.com/giahuy823/Crawl_Ai.git
cd Crawl_Ai
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/crawl4ai-setup
```

### 2. Đăng nhập Google

Trên Windows, chạy `.\.venv\Scripts\python.exe login_account.py`. Trên Linux, macOS hoặc WSL, chạy `./.venv/bin/python login_account.py`.

Đăng nhập trong Chromium vừa mở, hoàn tất xác minh nếu Google yêu cầu, rồi quay lại terminal nhấn **Enter**. Script lưu phiên đăng nhập trong `chrome_profile/` và tạo cờ `chrome_profile/.activated`. Thực hiện bước này trên từng máy hoặc khi Google yêu cầu đăng nhập lại.

---

## CÁCH SỬ DỤNG

### Cào hàng loạt từ JSON

Mặc định crawler đọc `data/input/vendors.json`. Bản trên nhánh `feat/Huy` có 1.000 vendor. Để dùng danh sách khác, lưu tệp JSON dạng mảng và truyền đường dẫn bằng `--input`. Mỗi phần tử cần có `title` và `url` Google Maps. Có thể thêm `stt`, `phone`, `address` và `cuisineType` để lưu vào thông tin quán.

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

## THỬ NGHIỆM MULTI-WORKER TRÊN LINUX HOẶC WSL

`multi_worker.py` là lệnh riêng cho một phiên thử nghiệm có 1–3 worker. Mỗi worker gọi vòng chạy của `durable_crawler.py` và giữ một Chromium, profile, cổng CDP, checkpoint, thư mục cờ và log riêng. Luồng cào hiện tại vẫn dùng các lệnh cũ.

Chuẩn bị một tệp JSON vendor thử nghiệm theo định dạng dữ liệu đầu vào của crawler. Khởi tạo thủ công từng profile cần dùng trong thư mục của phiên. Chạy lệnh đăng nhập cho từng profile, hoàn tất xác minh nếu có, rồi đóng trình duyệt trước khi chạy crawler.

```bash
RUN_DIR=data/multi_worker/pilot-2
INPUT=/duong-dan/toi/vendors-thu-nghiem.json
./.venv/bin/python login_account.py --profile-dir "$RUN_DIR/profiles/chrome_profile_worker_01"
./.venv/bin/python login_account.py --profile-dir "$RUN_DIR/profiles/chrome_profile_worker_02"
./.venv/bin/python multi_worker.py --run-dir "$RUN_DIR" --input "$INPUT" --workers 2
```

Dùng thư mục phiên khác khi thử số worker khác. Kích hoạt đủ 1, 2 hoặc 3 profile trong phiên tương ứng. Nếu đã có bộ profile thử nghiệm riêng, có thể truyền `--profiles-dir` lúc tạo phiên. Thư mục đó chứa các tên `chrome_profile_worker_01`, `chrome_profile_worker_02` và `chrome_profile_worker_03`. Khóa profile ngăn đăng nhập lại trong lúc worker đang giữ profile. Tệp `.activated` ghi nhận lần kích hoạt thủ công. Google có thể yêu cầu xác minh lại khi phiên hết hiệu lực.

```bash
./.venv/bin/python multi_worker.py --run-dir data/multi_worker/pilot-1 --input "$INPUT" --workers 1
./.venv/bin/python multi_worker.py --run-dir data/multi_worker/pilot-3 --input "$INPUT" --workers 3
./.venv/bin/python multi_worker.py --run-dir "$RUN_DIR" --status
./.venv/bin/python multi_worker.py --run-dir "$RUN_DIR" --stop
./.venv/bin/python multi_worker.py --run-dir "$RUN_DIR" --resume
./.venv/bin/python multi_worker.py --run-dir "$RUN_DIR" --resume --worker-id 2
./.venv/bin/python multi_worker.py --run-dir "$RUN_DIR" --merge
```

Chọn `--config` khi cần dùng cấu hình riêng. `--limit` chọn số vị trí hợp lệ đầu tiên trước khi loại trùng. Một phiên giữ nguyên số worker và phân công từ lần khởi tạo. Khi resume, dùng lại `--run-dir`. `--resume --worker-id 2` chỉ mở worker 2 khi supervisor cũ đã thoát. Trong phiên đang chạy, supervisor có thể tự mở lại worker gặp lỗi tiến trình, còn các worker khác giữ phần việc của mình.

```text
data/multi_worker/pilot-2/
├── manifest.json
├── traffic.json
├── assignments/worker_01.json
├── profiles/chrome_profile_worker_01/
├── workers/
│   └── worker_01/
│       ├── config.json
│       ├── vendors.json
│       ├── state.json
│       ├── state.flags/
│       ├── checkpoint.json
│       ├── metrics.json
│       ├── logs/
│       └── output/<vị trí riêng>/<thư mục quán>/
└── merged/<thư mục quán>/
```

- Manifest ghi vị trí nguồn, STT, ánh xạ từ vị trí nguồn sang vị trí riêng, các URL nhận diện trùng và mã băm của phân công, input và cấu hình từng worker. Lệnh resume đọc bản đã lưu. Các địa điểm cùng tên được tách theo định danh và thư mục làm việc. Hai URL rút gọn khác nhau mà không lộ Place ID có thể cần được đối chiếu trong nguồn trước khi chạy.
- Worker tiếp tục từ ledger, cửa sổ retry và các cờ từng quán của chính nó. Ảnh đã ghi trước khi ngắt được đối chiếu với bản ghi URL và tên file để khôi phục chỉ mục. Một quán chờ chạy bù vẫn thuộc worker ban đầu để tiếp tục đúng cờ. Các cờ legacy và hàng chạy bù của phiên sản xuất vẫn thuộc phiên cũ. Lệnh này khởi tạo batch riêng, không có chức năng chuyển một phiên legacy đang cào dở sang multi-worker.
- Phiên có đúng 2 worker cho phép tối đa 2 lượt điều hướng và thu thập URL Maps đồng thời. Hệ thống vẫn giãn thời điểm bắt đầu hai lượt theo `delay_between_vendors_sec` (tối thiểu 1 giây với 2 worker). Phiên 1 hoặc 3 worker tiếp tục giới hạn một lượt Maps đồng thời. Mỗi worker tải ảnh tuần tự. 429, 503 và Retry-After kích hoạt cooldown chung. Sau cooldown, chỉ một request được thăm dò trước khi tăng nhịp dần. Các lượt đã được cấp phép có thể còn đang hoàn tất. Mọi profile vẫn dùng chung IP và gateway.
- Khi crawler phát hiện yêu cầu xác minh hoặc tín hiệu dừng tương đương, supervisor dừng các worker khác và lưu worker báo sự kiện trong `traffic.json`. Sau khi xử lý thủ công trên profile liên quan và đóng Chrome, chạy `--resume --acknowledge-review`. Nếu chỉ chọn một worker thì phải chọn worker đang cần xác minh. Trạng thái `manual` vì lỗi khác cần được xử lý trước khi công bố batch hoàn tất.
- Supervisor kiểm tra nhà hàng đã chốt, định danh, chỉ mục, số lượng và nội dung ảnh trước khi đưa `merged/` vào sử dụng. Nếu hai thư mục cùng tên, kết quả dùng hậu tố STT hoặc vị trí để giữ cả hai. Có thể chạy lại `--merge` để đối chiếu kết quả đã công bố. Tệp trong `merged/` là bản sao để công cụ hậu xử lý có thể dùng riêng, cần đủ dung lượng cho kết quả.
- Dùng bài kiểm thử cục bộ `python tests/run_multi_worker_pilot.py` để so sánh 1–3 worker với cùng trang và ảnh giả lập. Thêm `--maps-overlap` để xác nhận hai yêu cầu tải trang chồng thời gian ở chế độ 2 worker, `--crash` để kiểm tra worker bị kill, `--supervisor-crash` để kiểm tra khôi phục sau khi supervisor bị kill, hoặc `--legacy` để đối chiếu với lệnh cào cũ. Phép đo cục bộ không cho biết tốc độ hay tỷ lệ lỗi thực tế trên Google Maps.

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
