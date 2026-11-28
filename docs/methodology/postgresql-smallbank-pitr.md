# PITR khi xóa nhầm dữ liệu SmallBank

Chạy script bằng Python 3 trong Ubuntu/WSL, sau khi đóng các client và workload
khác trên database nguồn:

```powershell
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/benchbase/scripts/postgres_smallbank_pitr.py
```

## Quy trình

1. Kiểm tra dữ liệu và cấu hình; tạo schema phụ trợ; lấy physical base backup.
2. Verify backup nguồn, bản host và ghi metadata, dung lượng cùng thời gian từng pha.
3. Chạy SmallBank thật 60 giây ở rate 100, một terminal, SERIALIZABLE, cùng mix baseline.
4. Chờ BenchBase hoàn tất và các client đóng; xác nhận dữ liệu có thay đổi hợp lệ.
5. Chụp snapshot target, tạo restore point và xác nhận WAL chứa target đã archive.
6. Lưu 100 dòng checking với custid 1..100 ra file trước khi xóa; DELETE và COMMIT.
7. Xác nhận nguồn thiếu đúng 100 dòng và archive đã bao gồm sự cố.
8. Restore base backup vào volume mới, verify bản copy, replay WAL đến named target.
9. Xác nhận snapshot của cả ba bảng khớp target, bao gồm 100 dòng đã xóa.
10. Sau kiểm chứng, chèn trả các dòng gốc vào nguồn bằng dữ liệu đã lưu và kiểm tra
    snapshot nguồn khớp target. Dừng container restore để giải phóng RAM; giữ backup,
    volume, container và toàn bộ bằng chứng.

PITR và bước chèn trả nguồn là hai thao tác khác nhau. Kết quả phục hồi được
kiểm chứng trên volume mới trước khi sửa nguồn. Bước sửa nguồn không tính vào RTO
và cho phép lượt tiếp theo bắt đầu với dataset đầy đủ. Nếu sửa nguồn không đạt,
script báo fail; không tiếp tục bộ lặp.

## Đo và bằng chứng

Bằng chứng nằm ở `experiments/pitr/postgres/sb-<run>/`, backup host ở
`backups/postgres/sb-<run>/base/`. Script tạo thêm các bản backup tạm và volume
phục hồi; mỗi lượt chiếm thêm dung lượng và không tự xóa chúng.

- `benchbase-output/`, `benchbase-console.log`: workload hợp lệ sau backup.
- `checking-before-delete.json`, `fault.json`, `smallbank-damaged.json`: dữ liệu gốc và DELETE đã commit.
- `smallbank-target.json`, `smallbank-restored.json`: snapshot tại target và sau PITR.
- `smallbank-source-repaired.json`: dữ liệu nguồn sau khi chèn trả.
- `result.json`: target, RTO, thời gian copy/verify và startup/replay/probe, kết quả từng kiểm tra.

RTO không bao gồm backup, tạo workload, gây lỗi hoặc sửa nguồn. Thời gian replay
được báo cùng startup và probe, không coi đây là thời gian replay thuần của engine.
RPO của từng giao dịch BenchBase chưa đo vì chưa có commit-ACK journal. Kiểm tra ACK
của workload phụ trợ được ghi riêng trong `auxiliary_ack_validation`.

Không khẳng định backup stack PostgreSQL và MySQL tương đương nếu một bên physical,
một bên logical. Khi so sánh, công bố phương pháp backup và giữ cùng định nghĩa đo.
