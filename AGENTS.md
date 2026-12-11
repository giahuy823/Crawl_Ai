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

## 5. Kiểm tra Google khi bắt đầu phiên Codex Cloud

1. Ngay khi phiên Cloud mở được workspace, tự chạy kiểm tra trước khi khởi động worker. Dùng Python và Chromium của Playwright trong môi trường dự án để mở `https://accounts.google.com/` với xác minh TLS bật. Dùng profile tạm khi kiểm tra kết nối hoặc chẩn đoán chứng chỉ. Xác nhận Chromium hiển thị trang tài khoản hoặc biểu mẫu đăng nhập Google. HTTP 200 của `curl` chỉ xác nhận đường kết nối của `curl`.
2. Nếu cần kiểm tra phiên của một worker, xác định profile hiện có từ `multi_worker_profiles_dir`. Chỉ dùng profile đó qua quy trình `login_account.py --worker N` khi khóa profile khả dụng. Nếu profile đang được dùng, giữ nguyên tiến trình đang giữ khóa và báo trạng thái phiên chưa kiểm tra được. Giữ nguyên profile, cookie, session và checkpoint. Không xuất cookie, xóa dữ liệu trình duyệt hoặc tự tạo `.activated`.
3. Nếu gặp lỗi SSL/TLS, tự điều tra nguyên nhân trước khi đề xuất thay đổi cấu hình. So sánh kết quả của `curl` và Chromium qua proxy đã cấu hình. Kiểm tra tên máy chủ, thời hạn, chuỗi chứng chỉ và kho CA của hệ điều hành và Chromium/NSS. Giữ cấu hình proxy của môi trường và xác minh chứng chỉ của CA với nguồn tin cậy do môi trường Cloud cung cấp trước khi dùng. Nếu Chromium thiếu CA mà hệ thống đã tin cậy, ưu tiên nạp đúng CA vào kho NSS riêng cho phiên kiểm tra hoặc phiên đăng nhập. Giữ xác minh TLS bật. Không dùng `ignore_https_errors`, `--ignore-certificate-errors` hoặc bỏ qua trang cảnh báo chứng chỉ.
4. Sau khi sửa, thử lại `https://accounts.google.com/` bằng Chromium/Playwright và xác nhận giao diện Google tải được. Báo rõ kết quả kiểm tra trang đăng nhập và trạng thái đăng nhập của profile worker nếu đã xác minh. Khi Google yêu cầu đăng nhập lại, CAPTCHA, OTP hoặc xác minh hai bước, thông báo cho người dùng và chờ họ thao tác thủ công. Với `login_account.py`, để người dùng nhấn Enter sau khi đăng nhập thành công.
5. Nếu đã khắc phục và xác minh được lỗi, cập nhật mục này với nguyên nhân, cách sửa đã kiểm chứng và phạm vi áp dụng. Chỉ commit phần thay đổi thuộc `AGENTS.md` sau khi kiểm tra diff, giữ nguyên các thay đổi chưa commit của người dùng. Xác định tên nhánh bằng `git branch --show-current` và push tới đúng tên nhánh đó trên `origin`. Nếu upstream mang tên khác, chỉ định ref đích tường minh. Báo kết quả kiểm tra, nhánh đích và hash commit.

Trường hợp đã xác minh trên Codex Cloud: Chromium mặc định trả `ERR_CERT_AUTHORITY_INVALID` do phiên Chromium chưa tin cậy CA của proxy Cloud, trong khi `curl` xác minh được chuỗi chứng chỉ. Sau khi đối chiếu dấu vân tay SHA-256 của CA với `/usr/local/share/ca-certificates/environment-proxy-ca.crt`, dùng `certutil` nạp CA đó vào kho NSS riêng (`.pki/nssdb`, tương thích cả vị trí `.local/share/pki/nssdb`) trong thư mục dành riêng cho tiến trình Chromium. Chạy lại Chromium với thư mục người dùng riêng cho kho CA, tách biệt với thư mục profile worker. Playwright đã nhận HTTP 200 và thấy biểu mẫu **Sign in** với xác minh TLS bật. Bước thử này dùng profile tạm và chỉ xác nhận trang đăng nhập tải được.

