# Môi trường Docker

| File | Vai trò |
|---|---|
| `postgres/Dockerfile` | Dựa trên PostgreSQL17, chuẩn bị `/wal-archive` với quyền phù hợp |
| `mysql/Dockerfile` | Dựa trên MySQL8.4, chép cấu hình recovery vào image |
| `mysql/conf/my.cnf` | Binlog ROW/FULL, sync_binlog=1, flush redo khi commit và doublewrite |
| `mysql-binlog-tools/Dockerfile` | Image mysqlbinlog riêng để kiểm tra/phát lại nhật ký |
| `*/conf/.gitkeep`, `*/init/.gitkeep` | Khung thư mục; các thư mục init hiện chưa được mount để tự nạp seed |

File [docker-compose.yml](../docker-compose.yml) ở gốc khai báo hai dịch vụ, cổng localhost, named volume, mạng, healthcheck và giới hạn tài nguyên chính. Tham số WAL PostgreSQL được truyền trong Compose, không nằm trong thư mục `postgres/conf/` trống.

`dbms-postgres` dùng cổng5434; `mysql-db` dùng cổng3307. Giới hạn mặc định container chính là2 CPU/2 GiB. Nguồn/đích PITR riêng được tạo bởi script, có chính sách tài nguyên riêng. Mật khẩu thực lấy từ `.env`; file đó không đưa lên Git.

Đưa Dockerfile, `my.cnf`, Compose và cấu hình mẫu lên Git. Không đưa image, dữ liệu volume, backup hay WAL/binlog sinh ra vào repository.
