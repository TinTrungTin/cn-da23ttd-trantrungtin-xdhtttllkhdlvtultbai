# AI Travel Planner

## Hệ thống trợ lý lập kế hoạch du lịch và tối ưu lịch trình bằng AI

**Đồ án chuyên ngành Công nghệ thông tin**  
**Cập nhật:** 30/12/2026  
**Trạng thái:** Đang hoàn thiện, kiểm thử và chuẩn bị báo cáo.

## Thông tin đồ án

| Nội dung | Thông tin |
| --- | --- |
| **Tên đề tài** | Hệ thống trợ lý lập kế hoạch du lịch và tối ưu lịch trình bằng AI |
| **Loại đồ án** | Đồ án chuyên ngành Công nghệ thông tin |

### Thông tin sinh viên thực hiện

| Nội dung | Thông tin |
| --- | --- |
| **Họ và tên** |Trần Trung Tín |
| **Mã số sinh viên** |110123186 |
| **Lớp** |DA23TTD |
| **Gmail** |trantrungtintv2021@gmail.com |
| **Số điện thoại** |0394844943 |

### Thông tin giảng viên hướng dẫn

| Nội dung | Thông tin |
| --- | --- |
| **Họ và tên giảng viên** |Nguyễn Khắc Quốc |
| **Học hàm / Học vị** |Thạc Sĩ |

## 1. Giới thiệu đề tài

AI Travel Planner là ứng dụng web hỗ trợ người dùng lập kế hoạch du lịch theo điểm đến, số ngày, ngân sách và nhu cầu cá nhân. Hệ thống sử dụng trí tuệ nhân tạo để đề xuất lịch trình, kết hợp xử lý dữ liệu địa điểm và tuyến đường nhằm sắp xếp các hoạt động tham quan, ăn uống, nghỉ ngơi và di chuyển một cách hợp lý.

Thay vì phải tìm kiếm thông tin từ nhiều nguồn và tự xây dựng lịch trình, người dùng có thể nhập các yêu cầu cơ bản để nhận được kế hoạch du lịch theo từng ngày, xem thông tin chi phí dự kiến, theo dõi địa điểm trên bản đồ và lưu lại lịch trình để sử dụng sau.

### Mục tiêu

- Hỗ trợ người dùng tạo lịch trình du lịch phù hợp với thời gian, ngân sách và sở thích.
- Ứng dụng Google Gemini AI vào quá trình đề xuất nội dung lịch trình.
- Sắp xếp các hoạt động theo thời gian, vị trí và điều kiện di chuyển.
- Trình bày thông tin lịch trình rõ ràng, có thể theo dõi trên bản đồ.
- Xây dựng hệ thống web có khả năng lưu trữ, quản lý và truy xuất lịch trình.

## 2. Các chức năng của hệ thống

| Chức năng | Mô tả |
| --- | --- |
| Đăng ký, đăng nhập | Hỗ trợ tạo tài khoản và xác thực người dùng. |
| Tạo lịch trình bằng AI | Tiếp nhận yêu cầu chuyến đi và đề xuất kế hoạch theo từng ngày. |
| Tối ưu lịch trình | Xử lý thứ tự tham quan, thời gian hoạt động, di chuyển và nghỉ ngơi. |
| Dự kiến chi phí | Tổng hợp chi phí dự kiến, hỗ trợ đối chiếu với ngân sách chuyến đi. |
| Bản đồ và tuyến đường | Hiển thị địa điểm, tọa độ và thông tin tuyến đường khi dịch vụ bản đồ được cấu hình. |
| Lưu lịch trình | Lưu thông tin chuyến đi vào cơ sở dữ liệu để xem lại. |
| Xem chi tiết lịch trình | Hiển thị lịch trình đã tạo hoặc đã lưu theo từng ngày. |
| Quản lý lịch trình đã lưu | Xem danh sách và xóa lịch trình không còn cần thiết. |

Chi phí, giờ mở cửa, thời gian di chuyển và thông tin do AI đề xuất có tính tham khảo; cần kiểm tra điều kiện thực tế trước chuyến đi.

## 3. Công nghệ sử dụng