Khi thư mục `~/.pki/nssdb` đã tồn tại, Chromium ưu tiên kho này và việc đặt `XDG_DATA_HOME` cho kho NSS tạm có thể vẫn cho lỗi `ERR_CERT_AUTHORITY_INVALID`. Trong trường hợp đó, mở Chromium do Playwright cài với `--user-data-dir` trỏ tới một profile chẩn đoán tạm. Xác minh CA của Cloud bằng `openssl verify -CAfile /etc/ssl/certs/ca-certificates.crt /usr/local/share/ca-certificates/environment-proxy-ca.crt`. Trong `chrome://certificate-manager/localcerts/usercerts`, nhập CA đã xác minh vào **Trusted Certificates** của profile tạm. Đóng Chromium rồi mở lại cùng profile bằng `playwright.chromium.launch_persistent_context(profile_dir, channel="chromium")`. Với Chromium 160, cách này đã xác minh `https://accounts.google.com/` trả HTTP 200 và hiển thị **Sign in** cùng trường **Email or phone**. Áp dụng cho profile chẩn đoán tạm, không thay đổi kho NSS chung hoặc profile worker.

### Khắc phục TLS cho profile worker khi người dùng yêu cầu mở đăng nhập

1. Chạy `login_account.py --worker N` trên terminal của Cloud Desktop bằng Python và Chromium của Playwright đã cài trong môi trường dự án. Dùng `PLAYWRIGHT_BROWSERS_PATH` nếu Chromium nằm ngoài đường dẫn mặc định. Nếu Chromium tải được Google, để cửa sổ mở cho người dùng thao tác. Nếu lệnh thoát với `ERR_CERT_AUTHORITY_INVALID`, thực hiện các bước tiếp theo.
2. Trên mỗi môi trường Cloud mới, xác minh lại CA do chính môi trường đó cung cấp bằng lệnh `openssl verify` ở trên. Kiểm tra dấu vân tay SHA-256 của CA trong chuỗi mà `curl` thấy tại `accounts.google.com` khớp với CA Cloud. Tạo profile chẩn đoán tạm, nhập CA vào **Trusted Certificates** rồi kiểm tra Google bằng Playwright với TLS bật như quy trình trên. Dùng cùng bản Chromium cho profile chẩn đoán và worker. Đóng profile chẩn đoán sau khi kiểm tra thành công.
3. Nếu worker vẫn lỗi và kho NSS riêng không được Chromium chọn, có thể chuyển đúng bản ghi CA đã xác minh từ kho chứng chỉ của profile chẩn đoán. Cách này đã mở được trang **Sign in** của worker 1 trên Chromium 160. Xác định profile đích giống `login_account.py --worker N` từ `multi_worker_profiles_dir`. Giữ `profile_lock()` từ `multi_worker_control.py` trong suốt thao tác, và chỉ tiếp tục khi Chromium không giữ `SingletonLock`. Nếu khóa bận, báo người dùng và giữ nguyên phiên đang chạy.
4. Dùng Python `sqlite3` mở `Default/ServerCertificate` của profile chẩn đoán ở chế độ chỉ đọc và kho có sẵn của worker ở chế độ đọc/ghi (`mode=rw`). Kiểm tra cấu trúc bảng `certificates(sha256hash_hex, der_cert, trust_settings)` và đối chiếu bảng `meta` giữa hai kho trước khi ghi. Lấy đúng một bản ghi có `sha256hash_hex` khớp SHA-256 của CA ở dạng DER và kiểm tra `der_cert` khớp từng byte với CA đã xác minh. Trong một giao dịch SQLite, chỉ `INSERT` bản ghi đó nếu worker chưa có. Nếu bản ghi giống hệt đã tồn tại thì bỏ qua thao tác ghi. Nếu kho bị thiếu, cấu trúc khác hoặc bản ghi hiện có khác thiết lập tin cậy, dừng thao tác ghi và báo lỗi cụ thể. Không thay thế cả cơ sở dữ liệu hay sao chép dữ liệu profile khác.
5. Giải phóng khóa rồi chạy lại `login_account.py --worker N`. Xác nhận Chromium hiển thị trang Google hoặc biểu mẫu **Sign in** với TLS bật. Mở Cloud Desktop để người dùng đăng nhập thủ công và tự nhấn Enter ở terminal sau khi thành công. Chỉ báo worker đã kích hoạt khi script xác nhận hoàn tất.
