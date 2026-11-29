# Quy trình đối chiếu PostgreSQL và MySQL/InnoDB

Phạm vi chính: baseline, CR01–CR04 và PITR01, mỗi mục3 lượt/hệ. PITR02 vẫn có trong mã nhưng chỉ chọn khi mở rộng. Không dùng lệnh mặc định toàn bộ suite nếu muốn loại PITR02.

## Điều kiện và kịch bản

Chuẩn bị theo [premeasurement](../setup/premeasurement.md): hai distribution BenchBase đã đồng bộ, Java thực tế, seed chung và cấu hình kết nối riêng. Mỗi lượt bắt đầu từ seed đã kiểm; không chạy benchmark hai hệ đồng thời.

| Mục | Thiết kế | Nghiệm thu |
|---|---|---|
| Baseline |60 giây, warm-up riêng0,100 yêu cầu/s, một terminal, SERIALIZABLE, batch 128, SF1 | Có yêu cầu được đo và kiểm chứng dữ liệu sau chạy |
| CR01 | Hai số dư 1000/1000, chuyển 100 nhưng chưa gửi COMMIT | Hoàn tác về 1000/1000 |
| CR02 | Quan sát COMMIT đang hoạt động, chưa ghi nhận ACK trước điểm lỗi |1000/1000 hoặc900/1100; không cập nhật dở dang |
| CR03 | Đã ACK và nhìn thấy số dư mới từ phiên độc lập | Giữ 900/1100 |
| CR04 |SmallBank 300 giây, offset60/120/180 giây từ UPDATE đầu tiên | Readiness, số dòng/NULL/quan hệ/cấu trúc phù hợp |
| PITR01 | Backup, ba giao dịch hợp lệ, target trước DELETE 1000 checking | Restore/replay giữ dữ liệu hợp lệ và khớp snapshot target |

Tỷ lệ nghiệp vụ theo thứ tự Amalgamate, Balance, DepositChecking, SendPayment, TransactSavings, WriteCheck là 15/15/15/25/15/15. CR01–CR03 dùng probe riêng; CR04 dùng SmallBank thật.

## PostgreSQL

Chạy trong Ubuntu/WSL, tại thư mục gốc. Chỉ in kế hoạch, không Docker/reset/workload:

```bash
python3 -B scripts/postgres/run_matched_trials.py --scenarios baseline,cr01,cr02,cr03,cr04,pitr01 --trials 3 --offsets 60,120,180
```

Kiểm điều kiện cho cùng kế hoạch, không gây lỗi hoặc chạy tải; kiểm seed có thể ghi log và dùng khóa SHARE tạm thời:

```bash
python3 -B scripts/postgres/run_matched_trials.py --check-only --scenarios baseline,cr01,cr02,cr03,cr04,pitr01 --trials 3 --offsets 60,120,180
```

Lệnh thực thi thật, reset dữ liệu và gây lỗi lab:

```bash
python3 -B scripts/postgres/run_matched_trials.py --execute --scenarios baseline,cr01,cr02,cr03,cr04,pitr01 --trials 3 --offsets 60,120,180
```

Chỉ rõ `--pg-dist`, `--mysql-dist`, `--java-bin`, `--mysql-java` nếu đường dẫn mặc định không trỏ tới bản cài thực tế. Kiểm build-pair trước suite dùng BenchBase không thay thế cấu hình JDBC. Script chỉ chạy các lượt PostgreSQL.

## MySQL

Baseline dùng runtime report đã kiểm bởi `mysql_peer_runtime.py`. Xem [danh mục MySQL](../../scripts/mysql/README.md) và [thiết lập](../setup/mysql-recovery.md). In kế hoạch baseline:

```bash
python3 -B scripts/mysql/run_mysql_baseline.py --runs 3
```

Thực thi baseline thật:

```bash
python3 -B scripts/mysql/run_mysql_baseline.py --execute --runs 3
```

Recovery chạy trong WSL. Có thể dùng wrapper tạo bản sao LF, giữ nguyên nguồn Bash và đường dẫn kết quả. Các lệnh dưới đây thực thi thật; chạy lần lượt:

```bash
python3 -B scripts/mysql/run_mysql_recovery_wsl.py --confirm-lab --scenario=cr01 --trials=3
python3 -B scripts/mysql/run_mysql_recovery_wsl.py --confirm-lab --scenario=cr02 --trials=3
python3 -B scripts/mysql/run_mysql_recovery_wsl.py --confirm-lab --scenario=cr03 --trials=3
python3 -B scripts/mysql/run_mysql_recovery_wsl.py --confirm-lab --scenario=cr04 --trials=3 --offsets=60,120,180
python3 -B scripts/mysql/run_mysql_recovery_wsl.py --confirm-lab --scenario=pitr01 --trials=3
```

`run_recovery_trials.sh` gốc mặc định 5 lượt; truyền rõ3 khi đối chiếu. CR04 gốc khôi phục database lab từ seed, các lượt PITR dùng nguồn/đích riêng. Không bật tùy chọn cleanup khi muốn giữ nguyên tài nguyên thí nghiệm.

## Mốc đo và giới hạn

- RTO crash: ngay trước SIGKILL đến truy vấn `SELECT 1` thành công; gồm restart, loại xử lý client/kiểm chứng cuối. Không phải thời gian redo thuần hoặc phục hồi ứng dụng đầu cuối.
- CR02: PostgreSQL dùng commit_delay tối đa100 ms, MySQL observed dùng độ trễ nhóm commit1 giây. Không khẳng định cùng ranh giới nội bộ; commit/rollback trọn vẹn đều có thể hợp lệ khi chưa ACK.
- PITR01: PostgreSQL physical backup+WAL, MySQL logical dump+binlog. Thời gian bao quanh restore/replay/promotion/kiểm chứng, không gồm chuẩn bị backup và cấp phát hạ tầng. Startup PostgreSQL nằm trong replay; MySQL khởi tạo đích rỗng trước restore.
- Container chính theo Compose2 CPU/2 GiB; nguồn/đích PITR riêng không tự thừa hưởng giới hạn đó. Ghi cấu hình thực tế của từng đợt.
- RPO toàn BenchBase chưa được đối soát bằng nhật ký ACK độc lập. Giữ null/ô trống cho chỉ số chưa đo. Bộ ACK phụ trợ có phạm vi riêng, không dùng thay RPO của SmallBank.

## Đầu ra và tổng hợp

PostgreSQL ghi `results/raw/postgres-aligned/suite/<mã_đợt>/`: kế hoạch, preflight, hash mã nguồn, log và thư mục từng lượt. `trials.json`, `summary.csv`, `result.json` mô tả đợt. Các script cấp thấp có thể ghi vào nhánh `baseline/`, `cr04/`, `pitr01/`, `wal/`.

MySQL ghi `results/mysql/`: thư mục từng kịch bản và thư mục batch chứa plan, trials, counts và thống kê. Baseline Python ghi dưới `results/raw/postgres-aligned/mysql-baseline-official/`.

Giữ cả lượt lỗi/lỡ cửa sổ cùng nhãn; không tự retry hay chọn các lượt có chỉ số thuận lợi. Công bố số lượt và quy tắc chọn khi tạo gói. Thống kê trung bình của gói36 lượt và trung vị runner là hai cách tổng hợp khác nhau. Các script tổng hợp `evaluation/metrics/` còn phục vụ định dạng `experiments/` cũ, không tự bao phủ mọi nhánh mới.

Không sửa số liệu hoặc metadata lịch sử để khớp cấu trúc tài liệu. Tất cả đầu ra được Git ignore; mã nguồn và hướng dẫn được quản lý phiên bản.
