# Phần 7.1 · Chuẩn bị hosting · 28/12/2026

**Đã thử cấu hình staging tại localhost Windows. Chưa triển khai website.** Chỉ nên tiến tới thử nghiệm giới hạn sau khi chốt nguồn tile, kiểm soát truy cập, TLS MySQL và các mục trong HOSTING_DEPLOYMENT_CHECKLIST.md.

## Mã nguồn và Git

Đối chiếu báo cáo nghiệm thu cuối, Phần 6.1, bảo mật MySQL 6.2, checklist và FINAL_UPDATED_SYSTEM_TEST_CASES.csv. Git trên main theo dõi origin/main, có nhiều thay đổi chưa commit từ trước và chỉ 26 file tracked ở thời điểm kiểm tra. Không suy ra trạng thái private của repo từ remote. Không reset, commit, tạo repo hoặc push. Rà cả file chưa track trước phát hành, đặc biệt app/data, services, tests, ảnh có giấy phép và cấu hình mới.

Đã quét 313 đối tượng Git khả dụng của 45 commit trên các ref local và mã làm việc không bị ignore. So khớp khóa thật hiện hành, mật khẩu DB và mẫu Google, GitHub, JWT, DSN, khóa riêng. Chỉ thấy mẫu giả trong backend/.env.example và backend/tests/test_production.py. Không phát hiện khớp bí mật hiện tại trong bundle hoặc lịch sử đã quét. Không loại trừ khóa cũ không khớp mẫu, file ngoài phạm vi hoặc ref chưa tải. Nếu có nghi ngờ phải thu hồi và xoay bí mật trước push. Không sửa lịch sử.

|Tệp Phần 7.1|Thay đổi|
|---|---|
|.gitignore|Bỏ qua log, cache, khóa, dữ liệu, ảnh, báo cáo thử, backup. Cho phép cụ thể các migration và tài liệu hosting.|
|backend/app/settings.py, app/database.py, requirements.txt|Staging dùng bảo vệ như production, không tự đọc .env dev khi APP_ENV hosted được inject, TLS có xác minh cho DB xa, PyMySQL từ 1.2.3.|
|backend/start.py, backend/.env.example, backend/tests/test_production.py|Điểm chạy host, cấu hình mẫu và hai test mới.|
|backend/migrations/070_schema.sql, 071_reference.sql|Schema sạch và dữ liệu tham chiếu OSM, không chứa tài khoản hoặc lịch.|
|frontend/.env.example, vite.config.mjs, src/components/MapView.jsx|Giới hạn biến client, cấu hình endpoint và ghi công tile. Giữ nguyên DOM Fullscreen và thuật toán tuyến đường.|
|frontend/vercel.json, public/_redirects|Fallback SPA cho hai nền tảng.|
|HOSTING_*.md|Báo cáo, hướng dẫn, so sánh chi phí và checklist.|

## Kiểm thử

