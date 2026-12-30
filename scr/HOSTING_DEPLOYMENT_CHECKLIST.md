# Checklist bàn giao · Phần 7.1

## Hoàn thành trên Windows

- [x] Kiểm tra nhánh Git hiện tại, file đang theo dõi, lịch sử khả dụng, quy tắc bỏ qua bí mật và bằng chứng kiểm thử. Không commit hoặc push.
- [x] Kiểm tra MySQL chính qua travel_app bằng truy vấn đọc. Giữ nguyên dữ liệu và quyền hiện có.
- [x] Thử tạo schema mới bằng 070 và 071 trong MySQL riêng. Xác nhận 84 địa điểm, 28 bản ghi xác minh, 0 tài khoản, 0 lịch trước test.
- [x] FastAPI staging dùng PORT và tài khoản hạn quyền. Kiểm health, JWT, luồng API, FK, cấu hình TLS client và CORS bằng test cục bộ.
- [x] Backend 293/293, frontend 33/33, compileall, pip check, npm ci sạch, npm audit, hai chế độ build. Có fallback SPA, favicon và bundle ảnh.
- [x] Chrome tải tile thật, thay đổi ngày và chế độ Fullscreen trên dữ liệu địa điểm thật. Không xuất lịch người dùng.

## Phần 7.2 cần quyết định và thực hiện riêng

1. [ ] Chọn chủ repo và kiểm tra quyền riêng tư GitHub, remote, quyền của ứng dụng hosting. Rà soát staged diff, thêm đủ file chưa track và thử checkout sạch. Không push dữ liệu cá nhân hoặc khóa.
2. [ ] Chọn nhà cung cấp, vùng gần người thử và ngân sách trần sau khi kiểm tra điều kiện tài khoản, thẻ, egress, volume và chi phí dịch vụ ngoài. Không bật tự động mua thêm hạn mức.
3. [ ] Chọn nguồn tile được phép cho bản đồ có đăng nhập, ghi công đầy đủ, khai báo VITE_TILE_URL và VITE_TILE_CREDIT. Chốt quyền sử dụng Nominatim, Overpass và OSRM. Đặt lớp truy cập hạn chế cho cả API và SPA, giới hạn tổng mọi replica và từng tài khoản/IP, chặn truy cập trực tiếp bỏ qua proxy.
4. [ ] Thử Linux sạch Python, Node, UTF-8, chữ hoa thường, dependency và runtime. Khóa bộ phiên bản đã thử. Kiểm tra mạng outbound, RAM, CPU và chi phí khi tải thật.
5. [ ] Tạo DB thử riêng, xác nhận MySQL TLS có CA và hostname hợp lệ, sao lưu volume, thử khôi phục, chạy hai script trên schema trống và kiểm tra SHOW GRANTS. Dùng tài khoản runtime khác tài khoản migration.
6. [ ] Tạo bí mật riêng qua host, cấu hình CORS và URL API, không sao chép .env dev. Thử health, lỗi 5xx, log đã lọc, JWT hết hạn, đăng ký, CRUD A/B và đăng xuất.
7. [ ] Xác minh tên miền, HTTPS thật, proxy headers, redirect, preflight, mixed content, tải lại đường dẫn sâu, Fullscreen Map, Safari, điện thoại vật lý và mạng chậm. Thử staging riêng với Gemini hợp lệ nếu được duyệt.
8. [ ] Đo cold start, p95, tải đồng thời, 429 và lỗi upstream. Chốt cảnh báo chi phí, phương án phục hồi phiên bản app và DB. Rà lại DB-46, MAP-41, AI-42 và COST-45 trước mọi quyết định production.

Chưa triển khai hoặc đăng ký bất kỳ dịch vụ nào. Đọc HOSTING_CONFIGURATION_GUIDE.md trước khi thao tác.
