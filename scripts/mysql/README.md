# Bộ thực nghiệm MySQL/InnoDB

## Chạy tải và điều phối

| File | Vai trò |
|---|---|
| `run_mysql_baseline.py` | Reset/kiểm seed trước mỗi lượt rồi chạy baseline 60 giây; mặc định 3 lượt, chỉ in kế hoạch khi thiếu `--execute` |
| `run_mysql_recovery_wsl.py` | Tạo bản sao Bash LF tạm thời, chuẩn bị runtime CR04 và chuyển tham số sang bộ recovery |
| `run_recovery_trials.sh` | Chạy lặp các script CR/PITR, lập kế hoạch và tổng hợp; mặc định 5 lượt, yêu cầu `--confirm-lab` |
| `run_benchbase_mysql.sh` | Launcher BenchBase đơn lẻ, không tự reset trước từng lượt |
| `prepare_benchbase_mysql.sh` | Chuẩn bị/build profile MySQL theo quy trình riêng ban đầu |
| `mysql_peer_runtime.py` | Chuẩn bị distribution/JDK, cấu hình riêng và kiểm tra JDBC từ gói runtime MySQL đã chỉ định trong mã |

Để đối chiếu với PostgreSQL ba lượt, truyền rõ `--trials=3` cho recovery. Chạy lần lượt từng kịch bản; không dùng `--suite=all` nếu không muốn chạy thêm PITR02.

```bash
python3 -B scripts/mysql/run_mysql_baseline.py
python3 -B scripts/mysql/run_mysql_recovery_wsl.py --prepare-only
```

Lệnh đầu in kế hoạch baseline; lệnh thứ hai chỉ chuẩn bị/kiểm tra bản sao thực thi, không truy cập DB. Chạy recovery thật trong WSL theo [hướng dẫn đối chiếu](../../docs/methodology/matched-trials.md).

Baseline cần một báo cáo runtime thành công đã được `mysql_peer_runtime.py` tạo trong `results/raw/postgres-aligned/mysql-runtime-check/`. Công cụ này gắn với gói runtime và checksum cố định; không chạy lại hoặc thay distribution đang dùng chỉ để đọc tài liệu. Công cụ build/kiểm tra hai profile dùng chung nằm ở `scripts/common/`.

## Các kịch bản

| File | Nội dung |
|---|---|
| `crash/cr01_before_commit.sh` | Chưa COMMIT; sau crash kỳ vọng hoàn tác |
| `crash/cr02_during_commit.sh` | Cửa sổ COMMIT; chấp nhận hai trạng thái nguyên tử theo mode |
| `crash/cr03_after_commit.sh` | Sau ACK; phải giữ giao dịch đã commit |
| `crash/cr04_random_workload.sh` | Crash trong tải 300 giây; có reset database lab từ seed |
| `crash/README.md` | Điều kiện tạo lỗi, mode, mốc RTO và bằng chứng từng kịch bản |
| `pitr/pitr01_accidental_delete.sh` | Ba giao dịch hợp lệ, DELETE 1000 checking, restore/replay đến trước DELETE trên nguồn/đích riêng |
| `pitr/pitr02_workload_delete.sh` | Workload trước DELETE; giữ cho mở rộng, không thuộc bộ kết quả chính |

## Công cụ vận hành PowerShell/SQL

| File | Nội dung |
|---|---|
| `check_mysql.ps1` | Kiểm tra readiness và thông số recovery |
| `backup_full.ps1` | Tạo backup mysqldump |
| `capture_binlog_status.ps1` | Ghi tọa độ/danh sách binlog |
| `export_binlogs.ps1` | Xuất các binlog được chỉ định |
| `restore_seed.ps1` | Drop/tạo lại database lab từ seed; yêu cầu `-ConfirmReset` |
| `verify_smallbank.sql` | Mã truy vấn kiểm chứng bảng SmallBank; không phải dữ liệu seed |
| `crash_recovery.ps1` | Kill/start và đo readiness đơn giản; không thay các kịch bản phân pha |
| `__init__.py`, `.gitkeep` | Package Python và khung thư mục |

Các file mã nguồn nên lên Git. Backup, binlog, tệp SQL dữ liệu, log và kết quả dưới `results/mysql/` giữ riêng. `verify_smallbank.sql` là mã kiểm tra nên vẫn lên Git.

Xem [thiết lập](../../docs/setup/mysql-recovery.md), [chạy lặp](../../docs/methodology/mysql-recovery-trials.md) và [PITR01](../../docs/methodology/mysql-pitr.md).
