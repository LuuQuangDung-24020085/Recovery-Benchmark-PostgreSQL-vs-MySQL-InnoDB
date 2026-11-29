# Khung thực nghiệm

- `baseline/{postgres,mysql}/`: trạng thái nền SmallBank.
- `crash-recovery/{postgres,mysql}/`: phục hồi sau dừng đột ngột.
- `pitr/{postgres,mysql}/`: phục hồi đến điểm trước thao tác sai.

`.gitkeep` giữ cấu trúc thư mục trên Git. Nhật ký/kết quả từng lượt được giữ cục bộ. Runner mới còn ghi minh chứng ở `results/raw/` hoặc `results/mysql/` theo hướng dẫn; không di chuyển đầu ra cũ vì manifest và bảng tổng hợp có thể tham chiếu đường dẫn gốc.
