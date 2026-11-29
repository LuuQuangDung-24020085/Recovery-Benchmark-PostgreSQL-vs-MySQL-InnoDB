# Kết quả thực nghiệm PostgreSQL và MySQL/InnoDB

Bộ công bố gồm 36 lượt đạt: baseline, CR01–CR04 và PITR01; mỗi mục ba lượt trên mỗi hệ. Đây là tập lượt được chọn trong gói số liệu, không phải toàn bộ lịch sử thử nghiệm.

## Nội dung

- `BANG_TRUNG_BINH.csv`: trung bình cộng theo hệ/kịch bản. Xem cột unit; thời gian ở bảng này là giây dù tên metric gốc có hậu tố `_ms`.
- `CHI_TIET_BASELINE.csv`: sáu lượt baseline; độ trễ là ms, thông lượng là yêu cầu/giây. MySQL dùng lượt gốc 3–5.
- `CHI_TIET_CRASH_PITR.csv`: ba mươi lượt crash/PITR; trường `_ms` là mili giây, giữ độ chính xác trước làm tròn.
- `DBMS_ket_qua.zip`: 36 bản tóm tắt, giải thích từng lượt và 685 tệp minh chứng gốc đã phân loại. Giải nén vào thư mục riêng, mở `results/processed/selected-36-trials/GIAI_THICH_36_LUOT.md`.
- `SHA256SUMS.txt`: checksum các file kèm theo.

## Điều kiện và giới hạn

Baseline 60 giây, warm-up riêng 0, SF1, một terminal, SERIALIZABLE, batch128, rate100; reset/kiểm seed theo quy trình. CR04 dùng các offset 60/120/180 giây tính từ UPDATE đầu tiên quan sát được. CR01 hoàn tác ở cả hai hệ. CR02 PostgreSQL hoàn tác, MySQL commit; cả hai là trạng thái nguyên tử hợp lệ trong cửa sổ chưa ACK. CR03 giữ giao dịch đã xác nhận.

RTO crash đo từ trước SIGKILL đến SELECT 1 thành công, gồm restart. PITR01 bao quanh restore/replay/promotion và kiểm chứng; không gồm chuẩn bị nguồn/backup. PostgreSQL dùng backup vật lý+WAL; MySQL dùng dump SQL+binlog. Startup đích PostgreSQL nằm trong replay; đích MySQL rỗng được khởi động trước restore. Cửa sổ COMMIT và chính sách tài nguyên PITR có khác biệt được ghi trong gói.

PITR02 không thuộc tập này. RPO toàn workload chưa đo; null/ô trống không có nghĩa bằng 0. Không kèm seed SQL, backup thực, WAL/binlog nhị phân hoặc JAR. CSV dùng UTF-8 BOM và dấu chấm thập phân. Cấu hình XML trong gói có marker che mật khẩu.

## Tên file và kiểm chứng

Bộ công bố nằm ở `results/published/benchmark-results/`, không dùng ngày tháng trong tên. ZIP cũng đã chuẩn hóa tên file/thư mục; dấu thời gian sự kiện và số liệu vẫn được giữ. Dùng `SHA256SUMS.txt` cho các file ngoài ZIP, `SHA256SUMS.csv` ở gốc ZIP cho nội dung bên trong. Manifest nguồn trong ZIP được giữ riêng để truy vết, không dùng thay manifest của bản công bố.
