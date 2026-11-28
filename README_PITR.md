# PITR01 — Khôi phục trước giao dịch xóa nhầm (MySQL/InnoDB)
## Mục tiêu
Chạy độc lập với Crash Recovery. Chứng minh backup toàn phần + binary log phục hồi dữ liệu đến đúng tọa độ trước một giao dịch DELETE đã COMMIT.

Sơ đồ: seed gốc → source riêng → full backup + tọa độ → 3 transaction hợp lệ → chụp trạng thái kỳ vọng + stop position → xóa 1.000 checking → restore backup vào target riêng → replay đến stop position → so sánh 3 bảng.

## Cài đặt
Giải nén ZIP tại root repository Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB; ZIP chứa các đường dẫn tương ứng. Không thay thế file cũ của CR01–CR04. WSL Ubuntu + Docker Desktop, Python 3, image recovery-lab-mysql:8.4, backup seed đã xác minh SHA-256 tại results/mysql/baseline_trial_01/benchbase_pre_baseline.sql.

1. Build image client riêng (có mysqlbinlog 8.4.13 từ RPM Oracle Linux 9 chính thức):
~~~bash
docker build -t recovery-lab-mysql-binlog:8.4.13 docker/mysql-binlog-tools
docker run --rm --network none recovery-lab-mysql-binlog:8.4.13 --version
~~~
Nếu build không thành công, lưu log để kiểm tra repo/dependency/GPG; không bỏ kiểm tra GPG và không sửa container mysql-db.

2. Chạy một lượt pilot từ root repository:
~~~bash
bash scripts/mysql/pitr/pitr01_accidental_delete.sh --confirm-lab
~~~
Tạo hai container/volume độc lập, không có cổng publish hay network. Script chỉ thao tác SQL trên hai container được tạo cho lượt chạy. Không xóa hay sửa mysql-db, mysql-seed-check, seed backup hoặc kết quả CR04. Không chạy đồng thời benchmark vì các container tạm thời dùng tài nguyên CPU/RAM/đĩa. Sau lượt chạy, container dừng nhưng các volume, log, backup được giữ. Lưu ý sẽ sử dụng thêm dung lượng đĩa (hai bản seed + backup + logs).

## Hình thành lỗi có chủ đích
Ba giao dịch hợp lệ (COMMIT riêng), dùng hai custid nhỏ nhất:
- chuyển 100 từ checking A sang checking B;
- tăng savings A 250;
- tăng checking B 75.
Sau khi backup t0, lưu full hash, số dư và cấu trúc tại điểm t1. DELETE ORDER BY custid LIMIT 1000 trên bảng checking ở source rồi COMMIT t2. Kỳ vọng 999.000 checking tại source sai (missing_checking=1000). Recovery target là t1, không phải t2.

## Chỉ số và điều kiện PASS
- Giữ ba giao dịch hợp lệ: so sánh số dư hai khách hàng trước khi xóa.
- Loại bỏ DELETE: checking và hai bảng còn lại 1.000.000/bảng; missing_checking, missing_savings = 0.
- SHA-256 kết quả truy vấn đã sắp xếp theo custid của cả 3 bảng trùng với trạng thái đã chụp ngay trước DELETE. Với name dùng HEX, bal dùng CAST AS DOUBLE để giữ giá trị FLOAT theo cùng DBMS. Đây là so sánh nội dung logic, không so sánh byte file tablespace.
- CHECK TABLE cho 3 bảng = OK.
- Binlog decode hợp lệ phải có UPDATE và không có DELETE; binlog lỗi phải có DELETE từ checking. Replay dùng output mặc định có BINLOG statements, không replay văn bản DECODE-ROWS.
- Không dùng timestamp tròn giây làm ranh giới replay. Backup position được in trong dump (--source-data=2), target position chụp trước DELETE ở source không có concurrent client; --stop-position loại event bắt đầu đúng offset target.

## Thời gian (monotonic)
pitr_result.csv chứa backup_ms, binlog_collection_ms (sao chép log và hash), replay_payload_ms (tạo replay SQL), target_provision_ms (khởi tạo target), restore_ms (import full backup và kiểm hash), replay_ms (kiểm hash replay + apply), restore_replay_elapsed_ms, verification_ms và pitr_recovery_ms. pitr_recovery_ms bắt đầu khi target đã sẵn sàng, đến khi kiểm tra toàn bộ dữ liệu; không gồm tạo backup/provision/copy log, không phải RTO end-to-end từ lúc người dùng phát hiện DELETE. UTC event log dùng đối chiếu, không lấy timestamp UTC trừ nhau để tính timing.

## Xem kết quả
~~~bash
D=$(ls -dt results/mysql/pitr01_* | head -1)
cat "$D/pitr_result.csv"
cat "$D/backup_position.tsv" "$D/pitr_target_position.tsv" "$D/post_delete_position.tsv"
cat "$D/integrity_after_delete.tsv" "$D/integrity_recovered.tsv"
cat "$D/balances_backup.tsv" "$D/balances_expected.tsv" "$D/balances_recovered.tsv"
diff -u "$D/hashes_expected.tsv" "$D/hashes_recovered.tsv"
cat "$D/check_table.tsv"
cat "$D/resources.txt"
~~~

Kết quả PASS chỉ chứng minh phục hồi đúng điểm đã chọn trong kịch bản cố định này; ba giao dịch hợp lệ được bảo toàn. Không suy diễn RPO=0 cho crash workload ngẫu nhiên. PITR01 là pilot kiểm chứng đúng đắn; BenchBase và 5 lượt định lượng có thể bổ sung sau khi pilot PASS. Không so sánh trực tiếp thời gian PITR với RTO crash recovery.

## Tài liệu tham khảo
- MySQL 8.4 mysqldump: https://dev.mysql.com/doc/refman/8.4/en/mysqldump.html
- Recovery using event positions: https://dev.mysql.com/doc/refman/8.4/en/point-in-time-recovery-positions.html
- mysqlbinlog: https://dev.mysql.com/doc/refman/8.4/en/mysqlbinlog.html
- Oracle Linux 9 MySQL 8.4 RPM repository: https://yum.oracle.com/repo/OracleLinux/OL9/MySQL84/community/x86_64/

## Trạng thái kiểm thử
Đã kiểm tra bash -n, guard --confirm-lab, chạy toàn luồng bằng Docker mock (seed và binlog giả, thời gian không phải số benchmark). Chưa build image hoặc chạy tích hợp với MySQL/Docker thực tế.
