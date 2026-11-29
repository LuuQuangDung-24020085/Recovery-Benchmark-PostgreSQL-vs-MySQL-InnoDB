# MySQL/InnoDB – Crash Recovery (4 script WSL Bash)

Dành cho project Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB.
MySQL container cố định: mysql-db; database benchmark: benchbase; volume /var/lib/mysql.
Chỉ dùng trên lab disposable. Tất cả script yêu cầu --confirm-crash, và CR04 còn yêu cầu --confirm-reset.

## Cài đặt
Các script đã nằm trong scripts/mysql/crash/ của repository. Khi cần chạy lặp cùng PostgreSQL, xem [quy trình đối chiếu](../../../docs/methodology/matched-trials.md); wrapper `scripts/mysql/run_mysql_recovery_wsl.py` chuẩn bị các bản sao LF để chạy trong WSL.
Mở WSL, cd tới thư mục repository. Không chạy đồng thời nhiều script.
Đóng các session BenchBase khác trước khi chạy. Đảm bảo Docker Desktop, mysql-db và JDK đang hoạt động.
Script xác thực MySQL qua MYSQL_ROOT_PASSWORD trong container (không in mật khẩu).

## Chạy từng kịch bản (mỗi lệnh = một trial)
```bash
bash scripts/mysql/crash/cr01_before_commit.sh --confirm-crash
bash scripts/mysql/crash/cr02_during_commit.sh --confirm-crash
bash scripts/mysql/crash/cr03_after_commit.sh --confirm-crash
bash scripts/mysql/crash/cr04_random_workload.sh --confirm-crash --confirm-reset
```

CR01: transfer 100 giữa hai hàng, giữ transaction chưa commit, xác nhận marker rồi SIGKILL; kỳ vọng cả hai hàng trở lại 1000/1000.
CR03: transfer giống nhau, chỉ SIGKILL sau khi mysql client chạy COMMIT thành công và marker COMMIT_ACK; kỳ vọng 900/1100.
CR01–03 tạo bảng probe riêng theo trial trong recovery_lab, không sửa SmallBank. Bảng và log được giữ lại để đối chiếu.

CR02 có 2 mode:
- --mode=auto (mặc định): chọn debug nếu Debug Sync đang bật, nếu không chọn observed.
- --mode=debug: yêu cầu bản build debug riêng có sync point bgc_after_sync_stage_before_commit_stage. Worker báo signal rồi bị giữ tại điểm này, observer xác nhận signal trước khi kill. Nếu không xác nhận signal, script dừng, không kill. Kỳ vọng COMMITTED vì điểm sau binlog sync. Không sử dụng kết quả timing debug để so sánh hiệu năng baseline.
- --mode=observed: dùng được trên MySQL release. Tạm đặt binlog_group_commit_sync_delay=1000000 và no_delay_count=0; khôi phục giá trị cũ khi kết thúc. Quan sát PROCESSLIST_INFO=COMMIT của đúng connection trước SIGKILL. Có độ trễ giữa quan sát và lệnh kill, marker COMMIT_ACK có thể chưa được ghi dù COMMIT đã hoàn tất; đây chỉ là crash trong cửa sổ COMMIT quan sát được, không chứng minh điểm 2PC nội bộ chính xác. Nếu không quan sát được hoặc marker ACK đã tới thì báo MISSED_WINDOW. Chấp nhận trạng thái 1000/1000 hoặc 900/1100; không chấp nhận thay đổi dở dang. Cấu hình delay là can thiệp có chủ đích; không dùng RTO của mode này thay cho benchmark chuẩn.
- Nếu restore_delay.log báo lỗi, kiểm tra và khôi phục cấu hình delay/count bằng giá trị trong original_delay.tsv trước thí nghiệm tiếp theo.

CR04:
- Kiểm SHA-256 seed theo hash gốc đã xác minh. Sau xác nhận reset, DROP chỉ DB benchbase và import file seed; kiểm counts/missing FK và tổng số dư gốc. Không đụng file backup.
- Đọc XML smallbank_crash.xml, yêu cầu 300s, 100 requests/s, 1 terminal, scale 1, SERIALIZABLE, 6 transaction weights như baseline.
- Chạy từ thư mục phân phối BenchBase để config/plugin.xml được tìm thấy.
- Kế hoạch crash: ngẫu nhiên 60–240 giây từ lần quan sát UPDATE đầu tiên (proxy cho workload onset, không phải timestamp đo của BenchBase). Chạy lại cùng offset bằng --offset=150, thay số tương ứng. Dùng cùng lịch offset khi so sánh DBMS; phải giữ anchor tương đương.
- Nếu workload chết trước điểm crash, không kill. Sau restart, lưu kết quả BenchBase dù client thoát vì mất kết nối. Kiểm tra lại counts và missing records. Không khẳng định mọi transaction được bảo toàn từ aggregate SmallBank.
- Có thể đặt BENCHBASE_HOME, JAVA_BIN, REPO_ROOT qua biến môi trường nếu đường dẫn cài đặt khác.

## Kết quả
Mỗi script tạo results/mysql/cr0X_<UTC timestamp>/ riêng.
- settings.tsv, before_crash.tsv, after_crash.tsv: cấu hình và trạng thái LSN/dirty page/binlog.
- recovery.csv: RTO từ ngay trước phát lệnh docker kill đến truy vấn SELECT 1 xác thực thành công; bao gồm restart Docker và polling. exit_code=137 là bằng chứng SIGKILL.
- recovery.log, kill.log, start.log: nhật ký.
- client.tsv, client.err, initial.tsv, after.tsv, verification.csv: đối chiếu transaction (CR01–03).
- mode.txt, crash_window.txt, commit_observed.tsv hoặc debug_observer.tsv, restore_delay.log: bằng chứng CR02.
- CR04: seed_sha256.txt, integrity_before.tsv, integrity_after.tsv, crash_offset.csv, run.log, benchbase_exit.csv, benchbase/ (output BenchBase), verification.csv.
- RTO là độ sẵn sàng SQL trong container, không phải RTO end-to-end của client. Các script dùng SIGKILL container, không phải mất điện; OS/cache/volume vẫn tồn tại. Không dùng crash log aggregate để suy ra RPO chính xác.
- Chạy 1 lượt pilot từng kịch bản; chỉ sau khi pilot đạt, chạy các lượt chính thức. CR04 restore seed mỗi lượt. Báo cáo correctness CR01–03 riêng với RTO benchmark CR04.

Kiểm tra cú pháp hoặc mô phỏng không thay thế thực nghiệm trên Docker/MySQL/BenchBase. Kết luận một lượt thực tế dựa vào thư mục kết quả, bằng chứng cửa sổ lỗi, readiness và kiểm chứng dữ liệu của đúng lượt đó.
