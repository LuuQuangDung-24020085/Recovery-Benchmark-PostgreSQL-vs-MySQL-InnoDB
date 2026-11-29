# CR04 PostgreSQL khi SmallBank hoạt động

Điểm thực thi: `scripts/postgres/postgres_smallbank_crash.py`. CR01–CR03 nằm trong `matched_recovery.py`, không nằm trong file này.

## Quy trình hiện tại

1. Kiểm Java/distribution, endpoint, cấu hình và máy chủ.
2. Reset, kiểm seed chung; lưu snapshot trước tải.
3. Chạy SmallBank 300 giây, 100 yêu cầu/giây, một terminal, SERIALIZABLE và tỷ lệ nghiệp vụ như baseline.
4. Chờ lần đầu quan sát UPDATE đang hoạt động; lấy đó làm mốc neo.
5. Đợi offset, lưu bằng chứng, yêu cầu SIGKILL, xác nhận exit 137, restart và chờ `SELECT 1`.
6. Xử lý client và kiểm chứng dữ liệu sau mốc kết thúc RTO; lưu kết quả.

`--offset` nằm trong60–240 giây. Nếu không truyền, script chọn một số nguyên ngẫu nhiên trong khoảng này. Khi đối chiếu, truyền cùng các offset đã chốt cho hai hệ; ba mốc60/120/180 không tự chứng minh phân phối thời điểm lỗi ngẫu nhiên.

## Cách chạy

Xem tham số, không thực thi:

```bash
python3 -B scripts/postgres/postgres_smallbank_crash.py --help
```

Một lượt thực thi thật, có reset và kill container lab:

```bash
python3 -B scripts/postgres/postgres_smallbank_crash.py --offset 60
```

Cho ba lượt đối chiếu dùng bộ điều phối [matched-trials](matched-trials.md) với `--scenarios cr04 --trials 3 --offsets 60,120,180`, thêm `--execute` khi thực thi.

## Đầu ra và diễn giải

Mặc định: `results/raw/postgres-aligned/cr04/<mã_lượt>/`; khi suite gọi, kết quả nằm trong thư mục con của suite.

- `run.json`, `config.redacted.xml`, `seed-reset.json`: điều kiện và dữ liệu đầu vào.
- `inflight-observation.json`, `fault.json`: UPDATE đầu tiên, điểm lỗi và offset.
- `smallbank-before.json`, `smallbank-after.json`: kiểm chứng sau tải/crash.
- `benchbase-console.log`, `benchbase-output/`: dữ liệu client nếu được xuất.
- `result.json`: RTO, mã thoát và kết quả kiểm chứng.

RTO tính ngay trước yêu cầu Docker SIGKILL đến `SELECT 1` thành công; gồm restart, không gồm xử lý client và kiểm chứng đầy đủ cuối lượt. Số dòng/NULL/orphan/cấu trúc được kiểm tra; hash số dư có thể thay đổi hợp lệ do workload.

Client thoát 0 không chứng minh mọi giao dịch đã thành công. Không có nhật ký ACK độc lập cho mọi giao dịch SmallBank nên RPO toàn workload chưa đo. SIGKILL container không tương đương mất điện máy chủ vật lý.