| Thành phần | Công nghệ | Vai trò |
| --- | --- | --- |
| Frontend | ReactJS, Vite, JavaScript, CSS | Xây dựng giao diện và tương tác người dùng. |
| Backend | Python, FastAPI | Xử lý nghiệp vụ và cung cấp REST API. |
| Cơ sở dữ liệu | MySQL, SQLAlchemy, PyMySQL | Lưu trữ và truy xuất dữ liệu hệ thống. |
| Trí tuệ nhân tạo | Google Gemini API | Tạo nội dung lịch trình du lịch. |
| Bản đồ | Google Maps API, các dịch vụ xử lý tọa độ và tuyến đường | Xác định vị trí, hỗ trợ hiển thị bản đồ và xử lý tuyến đường. |
| Công cụ phát triển | Visual Studio Code, Git, GitHub, Laragon | Lập trình, quản lý mã nguồn và chạy MySQL cục bộ. |

## 4. Quy trình hoạt động

1. Người dùng nhập thông tin chuyến đi: điểm đến, thời gian, ngân sách và nhu cầu.
2. Frontend gửi yêu cầu đến Backend thông qua REST API.
3. Backend xử lý yêu cầu và gọi Gemini AI để đề xuất lịch trình.
4. Hệ thống xử lý dữ liệu địa điểm, thời gian, chi phí và tuyến đường để hoàn thiện lịch trình.
5. Frontend hiển thị kế hoạch từng ngày, chi phí dự kiến và bản đồ (nếu đã cấu hình dịch vụ bản đồ).
6. Người dùng có thể lưu, xem lại hoặc xóa lịch trình.

## 5. Cấu trúc repository

```text
repository/
├── README.md                 # Giới thiệu và hướng dẫn đồ án
├── thesis/                   # Báo cáo và tài liệu đồ án
└── scr/                      # Mã nguồn hệ thống
    ├── backend/              # Backend FastAPI
    │   ├── app/
    │   │   ├── routers/      # Các nhóm API
    │   │   ├── services/     # Xử lý AI và nghiệp vụ
    │   │   └── settings.py   # Đọc và kiểm tra cấu hình
    │   ├── migrations/       # Câu lệnh cập nhật cơ sở dữ liệu
    │   ├── tests/            # Mã kiểm thử
    │   ├── requirements.txt  # Thư viện Python
    │   └── start.py          # Tệp khởi động backend
    ├── frontend/             # Frontend ReactJS
    │   └── src/              # Mã nguồn giao diện
    ├── .gitignore            # Loại trừ tệp cục bộ và thông tin nhạy cảm
    ├── README.md             # Hướng dẫn kỹ thuật của mã nguồn
    └── HOSTING_CONFIGURATION_GUIDE.md
```

**Tài liệu liên quan:** [Mã nguồn](scr/) · [Báo cáo đồ án](thesis/) · [Hướng dẫn kỹ thuật](scr/README.md) · [Cấu hình triển khai](scr/HOSTING_CONFIGURATION_GUIDE.md)

## 6. Hướng dẫn cài đặt và chạy hệ thống

Hướng dẫn dưới đây áp dụng cho môi trường phát triển trên Windows, sử dụng Terminal PowerShell trong Visual Studio Code.

### 6.1. Chuẩn bị môi trường

- Git.
- Python 3 và pip (chọn phiên bản tương thích với thư viện trong `requirements.txt`).
- Node.js và npm (chọn phiên bản tương thích với cấu hình `package.json` của frontend).
- MySQL (có thể sử dụng Laragon để chạy trên máy cá nhân).
- Google Gemini API Key để sử dụng chức năng tạo lịch trình bằng AI.
- Google Maps API Key nếu sử dụng các chức năng bản đồ tương ứng.

### 6.2. Tải mã nguồn

Mở Terminal tại thư mục muốn lưu dự án và chạy:

```powershell
git clone https://github.com/TinTrungTin/cn-da23ttd-trantrungtin-xdhtttllkhdlvtultbai.git
cd cn-da23ttd-trantrungtin-xdhtttllkhdlvtultbai\scr
```

### 6.3. Chuẩn bị cơ sở dữ liệu

1. Mở Laragon và khởi động dịch vụ MySQL.
2. Tạo cơ sở dữ liệu cho ứng dụng, ví dụ:

```sql
CREATE DATABASE IF NOT EXISTS travel_planner
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;
```