- Windows, Python 3.14.10, Node 26.13.0, Vite 6.4.6. pip check đạt trong venv sẵn có. Backend **293/293**, gồm 291 cũ và 2 test staging/TLS, compileall app tests start.py thành công.
- npm ci từ bản sao sạch có lockfile, 103 gói. Frontend **33/33**, npm audit 0. Build staging và production thành công, dist có favicon, redirect và ảnh. npm cảnh báo script esbuild, Vite bỏ qua use client của React Router. Xác minh JS lần cuối bằng đọc bundle sau lỗi biểu thức tìm kiếm trên PowerShell. Staging dùng origin mẫu HTTPS, tile mẫu đã đi vào bundle, build mặc định dùng /, không tìm thấy bí mật hiện hành hoặc địa chỉ API dev. Thư viện có thể chứa chuỗi localhost nội bộ.
- Máy chính chỉ đọc qua travel_app@localhost. 84 địa điểm, 28 xác minh, 5 người dùng, 12 lịch, 3 NULL, 0 tham chiếu sai. FK RESTRICT hai chiều và quyền hạn chế 4 bảng còn nguyên. Không cấp quyền hoặc chạy SQL migration trên máy chính.
- MySQL 8.4.3 cách ly cổng 33629. Khởi tạo mới từ hai script, 84/28 bản ghi tham chiếu, 0 người dùng, 0 lịch. Không dùng backup riêng tư. Chạy start.py staging với PORT riêng, health ok. API localhost với hai tài khoản thử, JWT, tạo lịch demo khi mô phỏng dịch vụ ngoài không khả dụng, lưu, xem, xóa, từ chối truy cập chéo, từ chối ID mồ côi 1452. Rollback giao dịch thử, còn 0/0. Đã dừng máy thử. Chưa kiểm thử qua Internet hoặc Gemini trả phí.
- Chrome headless 390px với lịch Trà Vinh → Đà Lạt sinh từ danh mục thật trong DB sạch, không dùng lịch người dùng. /result dùng sessionStorage, /trips/42 dùng phản hồi chi tiết phát lại tại localhost. Mỗi trang tải 6 ô nền thật, 4 marker/nhóm và 18 đường SVG tại khung quan sát. Mở rộng, chọn ngày, căn điểm, thu nhỏ, giữ instance, không tràn ngang, không lỗi JS và không gọi thêm OSRM/Nominatim/Overpass do đổi chế độ. Sau khi bổ sung cấu hình tile, thử lại nguồn mặc định trên /result thành công. Endpoint tile tùy chọn chỉ thử build. Không coi việc tải được là giấy phép dùng sau đăng nhập.
- Kiểm tên file import tương đối frontend, build và UTF-8 trên Windows. Không tìm thấy Docker CLI, WSL chỉ hiện hướng dẫn. Chưa chạy Linux, HTTPS hosting, proxy thật, MySQL Cloud hay chứng chỉ TLS từ xa. Không cài phần mềm hệ thống. Kiểm tra CORS bằng test cấu hình, chưa thử preflight trên miền thật.

## Dịch vụ bên ngoài

Đối chiếu tài liệu ngày 28/12/2026. Backend hiện đặt mục tiêu mềm 30 giây, mạng 27 giây, Gemini 14 giây. Giới hạn mỗi lịch là Gemini 5, Nominatim 6, Overpass 4, OSRM 5. Cache geocode thành công và đường đi 6 giờ trong tiến trình. Khi lỗi, dùng danh mục, ước tính có nhãn hoặc báo thiếu, có thể trả 503 nếu lịch không đạt. Không thay đổi hạn mức.

