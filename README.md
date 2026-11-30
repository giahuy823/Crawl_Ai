# CRAWL AI - GOOGLE MAPS MENU & GENERAL IMAGES CRAWLER

Tool tự động cào ảnh thực đơn (**Menu**) và ảnh chung (**General**) từ Google Maps, nâng độ phân giải ảnh gốc không cắt xén (`=s0`), và tự động phân loại theo thư mục tên nhà cung cấp.

---

## 🚀 HƯỚNG DẪN CÀI ĐẶT TRÊN MÁY MỚI

Khi chuyển source code sang máy tính khác, thực hiện theo các bước sau:

### 1. Tạo môi trường ảo & cài đặt thư viện
Mở Terminal (PowerShell hoặc CMD) tại thư mục dự án và chạy:
```bash
# Tạo môi trường ảo Python
python -m venv venv

# Kích hoạt môi trường ảo (trên Windows PowerShell):
.\venv\Scripts\activate

# Cài đặt các thư viện cần thiết
pip install -r requirements.txt

# Khởi tạo và cài đặt trình duyệt cho Crawl4AI (tự động tải Chromium của Playwright)
crawl4ai-setup
```

---

### 2. Kích hoạt tài khoản trên máy mới (Chỉ làm 1 lần đầu)
> **Lưu ý quan trọng:** Google mã hóa cookie đăng nhập theo phần cứng (Windows DPAPI) của từng máy, vì vậy **mỗi máy bắt buộc phải đăng nhập 1 lần** để kích hoạt session riêng:

```bash
python login_account.py
```
- Cửa sổ trình duyệt sẽ tự động mở trang đăng nhập Google.
- Đăng nhập tài khoản Google của bạn (hoàn tất xác thực 2 bước nếu có).
- Khi thấy avatar tài khoản đã hiện ở góc trên trình duyệt, quay lại Terminal và nhấn phím **ENTER**.
- File kích hoạt `.activated` sẽ được tạo trong thư mục `chrome_profile/`.

---

### 3. Chạy cào ảnh
Mở file `crawl_images.py`, thay đổi link quán cần cào tại biến `TARGET_URL` (nếu cần), sau đó chạy:
```bash
python crawl_images.py
```

---

## 📁 CẤU TRÚC KẾT QUẢ TẢI VỀ
Ảnh tải về sẽ được tự động gom vào thư mục `downloaded_images/` theo tên nhà cung cấp:
```text
downloaded_images/
└── <Tên_Nhà_Cung_Cấp>/
    ├── vendor_info.json              # File tóm tắt thông tin quán & số lượng ảnh
    ├── menu/                         # Ảnh thực đơn Menu (nguyên bản =s0 không bị crop)
    │   ├── menu_page_01.jpg
    │   ├── ...
    │   └── menu_images_info.json
    └── general/                      # Ảnh chung (không gian, bàn tiệc, món ăn...)
        ├── general_01.jpg
        ├── ...
        └── general_images_info.json
```

---

## 📚 Acknowledgement & Citation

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

