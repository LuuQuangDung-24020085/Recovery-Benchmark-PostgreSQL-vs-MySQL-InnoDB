# PITR02 — Khôi phục sau xóa nhầm, với workload SmallBank (MySQL/InnoDB)

Kịch bản mở rộng, không nằm trong bộ đối chiếu chính CR01–CR04 và PITR01. Chỉ chạy khi chủ động chọn PITR02; xem [quy trình chính](matched-trials.md) cho phạm vi còn lại.

## Mục đích và phạm vi
PITR01 kiểm tra full backup + binlog với ba giao dịch hợp lệ có kiểm soát.
PITR02 tăng lượng thay đổi bằng chính BenchBase: 300 giây, 100 requests/s, 1 terminal,
scale factor 1, SERIALIZABLE, weights 15/15/15/25/15/15 (Amalgamate, Balance,
DepositChecking, SendPayment, TransactSavings, WriteCheck).

Không thay đổi script PITR01, CR01–CR04, file seed, cấu hình BenchBase gốc hay mysql-db.
Mỗi lần chạy tạo hai container và volume mới; source dùng cổng localhost tự cấp, target
không có network. BenchBase chạy với tài khoản riêng của source thật, mật khẩu ngẫu nhiên.
Quyền tài khoản: quyền trên benchbase.* do entrypoint cấp, cùng PROCESS và SELECT
trên performance_schema.* để đọc metric trên source riêng. Không dùng tài khoản gốc admin.

## Chạy một lần pilot

Giải nén ZIP vào root repository Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB.
Đã có binlog tools image từ PITR01 thì không cần build lại.

~~~bash
docker image inspect recovery-lab-mysql:8.4 >/dev/null
docker run --rm --network none recovery-lab-mysql-binlog:8.4.13 --version
bash scripts/mysql/pitr/pitr02_workload_delete.sh --confirm-lab
~~~

Môi trường mặc định:
- WSL Ubuntu + Docker Desktop + Python 3.
- Seed đã xác minh SHA-256: results/mysql/baseline_trial_01/benchbase_pre_baseline.sql.
- BenchBase: $HOME/database-recovery/dist/mysql/benchbase-mysql/benchbase.jar.
- Java: $HOME/.local/jdks/temurin-23/bin/java, fallback java trên PATH.
- Config: benchbase/configs/mysql/smallbank_crash.xml.
- Binlog tool: recovery-lab-mysql-binlog:8.4.13 (PITR01).

Có thể override JAVA_BIN và BENCHBASE_HOME nếu đường dẫn cài đặt khác.
Không chạy benchmark đồng thời trên MySQL chính hoặc workload khác khi đo.
Mỗi trial cần chỗ trống cho hai bản MySQL, full backup và binlog. Các container
được dừng nhưng không xóa sau khi kết thúc; kiểm tra resources.txt trước khi dọn.

## Quy trình

1. Khởi tạo source, import seed chuẩn 3 triệu dòng, xác minh SHA-256, counts, sums
   và hash nội dung cả 3 bảng.
2. Tạo full backup (mysqldump --single-transaction --source-data=2) và ghi start
   coordinate trong backup. Không có workload chạy đồng thời khi tạo backup.
3. Chạy BenchBase 300s ở source riêng. Kỳ vọng khoảng 30.000 requests, không
   giả định mọi request là một transaction ghi đã commit. Giữ summary và run.log.
   Nếu client exit khác 0, không có summary EXIT hợp lệ hoặc DB còn session
   BenchBase/transaction đang hoạt động, dừng trước DELETE.
4. Chụp stop coordinate ngay sau workload đã kết thúc, lưu hash kỳ vọng; kiểm
   tra coordinate không đổi lúc tính hash. Trước lỗi, 3 bảng vẫn đủ 1 triệu dòng/bảng.
5. DELETE FROM checking ORDER BY custid LIMIT 1000; COMMIT tại source riêng.
   Kiểm tra checking=999000, missing_checking=1000. Lưu vị trí sau DELETE.
6. Rotate, copy và checksum binlog. Decode phần tốt/phần lỗi để kiểm tra:
   phần tốt có UPDATE, không có INSERT/DELETE; phần lỗi có đúng 1000 DELETE row
   images trong một transaction và 1 Xid commit.
   Tạo replay SQL executable bằng mysqlbinlog với start/stop positions, không
   replay văn bản DECODE-ROWS. Dùng --disable-log-bin khi apply trên target.
7. Tạo target mới; restore full backup; hash backup-only phải khớp seed nhưng
   khác trạng thái sau BenchBase. Replay binlog tốt, loại bỏ DELETE đã commit.
