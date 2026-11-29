# Thu số đo WAL khi chạy SmallBank

Điểm chạy: `scripts/postgres/postgres_baseline.py --measure-wal`, trong Ubuntu/WSL. Phép thu WAL dùng cùng chính sách baseline hiện tại: mặc định 3 lượt, mỗi lượt60 giây đo, warm-up riêng0, reset/kiểm seed trước từng lượt.

```bash
python3 -B scripts/postgres/postgres_baseline.py --measure-wal --runs 3 --warmup-seconds 0
```

Đây là lệnh chạy workload thật và reset dữ liệu. Không chạy đồng thời benchmark, backup hoặc client ghi khác.

## Chỉ số

- Chênh lệch `pg_stat_wal.wal_bytes`, `wal_records`, `wal_fpi` giữa trước/sau tiến trình Java của lượt đo.
- Chênh lệch LSN được lưu riêng; có thể gồm padding khi đổi segment.
- Mốc quan sát, thời điểm postmaster và stats reset để phát hiện restart/reset giữa hai snapshot.
- Byte/request sử dụng số yêu cầu được đo của BenchBase, không phải số giao dịch commit đã được đối soát ACK.

Các bộ đếm có phạm vi toàn cluster và khoảng đo chứa hoạt động nền/khởi động/kết thúc Java. Reset seed nằm trước snapshot lượt đo; không diễn giải số byte là tracing độc quyền từng giao dịch SmallBank. Script không chủ động checkpoint hoặc switch WAL trong pha đo.

## Đầu ra

Mặc định: `results/raw/postgres-aligned/wal/<mã_lượt>/`. Metadata, cấu hình che mật khẩu, output BenchBase, `wal-before.json`, `wal-after.json`, `wal-delta.json`, `measurements.json` và `result.json` được lưu theo từng lượt/đợt.

`evaluation/metrics/summarize_postgres.py` hiện đọc các nhánh `experiments/` của bộ cũ, không tự tổng hợp đầu ra matched trong `results/raw/postgres-aligned/`. Đọc kết quả ở đúng thư mục mới; không đổi mốc hoặc gộp số cũ để chạy lại báo cáo.

Xem [baseline](postgresql-baseline.md) và [phạm vi chỉ số](matched-trials.md). Tài liệu tham khảo: https://www.postgresql.org/docs/17/monitoring-stats.html#MONITORING-PG-STAT-WAL-VIEW.
