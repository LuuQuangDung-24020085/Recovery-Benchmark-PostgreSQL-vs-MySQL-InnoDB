# Cấu hình BenchBase

Thư mục chỉ giữ cấu hình workload, không giữ script thực thi, source BenchBase hay JAR.

| File | Vai trò |
|---|---|
| `configs/postgres/smallbank_baseline.xml` | Mẫu PostgreSQL 60 giây; thông tin kết nối được đọc từ distribution khi chạy |
| `configs/mysql/smallbank_baseline.xml` | Mẫu MySQL baseline 60 giây |
| `configs/mysql/smallbank_crash.xml` | Mẫu MySQL CR04 300 giây |
| Các `.gitkeep` | Giữ khung thư mục; không bắt buộc khi đã có XML |

Ba XML dùng SF1, một terminal, SERIALIZABLE, batch 128, mức tải 100 và cùng thứ tự/tỷ lệ sáu nghiệp vụ. PostgreSQL CR04 dùng mẫu baseline và đổi thời lượng lúc chạy, nên không cần XML crash riêng.

Mã thực thi: [PostgreSQL](../scripts/postgres/README.md), [MySQL](../scripts/mysql/README.md), [kiểm tra/build chung](../scripts/common/README.md). Distribution/JAR được cài riêng ngoài repository. Chỉ commit cấu hình mẫu; không điền mật khẩu thật vào XML được theo dõi.
