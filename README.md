# Đánh giá cơ chế và khả năng phục hồi dữ liệu của PostgreSQL so với MySQL/InnoDB

Đề tài nghiên cứu cơ chế phục hồi dữ liệu trong hệ quản trị cơ sở dữ liệu, lấy PostgreSQL làm hệ quản trị chính và MySQL/InnoDB làm đối tượng so sánh. Nội dung tập trung vào phục hồi sau khi tiến trình cơ sở dữ liệu dừng đột ngột và phục hồi về một thời điểm trước thao tác xóa nhầm.

## Mục tiêu nghiên cứu

- Phân tích vai trò của WAL/redo log, LSN, checkpoint, MVCC và backup đối với việc phục hồi dữ liệu.
- Xây dựng kịch bản Crash Recovery và Point-in-Time Recovery (PITR) có thể thực hiện lại.
- Đánh giá thời gian phục hồi (RTO), mức mất dữ liệu (RPO) và tính toàn vẹn dữ liệu sau phục hồi.
- Đối chiếu PostgreSQL và MySQL/InnoDB trong điều kiện dữ liệu, tải và cấu hình độ bền tương đương.

## Kịch bản thực nghiệm

| Kịch bản | Cách tạo sự cố | Cơ chế phục hồi | Nội dung kiểm chứng |
|---|---|---|---|
| Crash Recovery | Dừng tiến trình cơ sở dữ liệu đột ngột khi đang xử lý giao dịch | Khởi động lại trên dữ liệu và log hiện có | Các giao dịch đã xác nhận commit, tính nguyên tử của giao dịch và khả năng truy vấn |
| PITR | Xóa dữ liệu và commit sau một mốc phục hồi đã xác định | Khôi phục backup và phát lại log đến target | Dữ liệu tại target được khôi phục; giao dịch sau target được loại khỏi trạng thái phục hồi |

Failover là hướng mở rộng, sử dụng bản sao để chuyển vai trò phục vụ. Cơ chế này được phân biệt với khởi động lại sau crash và khôi phục backup đến target.

## Tổ chức mã nguồn

| Đường dẫn | Nội dung |
|---|---|
| `docker-compose.yml` | Khởi tạo dịch vụ PostgreSQL và các volume |
| `docker/postgres/` | Dockerfile và thư mục cấu hình PostgreSQL |
| `docker/mysql/` | Thư mục dành cho cấu hình MySQL/InnoDB |
| `benchbase/` | Thư mục dành cho cấu hình và lệnh chạy BenchBase |
| `scripts/postgres/recovery.py` | Điều phối kiểm tra đầu vào, backup, Crash Recovery và PITR |
| `tests/postgres/` | Kiểm thử logic và kiểm thử tích hợp PostgreSQL |
| `experiments/` | Nhật ký và bằng chứng của từng lần thực nghiệm |
| `results/` | Dữ liệu đầu ra của benchmark |
| `evaluation/` | Thư mục dành cho tổng hợp và so sánh kết quả |
| `docs/` | Tài liệu thiết lập và vận hành |

## Môi trường PostgreSQL

Dịch vụ PostgreSQL sử dụng image thuộc phiên bản major 17, container `dbms-postgres` và cổng `127.0.0.1:5434`. Dữ liệu và WAL archive được lưu trên hai named volume riêng. Cấu hình WAL và độ bền được khai báo trong Compose.

Tạo file `.env` theo `.env.example`, thiết lập `POSTGRES_DB`, `POSTGRES_USER` và `POSTGRES_PASSWORD`, sau đó khởi động:

```powershell
docker compose up -d --build postgres
```

Bộ thực nghiệm yêu cầu dữ liệu SmallBank đã được tạo và nạp bằng BenchBase trong các bảng `public.accounts`, `public.checking` và `public.savings`. Lệnh recovery không thực hiện bước nạp dữ liệu này.

## Thực hiện recovery PostgreSQL

### Bộ thực nghiệm SmallBank

