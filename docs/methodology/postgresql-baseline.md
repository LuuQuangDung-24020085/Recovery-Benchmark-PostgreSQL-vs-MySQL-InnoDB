# Baseline PostgreSQL SmallBank

Script `benchbase/scripts/postgres_baseline.py` chạy bằng Python 3 trong Ubuntu/WSL,
với Java và Docker CLI truy cập được container `dbms-postgres`. Dữ liệu SmallBank
phải có sẵn. Dừng các workload khác trong suốt bộ đo.

## Cấu hình và phạm vi

Cấu hình trong `benchbase/configs/postgres/smallbank_baseline.xml` được chép từ
các trường đã xác nhận trong sample của bản BenchBase đang cài. Thông tin kết nối
và mật khẩu được đọc lúc chạy từ sample trong distribution; template trong Git
không chứa mật khẩu và không chạy trực tiếp bằng Java.

| Tham số | Giá trị |
|---|---|
| Distribution | `/home/nhan/database-recovery/dist/postgres/benchbase-postgres` |
| Scale factor / terminals | 1 / 1 |
| Isolation | TRANSACTION_SERIALIZABLE |
| Batch size | 128 |
| Rate | 100 request/giây |
| Thứ tự transaction | Amalgamate, Balance, DepositChecking, SendPayment, TransactSavings, WriteCheck |
| Weights | 15,15,15,25,15,15 |
| Mỗi lượt | 30 giây warm-up riêng, sau đó 60 giây đo |
| Số lượt | 5 |

Đây là baseline tải cố định, không phải phép tìm throughput tối đa. Cần chốt
tham số, cách chuẩn bị dataset, warm-up, tài nguyên và build BenchBase với phía
MySQL trước khi dùng kết quả để so sánh chính thức.

Script không tạo lại, clear hoặc nạp lại schema. Các giao dịch SmallBank thật
làm thay đổi số dư; các lượt dùng tiếp dataset hiện có. Chính sách này được
ghi vào metadata và phải dùng tương đương ở MySQL. Muốn mỗi lượt bắt đầu từ
cùng snapshot phải bổ sung quy trình reset dataset đã thống nhất riêng.

## Thực hiện

Từ PowerShell trên Windows:

```powershell
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/benchbase/scripts/postgres_baseline.py --check-only
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/benchbase/scripts/postgres_baseline.py
```

Lệnh đầu chỉ kiểm tra phụ thuộc, kết nối và dữ liệu. Chỉ chạy lệnh tiếp theo
khi kiểm tra đạt. Script tự kiểm tra lại trước khi chạy tải. Thời gian tải
dự kiến là 7 phút 30 giây, cộng thời gian khởi động và kiểm tra.

Nếu biết checkout source BenchBase, thêm `--source-dir /duong/dan/benchbase`
để ghi HEAD. HEAD của source không tự chứng minh JAR đã build từ commit đó.
Script luôn ghi SHA-256 của JAR; build provenance còn cần đối chiếu trước khi
nghiệm thu bộ đo so sánh.

## Đầu ra và kiểm chứng

Mỗi bộ đo tạo thư mục mới trong `experiments/baseline/postgres/<timestamp>/`:

- `run.json`: Java/DB version, image ID, giới hạn CPU/RAM, hash JAR, chính sách đo.
- `run-01/` đến `run-05/`: XML che mật khẩu, output warm-up và đo riêng, console log,
  kiểm tra số dòng, NULL và orphan sau mỗi lượt.
- `measurements.json`: kết quả các lượt đo đã hoàn thành, không gồm warm-up.
- `result.json`: pass/fail; median, min/max và độ lệch chuẩn mẫu giữa các lượt.

P95/P99 trong bảng thống kê là các percentile của từng lượt; median của chúng
không phải percentile tính gộp toàn bộ raw samples. Khi lỗi, giữ nguyên log và
các lượt đã chạy; không tự bỏ outlier hoặc tính bộ chưa hoàn thành là 5 lượt đạt.

Kiểm tra baseline chỉ xác nhận số hàng/NULL/orphan; không chứng minh durability
sau sự cố hoặc tính đúng của mọi giao dịch. Những nội dung đó thuộc bộ recovery.

Tham khảo CLI và yêu cầu chạy từ thư mục distribution:
https://github.com/cmu-db/benchbase#how-to-run
