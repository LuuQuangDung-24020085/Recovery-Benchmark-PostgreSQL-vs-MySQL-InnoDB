# Chuẩn bị trước khi đo

Các bước kiểm tra dưới đây không tạo crash, reset hoặc chạy workload. Mọi lệnh xuất CSV/build/nạp seed được tách riêng trong tài liệu liên kết. Chạy từ thư mục gốc repository; kiểm tra Java dùng đúng Ubuntu/WSL sẽ chạy BenchBase.

## Seed và cấu hình

```bash
python3 -B scripts/common/premeasurement_check.py
python3 -B scripts/common/prepare_mysql_seed.py
```

Dump seed mặc định ở `results/mysql/baseline_trial_01/benchbase_pre_baseline.sql`; có thể dùng `--seed` khi kiểm tra. SHA256 chốt trong mã:

`0329d6dbb14e3e3a6ab7a9d3fff3110770a0cb4483223f06332697be916618a8`

Dump, CSV và gói PostgreSQL phải tồn tại theo [quy trình seed](smallbank-seed.md) trước khi runner reset. `prepare_mysql_seed.py --output` chỉ xuất dữ liệu sang thư mục mới trong `results/raw/`; không tự nạp database. SF1 không thay thế kiểm chứng đúng 1.000.000 dòng/bảng và nội dung seed.

## Java và distribution

Đối chiếu hai profile BenchBase đã cài; nếu không nằm ở mặc định, truyền `--pg-dist`, `--mysql-dist` và các executable Java thực tế:

```bash
python3 -B scripts/common/check_benchbase_pair.py --help
```

Lệnh kiểm tra thật, với đường dẫn mặc định đã được chuẩn bị:

```bash
python3 -B scripts/common/check_benchbase_pair.py
```

Công cụ so sánh commit nhúng đầy đủ, phiên bản/runtime Java, vendor, VM, kiến trúc và khả năng chạy bytecode. Hai JAR có thể khác SHA256 vì khác profile. Metadata nhúng không tự chứng minh build tái lập hoàn toàn. Source HEAD không thay thế bằng chứng của JAR đã cài.

Nếu cần tạo distribution mới, dùng [build hai profile](benchbase-build-pair.md). Việc đọc tài liệu hoặc kiểm tra không yêu cầu build lại cặp đã đồng bộ. `inspect_benchbase.py` là công cụ kiểm tra bản PostgreSQL cục bộ, dùng đường dẫn cố định và ghi JSON; không thay công cụ kiểm tra hai profile.

## Database và runtime riêng

- Docker Desktop và container chính sẵn sàng; `.env` và thông tin kết nối private khớp máy đang chạy.
- Dừng các workload khác trước khi kiểm chứng/nạp seed. `verify_common_seed_pair.py` đọc hai DB; phía PostgreSQL có khóa SHARE tạm thời.
- Baseline PostgreSQL đọc kết nối từ distribution sample; mẫu XML trong Git không dùng trực tiếp làm cấu hình kết nối thật.
- Baseline MySQL Python cần runtime report thành công của `mysql_peer_runtime.py`. Đây là công cụ cho gói runtime cụ thể, không đồng nghĩa tự kiểm hai build giống nhau.
- Ghi phần cứng máy thật, phiên bản hệ điều hành/WSL/Docker/DBMS, tài nguyên container, workload và seed cho đợt so sánh.

Tiếp theo: [quy trình đối chiếu](../methodology/matched-trials.md), [PostgreSQL](postgresql-recovery.md), [MySQL](mysql-recovery.md). Kết quả kiểm tra không thay thế kết quả recovery thực tế.