Chạy trong PowerShell, sau khi PostgreSQL đã sẵn sàng và các workload khác đã dừng:

```powershell
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/benchbase/scripts/postgres_baseline.py
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/benchbase/scripts/postgres_smallbank_crash.py
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/benchbase/scripts/postgres_smallbank_pitr.py
python evaluation/metrics/summarize_postgres.py
```

Chạy lần lượt; chỉ chuyển bước khi lệnh trước thành công. Baseline tự chạy 5 lượt;
mỗi lệnh crash/PITR chạy một lượt. Xem hướng dẫn về
[baseline](docs/methodology/postgresql-baseline.md),
[crash dưới tải SmallBank](docs/methodology/postgresql-smallbank-crash.md) và
[PITR SmallBank](docs/methodology/postgresql-smallbank-pitr.md).
PITR xóa 100 dòng checking sau khi lưu dữ liệu gốc, kiểm chứng phục hồi trên volume
riêng rồi chèn trả các dòng vào nguồn. RPO từng transaction BenchBase chưa đo.

Kết quả các lượt đã lưu được tổng hợp trong
[báo cáo PostgreSQL ngày 28 tháng 11 năm 2026](docs/reports/postgresql-results-2026-11-28.md).

### Kiểm chứng ACK trên workload phụ trợ

Bộ kiểm thử theo thời điểm COMMIT có hướng dẫn riêng tại
[crash theo pha COMMIT](docs/methodology/postgresql-commit-phases.md).
Chạy kiểm chứng bốn kịch bản trước khi thực hiện bộ đo lặp lại:

```powershell
python scripts/postgres/commit_phase_crash.py all --runs 1
```

Các kịch bản này dùng giao dịch phụ trợ có ACK và gate, không thay thế workload
BenchBase. during-commit chặn deferred trigger trước durable commit; không khẳng
định gây crash đúng lúc flush WAL.

Thực hiện các lệnh từ thư mục gốc repository, kiểm tra mã thoát của từng lệnh trước khi chuyển sang bước tiếp theo:

```powershell
python scripts/postgres/recovery.py preflight
python scripts/postgres/recovery.py writer-check
python scripts/postgres/recovery.py all
```

Lệnh `all` thực hiện Crash Recovery trước, sau đó thực hiện PITR. Kịch bản crash dừng và khởi động lại container nguồn. Kịch bản PITR tạo dữ liệu thử nghiệm trong schema riêng, thực hiện xóa nhầm và phục hồi sang container cùng volume mới.

Xem [hướng dẫn thực nghiệm PostgreSQL](docs/setup/postgresql-recovery.md) để biết điều kiện đầu vào, cách đo và cấu trúc bằng chứng.

## Dữ liệu và cách diễn giải phép đo

BenchBase SmallBank được dùng cho kiểm tra workload cơ sở dữ liệu. Runner recovery sử dụng thêm workload chuyển tiền trong schema riêng, có nhật ký xác nhận commit lưu ngoài PostgreSQL. Các bảng SmallBank được kiểm tra bằng snapshot trước và sau phục hồi.

Số đo của workload chuyển tiền được diễn giải theo phạm vi giao dịch đã theo dõi. Việc so sánh với MySQL/InnoDB cần thống nhất workload, tài nguyên, cấu hình độ bền và mốc đo RTO/RPO cho từng kịch bản.

## Kiểm thử

```powershell
python -B -m unittest discover -s tests/postgres -p "test_*.py" -v
```

Kiểm thử tích hợp yêu cầu kết nối Docker và được bật theo hướng dẫn vận hành. Kết quả kiểm thử logic và kết quả phục hồi trên hệ quản trị được ghi nhận riêng.

## Tài liệu tham khảo

- [PostgreSQL 17 — Continuous Archiving and PITR](https://www.postgresql.org/docs/17/continuous-archiving.html)
- [PostgreSQL 17 — WAL Configuration](https://www.postgresql.org/docs/17/wal-configuration.html)
- [CMU BenchBase](https://github.com/cmu-db/benchbase)