8. Xác minh target: row count, missing relationships, hash đủ 3 bảng và
   CHECK TABLE. PASS chỉ khi toàn bộ tiêu chí đạt.

## Xem bằng chứng và kết quả

~~~bash
D=$(ls -dt results/mysql/pitr02_* | head -1)
cat "$D/pitr_result.csv"
cat "$D/workload_summary.csv"
cat "$D/binlog_transaction_counts.csv"
cat "$D/backup_position.tsv" "$D/pitr_target_position.tsv" "$D/post_delete_position.tsv"
cat "$D/integrity_after_delete.tsv" "$D/integrity_recovered.tsv"
diff -u "$D/hashes_backup.tsv" "$D/hashes_backup_only.tsv"
diff -u "$D/hashes_expected.tsv" "$D/hashes_recovered.tsv"
cat "$D/check_table.tsv"
cat "$D/script_exit_code.txt"
~~~

Hai lệnh diff trên không có output nếu các cặp hash bằng nhau. Hash dùng các
giá trị SELECT theo custid, HEX(name), CAST(bal AS DOUBLE); so sánh dữ liệu logic
trên cùng MySQL, không phải byte vật lý của tablespace. Hash backup phải khác
hash expected ở ít nhất một bảng balance. Nếu FAIL, giữ nguyên bằng chứng
và xem run.log, source.log, target.log, *.err, events.tsv.

## Metric
Các thời gian đều đo monotonic, UTC trong events.tsv để audit.

- backup_ms: tạo full backup.
- workload_ms: từ lúc launch BenchBase đến khi tiến trình trả kết quả, gồm warmup/
  startup hoặc hoàn tất output nếu có; measured elapsed_s lấy từ summary.
- binlog_collection_ms: copy/checksum binlog; replay_payload_ms: tạo executable SQL.
- target_provision_ms: khởi tạo target + kiểm phiên bản/settings.
- restore_ms: kiểm checksum full backup và import.
- replay_ms: kiểm checksum replay SQL và apply.
- backup_only_verification_ms: hash full backup-only trước replay.
- restore_replay_elapsed_ms: từ đầu restore đến hết replay, gồm kiểm tra backup-only.
- verification_ms: kiểm integrity, hash 3 bảng và CHECK TABLE sau replay.
- pitr_recovery_ms: từ trước restore đến hết verification, khi target đã sẵn sàng.
  PITR02 có hash backup-only đầy đủ nên cả pitr_recovery_ms và
  restore_replay_elapsed_ms gồm thêm chi phí này; khi so với PITR01 hãy trình bày
  riêng restore_ms và replay_ms hoặc báo cả verification_ms để tránh so sánh sai.
- incident_to_verified_ms: từ sau xác nhận damage đến hết verification, gồm rotate,
  inventory, copy/decode/export, provision, restore, replay, verification và overhead.
  Không bao gồm thời gian phát hiện sự cố ngoài đời thật.
- logged_write_commits: số Xid event trong phạm vi binlog tốt; không bằng số
  requests BenchBase vì đọc-only, abort, retry hoặc update không đổi dữ liệu.
- replay_bytes, collected_binlog_bytes: kích thước payload và file binlog thu thập.

Không gọi PITR02 là crash recovery: sai sót đã COMMIT, redo sẽ không tự hủy DELETE.
Không suy diễn RPO=0 cho mọi sự cố; hash bằng nhau chứng minh đúng trạng thái
logic ở mốc được chụp ngay trước lỗi, không phải danh sách transaction ACK đầy đủ.
Sau một pilot PASS, chạy 5 trial độc lập nếu cần median, min/max, mean, std; cùng
workload và cách xác định recovery point cho PostgreSQL. Không coi PITR01 và
PITR02 là hai lần lặp cùng kịch bản.

## Trạng thái kiểm thử
Đã chạy bash -n, guard xác nhận, và các kiểm thử Docker/Java mock:
full pipeline PASS, kiểm tra định dạng CSV, redaction, workload failure không
DELETE, dữ liệu target sai khiến FAIL. Số đo mock không phải benchmark.
Chưa chạy được tích hợp Docker/MySQL/BenchBase thực tế trong môi trường tạo
script; kết quả chính thức phải lấy trên WSL của dự án.

## Tham khảo
- https://dev.mysql.com/doc/refman/8.4/en/mysqldump.html
- https://dev.mysql.com/doc/refman/8.4/en/point-in-time-recovery-binlog.html
- https://dev.mysql.com/doc/refman/8.4/en/mysqlbinlog.html
- https://dev.mysql.com/doc/refman/8.4/en/mysqlbinlog-row-events.html
- https://docs.docker.com/engine/network/port-publishing/
