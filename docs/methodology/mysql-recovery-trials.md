# MySQL Recovery Benchmark — chạy lặp CR01–CR04 và PITR01–PITR02

Phạm vi bộ đối chiếu chính là CR01–CR04 và PITR01, mỗi kịch bản ba lượt. Các ví dụ `--suite=all`/năm lượt dưới đây mô tả đầy đủ khả năng của script gốc, có thể gồm PITR02. Để chỉ chạy phạm vi chính và xử lý xuống dòng Bash trong WSL, xem [quy trình đối chiếu](matched-trials.md) và [danh mục MySQL](../../scripts/mysql/README.md).

## 1. Cài đặt
Sử dụng `scripts/mysql/run_recovery_trials.sh` cùng các script CR/PITR trong
repository. Yêu cầu WSL Bash, Python 3, Git, Docker Desktop, seed gốc đã xác minh,
hai image MySQL/binlog tools và BenchBase/Java như lúc chạy pilot.
Chạy từ thư mục root repository trên WSL, không chạy lệnh bash trực tiếp trong
PowerShell (nếu đang ở PowerShell, gõ wsl trước).

## 2. Chạy 5 lượt cho mỗi kịch bản

Chạy tất cả, 30 lượt tuần tự:

~~~bash
bash scripts/mysql/run_recovery_trials.sh --confirm-lab --suite=all
~~~

Chạy riêng Crash Recovery (20 lượt):
~~~bash
bash scripts/mysql/run_recovery_trials.sh --confirm-lab --suite=crash
~~~

Chạy riêng PITR (10 lượt):
~~~bash
bash scripts/mysql/run_recovery_trials.sh --confirm-lab --suite=pitr
~~~

Chỉ một kịch bản, mặc định 5 lượt:
~~~bash
bash scripts/mysql/run_recovery_trials.sh --confirm-lab --scenario=cr02
~~~

Có thể thêm --trials=1 để smoke test, --cooldown=5 (mặc định), hoặc
--keep-going để tiếp tục sau một lượt FAIL nếu kiểm tra main DB vẫn đạt.
Không tự retry hoặc biến FAIL thành PASS. Mặc định dừng khi có FAIL.
Lượt bị lỡ cửa sổ COMMIT là FAIL/không hợp lệ; ghi nhận số lượt đó,
không loại âm thầm rồi tính chỉ trên lượt thành công mà không công bố số FAIL.
Nếu cần thêm lượt, dùng --scenario với --trials=N; đây là batch khác.

LƯU Ý: xác nhận --confirm-lab cho phép SIGKILL mysql-db và reset database
benchbase của CR04 từ seed đã xác minh. Không sử dụng trên hệ thống thật.
Các lần chạy tuần tự, không đồng thời với benchmark khác. Wrapper kiểm tra
mysql-db đang chạy, cấu hình durability và group-commit delay/count bằng
0/0 trước/sau các lượt crash, giữ nguyên ID container. Nếu không đạt thì
dừng, không tự thay cấu hình hoặc restart mù.

## 3. Dữ liệu, CR02 và CR04
- CR01–03: mỗi lượt tạo bảng probe mới, không đụng SmallBank.
- CR04: mỗi lượt reset dữ liệu logic từ seed trước khi chạy BenchBase; không
  tái tạo toàn bộ volume, nên lịch sử vật lý/binlog vẫn có thể khác giữa lượt.
- CR02 chỉ chạy --mode=observed vì MySQL release hiện tại không có Debug Sync.
  PASS không chứng minh crash đúng ranh giới nội bộ 2PC.
- CR04: rút 5 offset khác nhau trong 60..240 giây trước khi chạy, ghi plan.csv.
  Khi chạy PostgreSQL, dùng lại chính các mốc đó (cùng định nghĩa điểm bắt đầu).
  Muốn chạy lại cùng mốc thì nhập danh sách theo thứ tự trial:
