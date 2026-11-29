# Thiết lập và sử dụng bộ PostgreSQL

## Thành phần

PostgreSQL17 chạy trong container `dbms-postgres`, cổng localhost5434. Compose khai báo volume dữ liệu và WAL archive riêng, fsync/synchronous_commit/full_page_writes bật. Nguồn/đích PITR cô lập do script tạo riêng. Giới hạn container chính2 CPU/2 GiB không mô tả toàn bộ tài nguyên PITR.

Tạo `.env` từ `.env.example`, điền cấu hình lab rồi chạy từ thư mục gốc:

```powershell
docker compose config --quiet
docker compose up -d --build --wait postgres
docker compose ps
```

Java, distribution BenchBase và các script workload được chạy trong Ubuntu/WSL. Có thể gọi `wsl -d Ubuntu` từ PowerShell rồi chuyển tới thư mục repository tương ứng `/mnt/...`. Các ví dụ dưới đây dùng Bash trong WSL.

## Chuẩn bị và điểm chạy

1. Kiểm điều kiện theo [premeasurement](premeasurement.md).
2. Chuẩn bị schema SmallBank tương thích và [seed chung](smallbank-seed.md); các lượt reset không tự tạo schema từ đầu.
3. Kiểm tra/lựa chọn hai distribution và Java thực tế.
4. Dùng `scripts/postgres/run_matched_trials.py` theo [quy trình đối chiếu](../methodology/matched-trials.md).

In kế hoạch chính, không reset hoặc gây lỗi:

```bash
python3 -B scripts/postgres/run_matched_trials.py --scenarios baseline,cr01,cr02,cr03,cr04,pitr01 --trials 3 --offsets 60,120,180
```

Kiểm tra mã nguồn và không chạy thực nghiệm bằng cách gọi `--help` của các launcher Python có argparse. `inspect_benchbase.py` không có parser trợ giúp.

## Phân công file

| Công việc | File |
|---|---|
| Điều phối lặp | `scripts/postgres/run_matched_trials.py` |
| Baseline/WAL | `scripts/postgres/postgres_baseline.py` |
| CR01–CR03, PITR01 | `scripts/postgres/matched_recovery.py` |
| CR04 có SmallBank | `scripts/postgres/postgres_smallbank_crash.py` |
| Điểm gọi PITR chuyển tiếp | `scripts/postgres/postgres_smallbank_pitr.py` |
| Chuẩn bị/reset/verify seed | `scripts/postgres/smallbank_seed.py` |
| Helper Docker/SQL/backup và CLI phụ trợ | `scripts/postgres/recovery.py` |
| Thử nghiệm ACK ngoài DB | `scripts/postgres/commit_phase_crash.py` |

`matched_recovery.py` và điểm gọi PITR cần `--execute` để thực thi; parser mặc định chọn PITR02 nên phải ghi rõ `--scenario pitr01`. Baseline/CR04 cấp thấp chạy thật khi gọi thông thường. Bộ ACK phụ trợ không thay bộ matched.

## Kiểm thử và đầu ra

```powershell
python -B -m unittest discover -s tests -t . -p "test_*.py" -v
```

Các test logic ngoại tuyến không khẳng định recovery thật đã đạt. Đầu ra hiện tại ở `results/raw/postgres-aligned/`; các kết quả `experiments/` thuộc bộ cũ/phụ trợ được giữ riêng. Không sửa đường dẫn hoặc số liệu lịch sử sau di chuyển mã nguồn.

Danh mục chi tiết: [scripts PostgreSQL](../../scripts/postgres/README.md). Hướng dẫn bộ cũ/phụ trợ: [recovery ACK](../methodology/postgresql-auxiliary-recovery.md), [pha COMMIT](../methodology/postgresql-commit-phases.md). Những file này vẫn có thành phần được bộ mới import; không tự xóa như mã thừa.
