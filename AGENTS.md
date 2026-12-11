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

### Dùng kho NSS của tài khoản Cloud cho Chromium

Trên môi trường đã kiểm tra, CA của proxy Cloud đã có trong `~/.pki/nssdb` với quyền tin cậy TLS (`C,,`). Khi chạy trong sandbox, Chromium gặp `EROFS` lúc mở `cert9.db` và báo `ERR_CERT_AUTHORITY_INVALID` trên Google. Cùng bản Chromium chạy trong phiên Cloud có quyền truy cập kho NSS đã nhận HTTP 200 và hiển thị ô nhập email với profile tạm mới.

1. Trên môi trường mới, kiểm tra CA bằng `openssl verify -CAfile /etc/ssl/certs/ca-certificates.crt /usr/local/share/ca-certificates/environment-proxy-ca.crt`. Đối chiếu SHA-256 của CA với chuỗi chứng chỉ mà `curl` nhận từ `https://accounts.google.com/` qua proxy được cấu hình.
2. Xem các CA bằng `certutil -L -d "sql:$HOME/.pki/nssdb"`. Dùng `certutil -L -d "sql:$HOME/.pki/nssdb" -n "<nickname>" -r | openssl dgst -sha256` để đối chiếu bản DER với CA đã xác minh. Tên CA có thể khác giữa các môi trường.
3. Dùng Chromium của dự án và profile tạm mới để mở trang tài khoản Google với xác minh TLS bật. Nếu CA đúng nhưng Chromium gặp `EROFS` khi mở kho NSS, chạy lại phép thử từ terminal của cùng tài khoản trên Cloud Desktop hoặc qua quyền thực thi được cấp cho phép thử. Xác nhận trang trả HTTP 200 và hiển thị ô nhập email trước khi mở profile thật. Nếu kho thiếu CA, nạp CA đã xác minh vào kho NSS riêng dành cho Chromium rồi lặp lại phép thử.
4. Khi cần đăng nhập, chạy `login_account.py --worker N` trong phiên có quyền truy cập NSS đã kiểm tra. Dùng cùng môi trường khi chạy worker. Giữ chứng chỉ ở kho NSS và để người dùng đăng nhập thủ công rồi nhấn Enter.
