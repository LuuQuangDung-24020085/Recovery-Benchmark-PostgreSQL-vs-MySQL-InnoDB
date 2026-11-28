# Crash Recovery khi BenchBase SmallBank đang chạy

`benchbase/scripts/postgres_smallbank_crash.py` thực hiện crash trên PostgreSQL
nguồn khi workload BenchBase SmallBank đang tạo giao dịch thật. Chạy trong Ubuntu/WSL
với distribution đã dùng cho baseline. Không chạy đồng thời với baseline hoặc
các kịch bản recovery khác.

## Quy trình và đầu ra

Script kiểm tra đầu vào và snapshot dữ liệu, chạy SmallBank rate 100 với một
terminal, isolation SERIALIZABLE và transaction mix như baseline. Sau tối thiểu
30 giây, script yêu cầu có connection SmallBank đang trong transaction và bộ đếm
update trên checking/savings đã tăng. Không gây crash nếu thiếu các bằng chứng này.

Script kill container nguồn, dừng đúng tiến trình BenchBase do lượt này tạo,
khởi động lại PostgreSQL và chờ truy vấn vào accounts thành công khi database
đã hết recovery. Snapshot và kiểm tra dữ liệu đầy đủ được chạy sau mốc kết thúc RTO.
Container nguồn được start lại trong bước kết thúc khi đã gây crash; script không
xóa volume hoặc tạo lại dataset.

```powershell
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/benchbase/scripts/postgres_smallbank_crash.py
```

Bằng chứng nằm trong `experiments/crash-recovery/postgres/smallbank-<run>/`:
run metadata, cấu hình đã che mật khẩu, observation/fault, snapshot trước/sau,
log PostgreSQL, log BenchBase, output BenchBase nếu có và result.json. BenchBase
bị ngắt có thể chưa xuất raw CSV/summary; không coi output thiếu là một lượt
benchmark hoàn chỉnh và không lấy TPS của phần chạy bị ngắt thay cho baseline.

## Cách diễn giải

- RTO tính từ trước lời gọi kill tới truy vấn accounts thành công, gồm thời gian
  dừng client và khởi động lại có chủ động. Ghi cùng định nghĩa khi so với MySQL.
- Tính toàn vẹn kiểm tra số hàng, NULL và orphan. Hash trước/sau có thể khác vì
  SmallBank thực hiện các giao dịch cập nhật hợp lệ; script không yêu cầu hash giữ nguyên.
- Không có commit-ACK journal cho transaction BenchBase nên RPO của workload này
  để null/chưa đo. Không suy ra RPO bằng 0 từ row count hoặc từ workload phụ trợ.
- Quan sát transaction trước khi gửi Docker kill có độ trễ; không khẳng định trạng
  thái chính xác của transaction tại thời điểm tín hiệu được xử lý.
- Đây chưa phải kiểm chứng đầy đủ tính đúng ngữ nghĩa của mọi transaction.

Lượt crash bằng `scripts/postgres/recovery.py crash` là phép kiểm chứng riêng về
ACK và tính nguyên tử của chuyển tiền trong schema phụ trợ. Giữ riêng hai loại
kết quả và không gộp chúng thành cùng một workload.
