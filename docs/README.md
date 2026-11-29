# Tài liệu project

| Nội dung | Tài liệu |
|---|---|
| Bắt đầu và phân nhóm script | [scripts/README.md](../scripts/README.md) |
| Vai trò từng file dùng chung | [scripts/common/README.md](../scripts/common/README.md) |
| Vai trò từng file PostgreSQL | [scripts/postgres/README.md](../scripts/postgres/README.md) |
| Vai trò từng file MySQL | [scripts/mysql/README.md](../scripts/mysql/README.md) |
| Cấu hình tải BenchBase | [benchbase/README.md](../benchbase/README.md) |
| Image và môi trường Docker | [docker/README.md](../docker/README.md) |
| Cấu trúc và chuẩn bị Git | [repository-layout.md](setup/repository-layout.md) |
| Điều kiện trước khi đo | [premeasurement.md](setup/premeasurement.md) |
| Build/runtime BenchBase | [benchbase-build-pair.md](setup/benchbase-build-pair.md) |
| Seed dùng chung | [smallbank-seed.md](setup/smallbank-seed.md) |
| Cài đặt PostgreSQL | [postgresql-recovery.md](setup/postgresql-recovery.md) |
| Cài đặt MySQL | [mysql-recovery.md](setup/mysql-recovery.md) |
| Quy trình đối chiếu | [matched-trials.md](methodology/matched-trials.md) |
| Chạy lặp MySQL | [mysql-recovery-trials.md](methodology/mysql-recovery-trials.md) |
| MySQL PITR01 | [mysql-pitr.md](methodology/mysql-pitr.md) |
| MySQL PITR02 mở rộng | [mysql-pitr02.md](methodology/mysql-pitr02.md) |
| Kiểm chứng ACK PostgreSQL | [postgresql-commit-phases.md](methodology/postgresql-commit-phases.md) |
| CLI recovery phụ trợ PostgreSQL | [postgresql-auxiliary-recovery.md](methodology/postgresql-auxiliary-recovery.md) |
| Baseline PostgreSQL hiện tại | [postgresql-baseline.md](methodology/postgresql-baseline.md) |
| CR04 PostgreSQL hiện tại | [postgresql-smallbank-crash.md](methodology/postgresql-smallbank-crash.md) |
| PITR01 PostgreSQL hiện tại | [postgresql-smallbank-pitr.md](methodology/postgresql-smallbank-pitr.md) |
| Thu số đo WAL | [postgresql-wal.md](methodology/postgresql-wal.md) |

Đọc danh mục script trước, chuẩn bị theo `setup/`, rồi dùng `methodology/matched-trials.md` cho phạm vi baseline, CR01–CR04 và PITR01. Bộ ACK/recovery phụ trợ có workload và mốc riêng; PITR02 là phần mở rộng. Không gộp các phạm vi thành một bộ số liệu.

`setup/examples/mysql/` giữ mảnh cấu hình MySQL ban đầu để tham khảo. Cấu hình đang dùng nằm ở `.env.example`, `docker-compose.yml` và `docker/mysql/conf/my.cnf`.