3. Đối chiếu hướng dẫn trong [README của mã nguồn](scr/README.md) và thư mục [migrations](scr/backend/migrations/) để thiết lập cấu trúc bảng và dữ liệu tham chiếu.

   Các tệp `070_schema.sql` và `071_reference.sql` là những tệp migration hiện có; kiểm tra nội dung, điều kiện áp dụng và thứ tự thực hiện trước khi nhập vào cơ sở dữ liệu. Không tự động chạy các tệp migration cũ hoặc rollback trên cơ sở dữ liệu đang sử dụng.
4. Ghi nhận tên cơ sở dữ liệu, cổng MySQL, tên tài khoản và mật khẩu để cấu hình Backend.

### 6.4. Cài đặt và chạy Backend

Tại thư mục `scr`, mở Terminal thứ nhất:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Tạo tệp `backend/.env` nếu chưa có. Có thể sử dụng tệp `.env.example` nếu phiên bản mã nguồn chứa tệp mẫu; nếu không, tạo tệp `.env` trực tiếp bằng VS Code. Ví dụ cấu hình cục bộ:

```dotenv
APP_ENV=development
DATABASE_URL=mysql+pymysql://YOUR_DB_USER:YOUR_DB_PASSWORD@127.0.0.1:3306/travel_planner
JWT_SECRET_KEY=REPLACE_WITH_A_RANDOM_SECRET
GEMINI_API_KEY=YOUR_GEMINI_API_KEY
GEMINI_MODEL=auto
GOOGLE_MAPS_SERVER_KEY=YOUR_GOOGLE_MAPS_SERVER_KEY
```

