# AI Travel Planner – Đồ án chuyên ngành

Website lập lịch trình du lịch theo điểm đến, số ngày, ngân sách, sở thích; có tích hợp Gemini AI và Google Maps tùy theo API Key.

## Yêu cầu
- Windows, Python 3.11+, Node.js LTS, Laragon có MySQL.
- Google Gemini API Key nếu muốn lịch trình thực sự do AI tạo.
- Google Maps JavaScript API Key và Routes API Key nếu muốn bản đồ và thời gian di chuyển đường bộ.

## Bước 1: Database trên Laragon
1. Mở Laragon, Start MySQL.
2. Mở HeidiSQL/phpMyAdmin hoặc MySQL Workbench và chạy `database/travel_planner.sql`.
3. Xem cổng MySQL (thường 3306) và mật khẩu tài khoản MySQL.

## Bước 2: Backend
Mở terminal tại `backend`:
```powershell
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
Copy-Item .env.example .env
```
Sửa `backend/.env` với user, password và cổng MySQL thật. Nếu password có ký tự đặc biệt, URL-encode mật khẩu. Thêm `GEMINI_API_KEY` và `GOOGLE_MAPS_SERVER_KEY` khi có.
```powershell
uvicorn app.main:app --reload
```
Kiểm tra http://127.0.0.1:8000/docs và http://127.0.0.1:8000/api/health

## Bước 3: Frontend
Mở terminal thứ hai tại `frontend`:
```powershell
npm install
Copy-Item .env.example .env
npm run dev
```
Mở http://127.0.0.1:5173. Thêm `VITE_GOOGLE_MAPS_API_KEY` vào `frontend/.env` nếu đã kích hoạt Maps JavaScript API.

## Các chức năng
- Trang chủ, biểu mẫu nhập chuyến đi, sở thích, ngân sách, số người, phương tiện.
- Tạo lịch trình AI theo ngày và giờ khi có Gemini Key; khi không có key sẽ hiển thị chế độ demo rõ ràng.
- Lưu lịch trình vào MySQL, xem danh sách lịch trình qua `/api/trips`.
- Bản đồ với marker khi có Maps API Key và tọa độ từ AI.
- Thuật toán Nearest Neighbor sử dụng khoảng cách đường chim bay khi có tọa độ. Routes API dùng để tính tổng quãng đường/thời gian cho thứ tự đã chọn, chưa dùng Route Matrix để tối ưu theo thời gian lái xe.

## Giới hạn cần biết
- Đây là bản MVP đồ án, không phải hệ thống du lịch thương mại hoàn chỉnh.
- Tọa độ AI có thể sai hoặc null, khi đó không hiển thị marker.
- Không có xác minh thời gian mở cửa, giá vé, lịch giao thông theo thời gian thực.
- Chi phí do AI ước tính; không bao gồm mọi khoản phát sinh.
- Chức năng chỉnh sửa từng hoạt động, tìm kiếm Places API và Route Matrix nâng cao chưa được triển khai.
- Google Maps API có thể yêu cầu Billing. API Keys cần giới hạn quyền; server key không đưa lên frontend.

## Bảo mật
Không commit `.env`, không đăng công khai API Keys. Dùng `.env.example` để chia sẻ cấu hình mẫu.
