# WAU CAPTCHA Demo — Motion-Noise Bot Breakdown

Ứng dụng web demo trực quan từng bước cách một bot tự động phân tích và giải Motion-Noise CAPTCHA (ảnh động GIF nhiễu chuyển động) chỉ từ 2 khung hình liên tiếp.

## Tính năng chính

- **Giao diện từng bước dễ hiểu**: Dẫn dắt người xem theo 4 bước (Xem CAPTCHA gốc → Tách 2 khung hình & dịch chuyển trùng khớp nền/chữ → Lọc nhiễu tách rõ chữ → Đọc ký tự OCR).
- **Trực quan hóa chi tiết Bước 2**: Tách nhỏ từng thao tác (Khung 1, Khung 2, Dịch tìm hướng nền, Dịch tìm hướng chữ) để người không chuyên vẫn hiểu cơ chế hoạt động.
- **Tích hợp sẵn dữ liệu mẫu & tự tải GIF**: Đi kèm 5 mẫu GIF thực tế trong thư mục `samples/` và hỗ trợ tải lên file `.gif` riêng ngay trên giao diện.
- **Chạy độc lập (offline-friendly)**: Toàn bộ font (`Be Vietnam Pro`, `Liberation Mono`) được đóng gói sẵn trong thư mục `fonts/`, không phụ thuộc CDN ngoài.

## Cấu trúc thư mục

```text
.
├── app.py              # Web server + pipeline giải Motion-Noise CAPTCHA + UI
├── requirements.txt    # Thư viện Python cần thiết
├── run_demo.sh         # Script chạy nhanh trên Linux / macOS
├── run_demo.bat        # Script chạy nhanh trên Windows
├── fonts/              # Font cục bộ (Be Vietnam Pro & Liberation Mono)
└── samples/            # 5 mẫu CAPTCHA GIF kèm manifest.json
```

## Yêu cầu hệ thống

- Python 3.9+
- Các gói trong `requirements.txt`: `ddddocr`, `numpy`, `Pillow`

## Cách chạy nhanh

### Linux / macOS

```bash
chmod +x run_demo.sh
./run_demo.sh
```

Sau đó mở trình duyệt tại `http://127.0.0.1:8085`.

### Windows

Chạy file `run_demo.bat` (double-click hoặc chạy từ Command Prompt). Script sẽ tự tạo `.venv`, cài thư viện và mở trình duyệt tại `http://127.0.0.1:8085`.

### Chạy thủ công

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

## Biến môi trường tùy chọn

- `DEMO_HOST`: Địa chỉ bind server (mặc định: `127.0.0.1`)
- `DEMO_PORT`: Cổng HTTP (mặc định: `8085`)
- `DEMO_DATA_DIR`: Đường dẫn tới thư mục chứa `manifest.json` và các file `.gif` khác (mặc định: `./samples`)

Ví dụ:

```bash
DEMO_HOST=0.0.0.0 DEMO_PORT=8085 DEMO_DATA_DIR=/path/to/dataset python app.py
```

## API Endpoints

- `GET /` — Giao diện demo tương tác
- `GET /api/health` — Kiểm tra trạng thái server và số lượng mẫu
- `GET /api/samples` — Danh sách mẫu GIF trong `DEMO_DATA_DIR`
- `GET /api/solve?file=<filename>` — Giải một mẫu sẵn có và trả về dữ liệu trực quan từng bước
- `POST /api/solve_upload` — Gửi raw binary của một file `.gif` (tối đa 20 MB) để giải trực tiếp
