# Crash theo thời điểm COMMIT

Đây là bộ ACK phụ trợ. Bộ CR01–CR04/PITR01 đối chiếu hai hệ hiện tại được hướng dẫn tại [matched-trials.md](matched-trials.md). Xem [danh mục script PostgreSQL](../../scripts/postgres/README.md) để phân biệt các điểm chạy.

Bộ kiểm thử này xác minh tính nguyên tử và độ bền của các giao dịch có ID và
nhật ký client lưu ngoài PostgreSQL. Workload là chuyển tiền trong schema phụ trợ
riêng cho mỗi lượt, không phải giao dịch BenchBase SmallBank. Không gộp số đo hay
RPO của bộ này với kết quả crash dưới tải SmallBank đã chạy trước đó.

## Các kịch bản

| Kịch bản | Điểm gây crash | Trạng thái giao dịch mục tiêu sau recovery |
|---|---|---|
| before-commit | Cập nhật xong nhưng chưa gửi COMMIT; backend idle in transaction | Không được có hiệu lực |
| during-commit | COMMIT đang chạy, chặn tại deferred constraint trigger bằng advisory lock | Không được có hiệu lực vì gate nằm trước durable commit |
| after-commit | psql đã xử lý thành công COMMIT và host đã ghi ACK, flush/fsync journal | Giao dịch phải còn đầy đủ |
| random | Timer chọn ngẫu nhiên theo seed sau các giao dịch chuẩn bị, writer tiếp tục chạy | Đối chiếu các giao dịch đã ACK và giải quyết kết quả UNKNOWN |

Pha during-commit là một điểm kiểm soát xác định trong lúc thực thi COMMIT, trước
khi ghi nhận commit bền vững. Nó không mô phỏng chính xác mọi thời điểm bên trong
WAL flush và không ép một transaction đã commit phải bị rollback. Nếu cần kiểm
thử đúng điểm ghi commit record hoặc fsync thì cần instrumentation trong server
hay cơ chế fault injection riêng. Quan sát pg_stat_activity với query COMMIT đơn
thuần không đủ bằng chứng; runner yêu cầu advisory wait và blocker tồn tại.

Gate là deferred constraint trigger trên bảng journal trong schema thử nghiệm.
Một session phụ giữ advisory lock; trigger chỉ chờ lock khi custom setting của
writer được bật cho giao dịch mục tiêu. Không thay đổi cấu hình độ bền toàn cluster.

## Ghi nhận và kiểm chứng

Mỗi transaction gồm trừ một đơn vị, cộng một đơn vị và chèn ID vào journal trong
cùng transaction. Schema mới bắt đầu với hai số dư 1.000.000.000 và 0. Kết quả
kiểm tra journal và số dư phải khớp toàn bộ số transaction có hiệu lực; không chỉ
kiểm tra tổng tiền vì cập nhật thiếu một phần cũng cần bị phát hiện.

Client psql chạy với ON_ERROR_STOP=1. Marker ACK chỉ được phát sau khi COMMIT
thành công; host nhận marker và ghi client-events.jsonl bằng flush và fsync trước
khi tính nó là ACK bền vững trong bộ kiểm thử. File có các event attempt,
commit-submit và ack. commit-submit chỉ là ý định gửi lệnh, không phải ACK.

Transaction đã gửi COMMIT nhưng chưa ghi nhận ACK tại mốc sự cố được phân loại
UNKNOWN từ góc nhìn client. Runner tra ID sau recovery để biết nó có tồn tại
không; không gộp UNKNOWN vào số giao dịch đã ACK bị mất. Độ trễ đọc stdout có thể
làm số UNKNOWN theo quan sát host lớn hơn số ACK thực sự chưa đến psql.

RPO được báo theo số giao dịch đã ACK bị mất trong tập được theo dõi, không phải
RPO theo giây và không phải RPO của mọi giao dịch SmallBank. Các snapshot SmallBank
trước/sau phải giữ nguyên vì bộ này không tạo workload ghi lên public SmallBank.

RTO tính từ trước gọi Docker kill tới truy vấn bảng thành công sau recovery, gồm
dừng client và khởi động lại có chủ động. Quan sát trước khi gọi Docker có độ trễ
đến lúc tín hiệu được xử lý. before-commit và during-commit giữ gate đến khi kill;
random không khẳng định một pha transaction cụ thể tại thời điểm tín hiệu đến.

## Chạy lần lượt

Tại thư mục gốc repository trong PowerShell, giữ Docker Desktop và dbms-postgres
chạy, đóng BenchBase và các client đang ghi database:

```powershell
# Kiểm chứng cả bốn kịch bản, mỗi kịch bản một lượt
python scripts/postgres/commit_phase_crash.py all --runs 1

# Sau khi bộ trên đạt, chạy thêm bốn lượt mỗi kịch bản để tổng cộng đủ năm lượt
python scripts/postgres/commit_phase_crash.py all --runs 4 --seed 20261129
```

Có thể chạy từng kịch bản bằng tên trong bảng. --transactions mặc định 20 giao
dịch đã ACK trước giao dịch mục tiêu. Random dùng --seed 20261128 mặc định, với
delay trong 0,2–1,5 giây; lưu delay thực tế. Seed lặp lại lựa chọn thời gian chờ,
không bảo đảm lặp lại chính xác lịch thực thi hay thời điểm tín hiệu.

Mỗi suite có thư mục riêng trong experiments/commit-phases/postgres/. Mỗi lượt lưu
run.json, client-events.jsonl, phase-evidence.json, fault.json, client state tại
sự cố và cuối lượt, recovered-state.json, snapshot SmallBank, log client/server và
result.json. Suite-result.json ghi số lượt dự kiến, hoàn thành và thống kê từng
pha; chỉ passed khi đủ các lượt và tất cả đạt. Lượt lỗi dừng suite để kiểm tra.

Script kill rồi start lại nguồn trên cùng volume; giữ schema và artifact để đối
chiếu, không xóa các kết quả baseline, crash SmallBank, PITR hoặc WAL cũ.

## Cơ sở kỹ thuật

https://www.postgresql.org/docs/17/sql-createtrigger.html
https://www.postgresql.org/docs/17/explicit-locking.html#ADVISORY-LOCKS
https://www.postgresql.org/docs/17/app-psql.html
