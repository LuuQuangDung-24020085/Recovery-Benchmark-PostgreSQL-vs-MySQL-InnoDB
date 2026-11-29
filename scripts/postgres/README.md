# Bộ thực nghiệm PostgreSQL

## Điểm chạy chính và các module

| File | Vai trò |
|---|---|
| `run_matched_trials.py` | Điều phối nhiều lượt baseline, CR01–CR04 và PITR; mặc định chỉ in kế hoạch |
| `matched_protocol.py` | Quy tắc chung: reset seed, offset, số lượt, mốc RTO, chờ readiness và thư mục đầu ra |
| `matched_recovery.py` | Trực tiếp thực thi CR01–CR03, PITR01 và PITR02 khi có `--execute` |
| `postgres_baseline.py` | Chạy SmallBank baseline; mặc định 3 lượt × 60 giây, không warm-up riêng; tùy chọn `--measure-wal` |
| `postgres_smallbank_crash.py` | Thực thi CR04 có tải SmallBank 300 giây; offset neo ở UPDATE đầu tiên |
| `postgres_smallbank_pitr.py` | Điểm gọi chuyển tiếp sang `matched_recovery.py`; còn giữ hàm `legacy_main()` để tra cứu |
| `smallbank_seed.py` | `prepare`, `apply`, `reset`, `verify` seed PostgreSQL; apply/reset thay dữ liệu ba bảng |
| `recovery.py` | Helper `Lab` và các hàm backup/SQL/snapshot được bộ hiện tại sử dụng; đồng thời giữ CLI thử nghiệm phụ trợ |
| `commit_phase_crash.py` | Giao dịch kiểm soát có nhật ký ACK ngoài database trong schema riêng; không phải tải SmallBank |
| `__init__.py`, `.gitkeep` | Package Python và khung thư mục |

`recovery.py` vẫn là phụ thuộc của bộ đo hiện tại; không xóa chỉ vì đã có `matched_recovery.py`.

## Kế hoạch đối chiếu hiện tại

Chạy trong Ubuntu/WSL, từ thư mục gốc repository:

```bash
python3 -B scripts/postgres/run_matched_trials.py --scenarios baseline,cr01,cr02,cr03,cr04,pitr01 --trials 3 --offsets 60,120,180
```

Lệnh trên chỉ in kế hoạch. Thực thi thật cần `--execute`, seed hợp lệ, kết nối máy chủ, distribution và Java theo [quy trình đối chiếu](../../docs/methodology/matched-trials.md). Bộ điều phối chỉ chạy PostgreSQL; không đồng thời chạy MySQL thay người dùng.

Các script baseline và CR04 cấp thấp chạy thật khi được gọi thông thường; chỉ baseline có `--check-only`. `matched_recovery.py` và file gọi PITR yêu cầu `--execute` để tạo lỗi. Mặc định file gọi PITR chọn PITR02, vì vậy dùng rõ `--scenario pitr01` cho phạm vi chính.

## Đầu ra

- Bộ hiện tại: `results/raw/postgres-aligned/<loại>/<mã_lượt>/` hoặc thư mục suite có các thư mục con từng lượt.
- Bộ ACK phụ trợ: `experiments/commit-phases/postgres/` và các nhánh thử nghiệm do `recovery.py` tạo.
- Backup: các đường dẫn do runner ghi trong metadata; không đưa backup lên Git.

Không trộn kết quả ACK phụ trợ với CR01–CR04 của bộ matched. Chỉ số RPO phải giữ đúng phạm vi: bảo toàn probe và khớp target không tự xác minh RPO toàn SmallBank.

Tài liệu: [baseline](../../docs/methodology/postgresql-baseline.md), [CR04](../../docs/methodology/postgresql-smallbank-crash.md), [PITR01](../../docs/methodology/postgresql-smallbank-pitr.md), [WAL](../../docs/methodology/postgresql-wal.md), [ACK/COMMIT](../../docs/methodology/postgresql-commit-phases.md), [bộ phụ trợ](../../docs/methodology/postgresql-auxiliary-recovery.md).
