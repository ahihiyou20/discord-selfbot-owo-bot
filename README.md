# Stydis Dashboard Preview

Mở Stydis để xem dashboard, thử cài đặt và quan sát log trực tiếp của một phiên mô phỏng. Preview dùng dữ liệu giả và chỉ lắng nghe trên máy đang chạy ứng dụng. Bạn có thể thử ngay mà không cần tài khoản Discord hay tệp cấu hình cá nhân.

## Chạy trên Windows

Dùng Python 3.13 và mở PowerShell trong thư mục repo.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe preview_dashboard.py
```

Dashboard mở ở [127.0.0.1:7270](http://127.0.0.1:7270). Nếu cổng đang bận, chạy với `--port 8080`. Thêm `--no-browser` để tự mở địa chỉ trong trình duyệt. Nhấn Ctrl+C trong PowerShell để dừng.

- **Overview & Console** hiển thị trạng thái phiên, số liệu mẫu, bộ lọc và luồng log trực tiếp.
- **Settings** cho phép thử sửa, lưu và khôi phục mặc định. Giá trị được giữ trong bộ nhớ đến khi dừng preview. Các cài đặt mẫu phục vụ thử giao diện, còn trạng thái phiên và log vẫn chạy theo kịch bản mô phỏng.

## Đọc mã theo luồng

1. [preview_dashboard.py](preview_dashboard.py) tạo dữ liệu giả, cập nhật phiên mẫu và khởi chạy web server.
2. [web/bot_state.py](web/bot_state.py) giữ snapshot trạng thái và bộ đệm log.
3. [web/server.py](web/server.py) công bố trạng thái, cài đặt và luồng log qua Flask.
4. [data/config.py](data/config.py) mô tả các trường cài đặt và xác thực đầu vào. Preview chỉ giữ giá trị đã thử trong bộ nhớ.

## Kiểm thử

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Bộ test dùng Flask test client để kiểm tra trang, API, tài nguyên tĩnh, luồng log và thao tác cài đặt, không yêu cầu đăng nhập dịch vụ ngoài.

## Nguồn và giấy phép

UwU-Stydis là fork của [discord-selfbot-owo-bot của ahihiyou20](https://github.com/ahihiyou20/discord-selfbot-owo-bot). Mã trong repo phát hành theo [GNU GPLv3](LICENSE).