~~~bash
bash scripts/mysql/run_recovery_trials.sh --confirm-lab --scenario=cr04 --offsets=82,123,166,207,238
~~~
Ví dụ trên là các mốc minh họa; thay bằng giá trị thật của plan.csv.
- PITR01/02: tạo 2 container + 2 volume riêng mỗi lượt, không đụng mysql-db.
- CR04 và PITR02 dùng 300s/100 req/s giống pilot. 10 lượt workload cần khoảng
  50 phút đo workload theo cấu hình, chưa gồm seed/backup/recovery;
  tổng cả batch có thể hơn một giờ. Không chạy đồng thời.

## 4. Dung lượng và cleanup (tùy chọn)
Mặc định GIỮ toàn bộ container/volume và bằng chứng như pilot. 10 lượt PITR
sẽ tạo 20 volume mới. Xem dung lượng trước:
~~~bash
df -h .
docker system df
~~~
Disk chứa results và VHD Docker Desktop có thể khác nhau. Không dùng
docker system prune / docker volume prune để dọn mù.

Nếu đã đồng ý bỏ database source/target của **lượt PITR mới sau khi PASS**:
~~~bash
bash scripts/mysql/run_recovery_trials.sh --confirm-lab --suite=pitr --cleanup-pitr-on-pass
~~~
Cờ này chỉ xóa hai container đã dừng cùng hai volume của đúng lượt mới,
sau khi kiểm tra tên, container ID, mount, kết quả PASS và file bằng chứng.
Giữ full backup, raw binlog, replay SQL, log, hash, CSV. Không xóa tài nguyên
cũ, seed hay mysql-db; không xóa khi trial FAIL. Dọn lỗi => dừng batch.
Nếu muốn giữ nguyên database để truy vấn lại, không dùng cờ này.

## 5. Xem kết quả batch
~~~bash
B=$(ls -dt results/mysql/recovery_batch_* | head -1)
cat "$B/plan.csv"
cat "$B/scenario_counts.csv"
cat "$B/trials.csv"
cat "$B/summary_by_scenario.csv"
~~~
- batch_metadata.json: thời gian, Git commit, trạng thái repo, Docker, options.
- plan.csv: tất cả lượt dự kiến, offset CR04.
- trials.csv: từng lượt đã thử (kể cả FAIL/INTERRUPTED), đường dẫn result_dir và log_file.
- scenario_counts.csv: planned/attempted/pass/fail/not_run.
- summary_by_scenario.csv: n, mean, median, min, max, sample_stddev của chỉ số
  trên các lượt PASS có giá trị, phân nhóm theo kịch bản; luôn báo số FAIL/not_run.
- logs/: stdout/stderr của các child, log cleanup nếu được bật.
- Tất cả thư mục kết quả gốc của child vẫn lưu trong results/mysql và không bị ghi đè.

CR01–04: rto_ms là từ lúc phát SIGKILL tới SQL probe thành công, verification
tách riêng theo child. CR04 client_outcome có thể CLIENT_DISRUPTED dù recovery
vẫn PASS (đây là hai tiêu chí khác nhau).
PITR: pitr_recovery_ms (restore đến verified), restore_ms, replay_ms,
verification_ms. Chỉ PITR02 hiện có incident_to_verified_ms (sau xác nhận sự
cố đến verified, bao gồm cả chuẩn bị target và binlog); PITR01 để trống.
Không gộp rto_ms CR và PITR thành cùng một metric. Không tính RPO giây bằng
số dòng hoặc suy ra từ verification; các script chưa đo RPO chính xác.
CR01–03 là giao dịch probe nhỏ; không suy rộng thành RTO workload SmallBank.
PITR01/02 có khối lượng replay và chi phí verification khác nhau.
Khi so với PostgreSQL cần đồng nhất ranh giới thời gian, cấu hình durability,
workload, kích thước seed logic và phương pháp chuẩn bị môi trường.

## 6. Kiểm thử
Đã kiểm tra bash -n, guard --confirm-lab, và mô phỏng 30 lượt PASS với child
scripts/Docker giả, dừng khi CR02 lỗi, keep-going và cleanup opt-in đúng đối tượng.
Không phải kết quả benchmark thật. Chưa chạy benchmark trên WSL của dự án.
