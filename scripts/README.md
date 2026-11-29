# Các script thực nghiệm

Tất cả lệnh trong tài liệu chạy từ thư mục gốc repository. Python/Bash chạy trong Ubuntu/WSL khi cần Java hoặc Docker Linux; các file `.ps1` dùng PowerShell. `scripts/` chứa mã nguồn, không chứa seed, backup hoặc kết quả đo.

## Chọn đúng nhóm

| Nhóm | Nội dung | Danh mục |
|---|---|---|
| Dùng chung | Seed, cấu hình, nguồn/runtime BenchBase và đối chiếu dữ liệu | [common](common/README.md) |
| PostgreSQL | Baseline, CR01–CR04, PITR và bộ kiểm chứng ACK phụ trợ | [postgres](postgres/README.md) |
| MySQL/InnoDB | Baseline, CR01–CR04, PITR và công cụ vận hành | [mysql](mysql/README.md) |

## Thứ tự sử dụng

1. Chuẩn bị Docker, cấu hình kết nối riêng, hai distribution BenchBase và seed chung theo [điều kiện trước khi đo](../docs/setup/premeasurement.md).
2. Kiểm tra build/runtime và dữ liệu. Không build/nạp lại chỉ để xem cấu trúc project.
3. Lập kế hoạch với cùng số lượt và offset ở hai hệ; không chạy hai benchmark đồng thời.
4. Thực thi theo [quy trình đối chiếu](../docs/methodology/matched-trials.md), đọc kết quả và minh chứng từng lượt.

Phạm vi đối chiếu chính: baseline, CR01–CR04 và PITR01. PITR02 được giữ như khả năng mở rộng. Không gọi mặc định `all` nếu chỉ muốn phạm vi này.

## Quản lý trên Git

Đưa mã `.py`, `.sh`, `.ps1`, `.sql`, README và `__init__.py` lên Git. `.gitkeep` chỉ giữ khung thư mục; không bắt buộc khi thư mục đã có file. Không thêm `__pycache__`, `.pyc`, JAR, seed SQL, log hay đầu ra đo.

`__init__.py` giúp các file import theo package `scripts.common`, `scripts.postgres` và `scripts.mysql`. `benchbase/` chỉ giữ cấu hình; không còn `benchbase/scripts/`.