- **[Chính sách Nominatim công cộng](https://operations.osmfoundation.org/policies/nominatim/)** tối đa 1 yêu cầu/giây cho toàn ứng dụng. Nhận diện bằng User-Agent, ghi công, cache, không tự động hoàn thành hoặc thu thập hàng loạt. Chủ ứng dụng phải chủ động chấp nhận trách nhiệm sử dụng. Không gửi thông tin riêng tư. Hiện nghỉ 1,1 giây theo tiến trình, timeout kết nối/đọc 3/5 giây. Phải có phương án đổi dịch vụ qua proxy hoặc cấu hình trước mở rộng.
- [Overpass](https://dev.overpass-api.de/overpass-doc/en/preface/commons.html) khuyến nghị khoảng 10.000 yêu cầu và dưới 1 GB/ngày cho máy công cộng của họ, không phải cam kết cho mọi mirror. Trong mã có khóa, khoảng cách 1,1 giây và cooldown. Tôn trọng 429/Retry-After. Không chia tải để né hạn mức.
- [OSRM demo](https://github.com/Project-OSRM/osrm-backend/wiki/Demo-server) và [đơn vị vận hành](https://routing.openstreetmap.de/about.html) giới hạn thử nghiệm phi thương mại hợp lý, tối đa 1 yêu cầu/giây, không SLA. Mã chờ 1 giây cho host demo, timeout 3/6 giây. Chuyển OSRM_URL nếu tải thực vượt phạm vi.
- [Gemini](https://ai.google.dev/gemini-api/docs/rate-limits) áp hạn mức theo project, model và cấp sử dụng. Kiểm tra số liệu thực trong AI Studio về request, token, ngày và chi tiêu. Không suy ra quyền miễn phí từ API key.
- **[OSM France](https://www.openstreetmap.fr/usage/)** yêu cầu truy cập bản đồ công khai, lưu lượng vừa phải. Trang lịch đã lưu và staging khóa truy cập không đáp ứng điều kiện công khai. Phải đổi nguồn hoặc có chấp thuận riêng. [Quy tắc tile OSMF](https://operations.osmfoundation.org/policies/tiles/) áp dụng host chuẩn khác, không thay thế chính sách OSM France. Hiển thị ghi công, giữ cache, không tải trước hàng loạt.

Khóa và cache trong một worker không bảo vệ tổng lưu lượng nhiều tiến trình. Endpoint tạo lịch hiện công khai. Đề xuất giới hạn nhóm thử tại gateway, một worker, hàng đợi ngắn, hạn mức tổng theo dịch vụ và theo người/IP, cảnh báo chi phí, trả 429 khi quá tải. Không dùng CORS thay xác thực. Không đưa API ra Internet khi chưa kiểm soát được truy cập trực tiếp.

## Đối chiếu bốn ca chưa đạt

Đọc tiêu chí FINAL_UPDATED_SYSTEM_TEST_CASES.csv, đo lại từng tuyến live một lần bằng validate_performance.measure với bộ 12 tuyến cũ, mỗi chuyến 2 người, ô tô và 10 triệu. Chặn SQL ghi, không gọi Gemini. Cả 12 trả 200. Thời gian xử lý trung bình khoảng 8,85 giây, cao nhất 21,83 giây. Đây là phép đo tuần tự trên Windows, chưa đo cold start hay tải đồng thời. Các mức timeout công bố của Railway và Render đủ cho mẫu này nếu kết nối và dịch vụ hoạt động bình thường. Bộ offline 12/12 HTTP 200, không thay cho thử live.

|Mã|Tiêu chí|Kết quả 7.1|
|---|---|---|
|DB-46|Mọi lịch có chủ|Không đạt. 9 có chủ, 3 NULL vẫn cách ly.|
|MAP-41|Không còn chặng chưa rõ Huế → Đà Nẵng|Không đạt. 35/36 điểm có tọa độ, 2 chặng chưa rõ.|
|AI-42|Đủ khung bữa trong 12 lịch|Không đạt. Cao Bằng và Hà Giang mỗi lịch thiếu 1 bữa.|
|COST-45|Cả 12 dự toán đầy đủ|Không đạt. 3/12 gồm Đà Lạt, Ninh Bình và Hội An. Chín lịch còn 1–8 khoản chưa rõ mỗi lịch.|

Giữ nguyên mốc 476/485 của Phần 6.2. Không chạy lại toàn bộ 485 ca và không thay đổi tiêu chí. Không suy ra tiến bộ thuật toán từ thay đổi số lượng dự toán đủ.

## Quyết định và bàn giao

Ưu tiên Vercel Hobby và Railway cho đợt thử cá nhân sau khi kiểm tra điều kiện. Dự phòng Netlify và Render với MySQL hỗ trợ TLS. Xem HOSTING_OPTIONS_COMPARISON.md để biết chi phí, thẻ và nguồn. Lệnh build, start, biến môi trường, SQL và rollback ở HOSTING_CONFIGURATION_GUIDE.md. HOSTING_DEPLOYMENT_CHECKLIST.md liệt kê trách nhiệm tiếp theo. Chưa đủ điều kiện production, chưa chuyển sang Phần 7.2.