- Thay các giá trị mẫu bằng thông tin của môi trường chạy thực tế.
- Mật khẩu MySQL có ký tự đặc biệt cần được URL-encode đúng cách trong `DATABASE_URL`.
- Có thể tạo giá trị ngẫu nhiên cho `JWT_SECRET_KEY` bằng lệnh:

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
```

- Kiểm tra các biến bắt buộc và chế độ chạy trong `app/settings.py` và hướng dẫn kỹ thuật hiện hành. Không đưa giá trị bí mật thật vào GitHub.

Khởi động Backend FastAPI:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Nếu bản mã nguồn hiện tại sử dụng `start.py` làm điểm khởi động riêng, thực hiện theo [hướng dẫn kỹ thuật](scr/README.md) của dự án thay cho lệnh trên.

Địa chỉ thường dùng khi chạy cục bộ:

- Backend: http://127.0.0.1:8000
- Tài liệu API: http://127.0.0.1:8000/docs (nếu tài liệu mặc định của FastAPI được bật).

Giữ Terminal Backend đang chạy trong khi sử dụng hệ thống.

### 6.5. Cài đặt và chạy Frontend

Mở Terminal thứ hai tại thư mục `scr`:

```powershell
cd frontend
npm install
```

Nếu sử dụng Google Maps trên giao diện, tạo tệp `frontend/.env` hoặc cấu hình theo tệp mẫu của dự án:

```dotenv
VITE_GOOGLE_MAPS_API_KEY=YOUR_GOOGLE_MAPS_BROWSER_KEY
```

Chỉ sử dụng khóa dành cho trình duyệt đã giới hạn theo website và API cần thiết; tuyệt đối không đặt Gemini API Key, khóa máy chủ hoặc mật khẩu cơ sở dữ liệu vào biến `VITE_`.

Khởi chạy Frontend:

```powershell
npm run dev
```

Mở địa chỉ do Vite hiển thị trên Terminal (thường là http://127.0.0.1:5173).

**Lưu ý:** Để sử dụng đầy đủ các chức năng, cần duy trì MySQL, Backend và Frontend hoạt động đồng thời. Khi thay đổi cấu hình `.env`, khởi động lại dịch vụ liên quan.

## 7. Hướng dẫn sử dụng

1. Truy cập giao diện AI Travel Planner.
2. Đăng ký hoặc đăng nhập khi chức năng yêu cầu tài khoản.
3. Chọn chức năng tạo lịch trình, điền các thông tin chuyến đi theo biểu mẫu.
4. Tạo lịch trình bằng AI và chờ hệ thống xử lý.
5. Xem kế hoạch theo từng ngày, địa điểm, thời gian và chi phí dự kiến.
6. Xem thông tin bản đồ và tuyến đường nếu đã cấu hình API tương ứng.
7. Lưu lịch trình, mở lại từ danh sách đã lưu hoặc xóa khi không còn sử dụng.

## 8. Kiểm thử và đánh giá

Mã kiểm thử được tổ chức tại [`scr/backend/tests/`](scr/backend/tests/), tập trung vào chức năng xác thực, tạo lịch trình, ngân sách, thời gian, xử lý địa điểm, tuyến đường và khả năng ổn định của hệ thống.

Các nội dung cần kiểm tra khi cập nhật đồ án:

- Đăng ký, đăng nhập và xác thực dữ liệu đầu vào.
- Tạo lịch trình phù hợp với số ngày, ngân sách và các lựa chọn của người dùng.
- Kiểm tra trùng lặp địa điểm, thứ tự hoạt động, thời gian tham quan và di chuyển.
- Kiểm tra chi phí và kết quả hiển thị trên bản đồ.
- Kiểm tra lưu, xem lại và xóa lịch trình.
- Kiểm tra cách xử lý khi API hoặc cơ sở dữ liệu gặp lỗi.

Sử dụng cơ sở dữ liệu kiểm thử riêng, thực hiện các bài kiểm thử theo hướng dẫn mã nguồn và cập nhật kết quả thực tế vào báo cáo. Việc có mã kiểm thử không đồng nghĩa tất cả trường hợp kiểm thử đã đạt.

## 9. Tiến độ thực hiện và nhật ký cập nhật

### Tình trạng hiện tại

- [x] Xác định đề tài, mục tiêu và phạm vi hệ thống.
- [x] Xây dựng cấu trúc Frontend ReactJS và Backend FastAPI.
- [x] Kết nối MySQL và xây dựng chức năng lưu, xem, xóa lịch trình.
- [x] Tích hợp AI tạo lịch trình và xây dựng các thành phần xử lý thời gian, chi phí, địa điểm và tuyến đường.
- [x] Xây dựng mã kiểm thử và tài liệu cấu hình hệ thống.
- [ ] Rà soát và chạy lại các trường hợp kiểm thử trên phiên bản báo cáo.
- [ ] Hoàn thiện, xác minh hướng dẫn cài đặt trên một môi trường mới.
- [ ] Cập nhật báo cáo, hình ảnh minh họa và kết quả đánh giá cuối cùng.

### Nhật ký cập nhật

| Ngày | Nội dung cập nhật | Kết quả / Ghi chú |
| --- | --- | --- |
| 30/12/2026 | Rà soát cấu trúc repository, chuẩn bị mã nguồn trong `scr`, tài liệu trong `thesis` và hướng dẫn README. | Thiết lập tài liệu tổng quan và các bước cài đặt; tiếp tục xác minh trước ngày báo cáo. |

Sau mỗi lần thay đổi chức năng, cấu hình, quy trình cài đặt hoặc kết quả kiểm thử, cập nhật các mục liên quan trong README, bổ sung một dòng vào nhật ký và sửa ngày cập nhật ở đầu tài liệu.

## 10. Hạn chế và hướng hoàn thiện

- Kết quả lịch trình phụ thuộc vào chất lượng dữ liệu địa điểm, phản hồi AI và khả năng truy cập dịch vụ bên ngoài.
- Chi phí, giờ mở cửa và thời gian di chuyển có thể thay đổi theo tình hình thực tế.
- Tiếp tục kiểm thử sự hợp lý của lịch trình, độ chính xác của tọa độ và trải nghiệm sử dụng trên nhiều tình huống chuyến đi.
- Rà soát bảo mật cấu hình, tài liệu cài đặt và khả năng triển khai trước khi báo cáo.

## 11. Quy định quản lý mã nguồn

- Thư mục `scr` lưu mã nguồn; `thesis` lưu báo cáo và tài liệu đồ án.
- Không commit tệp `.env`, khóa API, mật khẩu, bản sao lưu có dữ liệu thật, môi trường ảo Python hoặc `node_modules`.
- Cập nhật README khi thay đổi chức năng hoặc cách cài đặt để người đọc có thể tiếp tục sử dụng và phát triển dự án.
- Mỗi lần commit cần có nội dung mô tả rõ ràng thay đổi đã thực hiện.
