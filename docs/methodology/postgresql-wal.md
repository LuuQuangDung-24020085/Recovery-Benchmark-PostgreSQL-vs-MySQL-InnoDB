# Đo dung lượng WAL trong khoảng chạy SmallBank

Chạy bằng Python 3 trong Ubuntu/WSL:

```powershell
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/benchbase/scripts/postgres_baseline.py --measure-wal
```

Lệnh chạy 5 lượt, mỗi lượt có 30 giây warm-up và 60 giây đo, giữ nguyên tham số
baseline. Không chạy cùng backup, recovery, benchmark khác hoặc client ghi dữ liệu.
Các transaction SmallBank làm thay đổi số dư trên dataset hiện có; không reset
schema hoặc dữ liệu. Không cần lặp lại crash/PITR để bổ sung số đo WAL này.

Các snapshot bộ đếm được lấy ngay trước và sau tiến trình Java của lượt đo,
không gồm tiến trình warm-up riêng:

- `pg_stat_wal.wal_bytes`, `wal_records`, `wal_fpi`: chênh lệch byte, record và full-page image.
- `pg_current_wal_insert_lsn()`: chênh lệch vị trí LSN, được lưu riêng vì có thể gồm padding khi đổi segment.
- Timestamp, postmaster start và stats reset: loại phép đo khi restart/reset bộ đếm giữa hai mốc.

Đây là phạm vi toàn cluster, gồm hoạt động nền và khoảng khởi động/kết thúc Java;
không khẳng định số byte chỉ thuộc riêng transaction SmallBank. Thống kê WAL được
cập nhật bởi server nên ghi rõ phạm vi snapshot, không diễn giải là tracing từng transaction.
Không chủ động checkpoint hoặc switch WAL trong lượt đo. Số byte/request dùng
Measured Requests của BenchBase, không phải số transaction commit.

Output nằm riêng trong `experiments/wal/postgres/<timestamp>/`: run metadata,
raw BenchBase, config che mật khẩu, wal-before/after/delta mỗi lượt, measurements và
result. Các kết quả baseline/crash/PITR trước đó được giữ nguyên.

Chạy `python evaluation/metrics/summarize_postgres.py` để cập nhật báo cáo sau khi đo.

Tài liệu đối chiếu:
https://www.postgresql.org/docs/17/monitoring-stats.html#MONITORING-PG-STAT-WAL-VIEW
https://www.postgresql.org/docs/17/functions-admin.html#FUNCTIONS-ADMIN-BACKUP
