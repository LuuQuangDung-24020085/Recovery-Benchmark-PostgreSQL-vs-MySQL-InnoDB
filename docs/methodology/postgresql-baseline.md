# Baseline PostgreSQL SmallBank

Điểm chạy: `scripts/postgres/postgres_baseline.py`. Chạy bằng Python3 trong Ubuntu/WSL với Java, Docker CLI và dữ liệu SmallBank đã chuẩn bị. Khi so sánh hai hệ, dùng bộ điều phối [matched-trials](matched-trials.md) để kiểm tra build/runtime trước suite.

## Cấu hình hiện tại

| Tham số | Giá trị |
|---|---|
| Mẫu workload | `benchbase/configs/postgres/smallbank_baseline.xml` |
| Thời lượng đo mỗi lượt | 60 giây |
| Warm-up riêng | 0 giây; CLI hiện chỉ chấp nhận 0 |
| Số lượt mặc định | 3 |
| Nghỉ giữa lượt | 5 giây, ngoài thời gian đo |
| SF / terminal / batch | 1 / 1 / 128 |
| Mức cô lập / tải đặt trước | SERIALIZABLE / 100 yêu cầu mỗi giây |
| Thứ tự và tỷ lệ nghiệp vụ | Amalgamate15, Balance15, DepositChecking15, SendPayment25, TransactSavings15, WriteCheck15 |
| Dữ liệu đầu mỗi lượt | Reset và xác minh seed chung trước từng lượt |

Template không chứa kết nối thật; script đọc thông tin từ sample trong distribution. `--distribution` và `--java-bin` chọn bản cài đặt/Java thực tế, thay vì giả định đường dẫn cài đặt mặc định tồn tại trên máy khác.

## Kiểm tra và thực thi

Từ thư mục gốc repository trong Ubuntu/WSL:

```bash
python3 -B scripts/postgres/postgres_baseline.py --check-only
```

Lệnh kiểm tra không chạy workload hoặc reset. Khi đã chuẩn bị đủ dữ liệu, lệnh sau thực thi thật và reset ba bảng trước mỗi lượt:

```bash
python3 -B scripts/postgres/postgres_baseline.py --runs 3 --warmup-seconds 0
```

Để chỉ lập kế hoạch, dùng `run_matched_trials.py` không có `--execute`, không gọi script baseline thông thường. Dừng các workload khác trong thời gian đo. Thời lượng phát tải ba lượt là180 giây, cộng reset, kiểm chứng, khởi động Java và khoảng nghỉ.

## Đầu ra

Mặc định: `results/raw/postgres-aligned/baseline/<mã_lượt>/`. Có thể dùng `--output-dir` chỉ tới một thư mục mới trong `results/raw/` được Git ignore.

- `run.json`: runtime, cấu hình, nguồn gốc dữ liệu và mốc đo.
- `run-01/` đến `run-03/`: kết quả reset seed, cấu hình che mật khẩu, `measured/`, kiểm chứng sau lượt.
- `measurements.json`: chỉ số từng lượt, trước làm tròn.
- `result.json`: trạng thái và thống kê trung vị/min/max/độ lệch chuẩn của runner.

Thông lượng ở tải đặt trước100 không phải throughput cực đại. P95/P99 tổng hợp theo từng lượt khác phân vị của dữ liệu gộp. Khi lập bảng dùng trung bình cộng từ gói số liệu, ghi rõ cách tổng hợp, không lấy nhầm trung vị trong `result.json`.

`--measure-wal` bật phép thu thêm WAL theo [hướng dẫn WAL](postgresql-wal.md). Kiểm chứng baseline không thay thế kiểm chứng crash/PITR hoặc nhật ký ACK toàn workload.
