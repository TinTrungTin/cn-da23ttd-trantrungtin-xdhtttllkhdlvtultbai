# Hướng dẫn cấu hình thử nghiệm · Phần 7.1

## 1. Đóng gói

Dùng GitHub Private do cá nhân sở hữu nếu phù hợp điều kiện hosting. Kiểm tra quyền truy cập remote origin hiện hữu trước khi chọn repo. Kiểm tra git status --short -uall, git ls-files và git diff --cached --stat trước commit. Chỉ chọn mã đã rà soát. Bảo đảm app/data, migrations, tests, start.py, src, public, CREDITS.md, vite.config.mjs, vercel.json, package-lock.json và hai .env.example nằm trong checkout. Không đưa .env thật, SQL khác, backup, ảnh kiểm thử hay dữ liệu người dùng vào repo. Không sao chép nguyên thư mục máy cá nhân vào image.

## 2. FastAPI

Chọn root backend. Mốc Windows đã thử Python 3.14.10. Chọn runtime 3.14.x nếu có, kiểm tra Linux sạch trước dùng. Chưa kiểm chứng phiên bản khác. Tạo virtualenv riêng khi thử thủ công. Hosting dùng lệnh build thứ ba và lệnh start cuối trong thư mục backend.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
python -m unittest discover -s tests
python -m compileall -q app tests start.py
python start.py
```

Dev chạy python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 với .env cục bộ. Staging và production truyền biến trực tiếp qua secret manager của host. start.py yêu cầu APP_ENV, lắng nghe 0.0.0.0 trên PORT, một tiến trình, tắt access log và reload. GET /api/health chỉ trả status ok khi tiến trình hoạt động. Startup SELECT 1, không tự tạo bảng. Kiểm tra thêm truy vấn bảng bằng tài khoản runtime. Không ghi request body, header Authorization, URL kèm query, env, lỗi driver thô hoặc thông tin người dùng vào log proxy. Không bật debug.

|Biến Backend|Thiết lập|
|---|---|
|APP_ENV|development tại máy cá nhân. staging và production dùng cùng bộ kiểm tra nghiêm ngặt, khác bí mật, DB và origin.|
|DATABASE_URL|mysql+pymysql://travel_app:CHANGE_ME@db.example.org:3306/travel_stage là mẫu, phải thay mật khẩu và URL-encode từng thành phần. Không dùng root, query string hoặc DSN quản trị host xuất sẵn.|
|MYSQL_SSL_CA|Đường dẫn tệp CA được mount ở server nếu CA riêng. Với DB từ xa, mặc định dùng CA hệ thống và kiểm tra hostname. Xác nhận SHOW SESSION STATUS LIKE 'Ssl_cipher' có giá trị. Nếu host không hỗ trợ chứng chỉ tin cậy, đổi endpoint hoặc nhà cung cấp. Không bỏ xác minh.|
|JWT_SECRET_KEY|Bí mật độc lập sinh ngẫu nhiên ít nhất 32 byte, mã hóa URL-safe, không dùng chung với DB hay Gemini.|
|GEMINI_API_KEY, GEMINI_MODEL|Khóa riêng server, giới hạn project. Model mặc định auto. Không dùng khóa thử của unit test.|
|CORS_ORIGINS|Danh sách origin HTTPS chính xác cách nhau dấu phẩy, không có path hoặc dấu / cuối. Ví dụ https://app.example.org. Trống nếu cùng origin. Không dùng wildcard cho preview.|
|PORT, FORWARDED_ALLOW_IPS|PORT do host cấp, mặc định 8000. Chỉ tin IP hoặc CIDR của reverse proxy đã xác minh. Mặc định 127.0.0.1. Không đặt *.|
|OSRM_URL|URL gốc HTTPS dịch vụ định tuyến, không kèm khóa. Mặc định https://router.project-osrm.org dùng thử theo chính sách. Nominatim và Overpass hiện có endpoint cố định trong geocoding_service.py.|

## 3. MySQL sạch

Dùng MySQL 8.4 tương thích, volume bền. Tạo schema trống utf8mb4 với collation utf8mb4_unicode_ci bằng tài khoản quản trị riêng. Thực thi bằng tài khoản migration trong thư mục backend. Chọn đúng schema trước. Dùng mysql client với --ssl-mode=VERIFY_IDENTITY và CA thích hợp, nhập mật khẩu qua prompt. Không dùng --force. Nếu dùng giao diện SQL thì nạp nội dung từng file thay cho lệnh SOURCE.

```sql
SELECT DATABASE(), @@foreign_key_checks;
SHOW TABLES;
SOURCE migrations/070_schema.sql
SOURCE migrations/071_reference.sql
SELECT COUNT(*) FROM users;
SELECT COUNT(*) FROM saved_trips;
SELECT COUNT(*) FROM verified_locations;
SELECT COUNT(*) FROM verified_location_checks;
SHOW CREATE TABLE saved_trips;
```

Chỉ chạy khi schema đúng, không có bảng và FK checks bằng 1. Kỳ vọng 0, 0, 84, 28. Script tạo bốn bảng cần cho ứng dụng. 070 đã có FK fk_saved_trips_user RESTRICT cho DELETE và UPDATE. 071 chỉ INSERT địa điểm và bằng chứng OSM trong giao dịch. Giữ ghi công và xem [ODbL](https://www.openstreetmap.org/copyright) trước phân phối. Không chạy lại seed trên schema có dữ liệu. Không nhập dump Laragon.

Cấp travel_app từ mạng backend, mật khẩu ngẫu nhiên, yêu cầu TLS. users chỉ SELECT, INSERT. saved_trips thêm DELETE. verified_locations và verified_location_checks chỉ SELECT, INSERT, UPDATE. SHOW GRANTS để kiểm tra. Không cấp DDL hoặc GRANT OPTION. Không để thông tin quản trị trong app.

**Schema cũ** chỉ khi có yêu cầu riêng. Kiểm InnoDB, INT cùng dấu, index user_id, chưa có FK tương đương, 0 ID khác NULL không có chủ. Dừng ghi, chụp snapshot, thử khôi phục rồi mới cân nhắc 061_up.sql. 061_down.sql chỉ gỡ FK của lần nâng cấp đó. Không áp dụng cặp 061 lên schema tạo mới.

**Backup và rollback**. Trước thay đổi, tạo snapshot riêng và dump bằng mysqldump --single-transaction --no-tablespaces --set-gtid-purged=OFF với thông tin kết nối an toàn. Mã hóa, kiểm SHA-256, lưu ngoài Git có hạn lưu và quyền hạn chế. Khôi phục vào schema khác, nạp theo thứ tự bảng cha trước, giữ kiểm tra FK, đối chiếu DDL, số hàng và dữ liệu. Nếu bootstrap dở dang, dừng và tạo schema trống khác. DDL tự commit. Rollback bằng chuyển app về bản phát hành và schema đã xác minh sau khi đối soát dữ liệu phát sinh. Không ghi đè DB đang chạy.

## 4. Frontend

Root frontend. Mốc đã thử Node 26.13.0. Cài npm ci, kiểm node --test và npm audit. Build npm run build -- --mode staging hoặc npm run build cho production. Publish dist. Biến Vite được chốt lúc build, đổi giá trị phải build lại.

- VITE_API_URL là origin HTTPS Backend không kèm /api vì client đã thêm /api. Với Vercel/Netlify tách backend bắt buộc đặt origin thật. Chỉ dùng / nếu có reverse proxy xử lý /api/ trước fallback SPA. Dev trống sẽ dùng API loopback.
- VITE_TILE_URL là mẫu XYZ HTTPS công khai có {z}, {x}, {y}, không query, thông tin đăng nhập hay token. VITE_TILE_CREDIT là ghi công dạng chữ theo giấy phép. Staging hạn chế truy cập phải chọn nguồn cho phép bản đồ sau đăng nhập hoặc tự phục vụ tile. Không dùng mặc định OSM France cho trang bị khóa. Không đưa khóa riêng vào VITE_.
- Vercel dùng vercel.json, Netlify dùng dist/_redirects. Tài nguyên tĩnh phải ưu tiên trước fallback. Kiểm /favicon.ico, ảnh WebP, refresh /result, /trips, /trips/42 với phiên thử. Không có phiên thì app có thể chuyển trang đăng nhập. API không được trả HTML của SPA.
- Kết thúc TLS tại hosting, kiểm redirect HTTP sang HTTPS, chuỗi chứng chỉ, origin preflight, mixed content, mạng di động, cold start, log và giới hạn tổng. Dùng cùng lớp kiểm soát truy cập cho cả SPA và API, không chỉ ẩn URL.
