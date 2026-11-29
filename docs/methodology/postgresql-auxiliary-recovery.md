# Bộ PostgreSQL phụ trợ: recovery.py

> Tài liệu này mô tả CLI phụ trợ của `scripts/postgres/recovery.py`, không phải bộ CR01–CR04/PITR01 matched dùng cho đối chiếu hiện tại. Để chạy bộ chính, xem [quy trình đối chiếu](matched-trials.md) và [danh mục PostgreSQL](../../scripts/postgres/README.md). Các mốc RTO, workload và ACK bên dưới có phạm vi riêng; không gộp với kết quả SmallBank matched. Lớp `Lab` và các helper trong file vẫn được mã mới sử dụng.


Tài liệu trình bày cách triển khai và vận hành hai kịch bản Crash Recovery và PITR trên PostgreSQL 17, bao gồm tạo sự cố, xác định điểm phục hồi, ghi nhận giao dịch và kiểm chứng dữ liệu.

## 1 Điều kiện thực hiện

- Docker Desktop sử dụng Linux containers và Docker CLI kết nối được Engine.
- Python 3.10 trở lên; runner sử dụng thư viện chuẩn của Python.
- Dịch vụ `dbms-postgres` được cấu hình bằng `docker-compose.yml`.
- File `.env` có thông tin kết nối PostgreSQL theo `.env.example`.
- Dữ liệu SmallBank đã được tạo và nạp bằng BenchBase trong `public.accounts`, `public.checking` và `public.savings`.
- Các client database và workload bên ngoài được dừng trong suốt thời gian thực nghiệm.
- Dung lượng lưu trữ đáp ứng bản backup toàn cluster trong container nguồn, bản backup trên host và volume phục hồi.

Cấu hình hiện tại sử dụng các tablespace mặc định và WAL archive trên named volume tại `/wal-archive`. Runner kiểm tra PostgreSQL major 17, `wal_level`, `archive_mode`, `fsync`, `synchronous_commit`, `full_page_writes` và `track_activities` trước khi tạo dữ liệu thử nghiệm.

Lệnh khởi động:

```powershell
docker compose up -d --build postgres
```

Compose có healthcheck `pg_isready` qua TCP và giới hạn tài nguyên bằng
`DB_CPUS` và `DB_MEMORY` trong `.env`. Giá trị mặc định tạm thời là 2 CPU và
2 GB RAM; cần thống nhất cùng giới hạn với MySQL trước các lượt đo chính thức.
Áp dụng thay đổi Compose bằng `docker compose up -d --build --wait postgres`;
lệnh này có thể tạo lại container để cập nhật cấu hình và giữ data/WAL named volume.

Kiểm tra cấu hình trước khi khởi động và xác minh sau khi áp dụng:

```powershell
docker compose config --quiet
docker compose up -d --build --wait postgres
docker inspect dbms-postgres --format '{{.State.Health.Status}}'
docker inspect dbms-postgres --format '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}'
docker exec dbms-postgres sh -c 'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT version(), pg_is_in_recovery();"'
```

`healthy` xác nhận server chấp nhận kết nối; truy vấn SQL xác nhận khả năng
truy vấn và phiên bản thực tế. Hai mốc này không thay thế successful probe
để kết thúc phép đo RTO. Nếu chưa ghi đè giới hạn mặc định, inspect phải trả
`2000000000 2147483648` (NanoCPUs và byte RAM).

Giữ lại image ID và digest để ghi nhận đúng image dùng trong thí nghiệm:

```powershell
$postgresImageId = docker inspect dbms-postgres --format '{{.Image}}'
docker image inspect $postgresImageId --format '{{.Id}} {{json .RepoDigests}}'
```

Image build cục bộ có thể không có RepoDigest; khi đó ghi rõ image ID và
không tự điền digest. Chưa đổi tag `postgres:17` hoặc nâng cấp image trong lúc
chuẩn bị chuỗi đo; chỉ build/pull phiên bản mới khi đã thống nhất môi trường.

Việc tạo schema và nạp dữ liệu SmallBank được thực hiện bằng BenchBase trước khi chạy recovery. Các lệnh trong tài liệu này không bao gồm bước tạo và nạp SmallBank.

## 2 Các lệnh vận hành

Thực hiện tại thư mục gốc repository:

| Lệnh | Chức năng |
|---|---|
| `python scripts/postgres/recovery.py preflight` | Kiểm tra môi trường, cấu hình và dữ liệu đầu vào |
| `python scripts/postgres/recovery.py writer-check` | Kiểm tra khả năng quan sát transaction đang chạy |
| `python scripts/postgres/recovery.py backup` | Tạo và xác minh physical base backup |
| `python scripts/postgres/recovery.py crash` | Thực hiện Crash Recovery và kiểm chứng |
| `python scripts/postgres/recovery.py pitr` | Tạo backup, gây xóa nhầm và thực hiện PITR |
| `python scripts/postgres/recovery.py all` | Thực hiện crash rồi PITR, dừng nếu một kịch bản thất bại |

Trình tự thực hiện:

```powershell
python scripts/postgres/recovery.py preflight
python scripts/postgres/recovery.py writer-check
python scripts/postgres/recovery.py all
```

Chỉ chuyển sang bước tiếp theo khi lệnh trước kết thúc thành công. Mã thoát `0` biểu thị các điều kiện kiểm tra của lệnh được đáp ứng; mã thoát `1` biểu thị lỗi hoặc dữ liệu không đạt kiểm tra.

Các tùy chọn:

| Tùy chọn | Mặc định | Ý nghĩa |
|---|---|---|
| `--container` | `dbms-postgres` | Container PostgreSQL nguồn |
| `--transactions` | `20` | Số giao dịch được xác nhận trước sự cố; với crash là ngưỡng tối thiểu |
| `--timeout` | `180` | Thời gian chờ cho readiness, archive hoặc workload, tính bằng giây |
| `--backup-timeout` | `1800` | Timeout của thao tác backup, copy hoặc verify, tính bằng giây |

Ví dụ:

```powershell
python scripts/postgres/recovery.py crash --transactions 20
python scripts/postgres/recovery.py pitr --transactions 20 --backup-timeout 1800
```

Lệnh `pitr` tạo backup mới cho từng lần chạy. Lệnh `backup` riêng phục vụ kiểm tra bước sao lưu và không phải bước bắt buộc trước `pitr`.

## 3 Dữ liệu kiểm chứng và ghi nhận giao dịch

Mỗi lần chạy tạo một schema `recovery_<UUID>` gồm:

| Bảng | Nội dung |
|---|---|
| `accounts` | Hai tài khoản có số dư ban đầu lần lượt là 1.000.000.000 và 0 |
| `journal` | Số thứ tự và nhãn của giao dịch chuyển tiền |

Mỗi transaction trừ một đơn vị ở tài khoản 1, cộng một đơn vị vào tài khoản 2 và thêm một dòng journal. Ba thao tác nằm trong cùng transaction.

Sau khi `psql` trả kết quả thành công cho transaction có COMMIT, client ghi số thứ tự vào `commit-acks.jsonl`, flush và fsync file. Nhật ký này nằm trên host, ngoài database được gây sự cố.

Với N dòng journal, invariant yêu cầu số dư lần lượt bằng `1000000000-N` và `N`. Các giao dịch tồn tại trong database nhưng không có ACK đã ghi được thống kê riêng trong `present_without_recorded_ack`.

Workload này phục vụ kiểm chứng atomicity và durability. Khi báo cáo số đo, cần ghi rõ đây là workload chuyển tiền có theo dõi ACK. Các phép đo BenchBase SmallBank được tổ chức và phân tích riêng.

## 4 Kiểm tra đầu vào và snapshot

Lệnh `preflight` kiểm tra kết nối Docker, container nguồn, cấu hình PostgreSQL, volume, tablespace và client đang kết nối. Dữ liệu SmallBank được kiểm tra về số hàng, NULL và orphan; dataset rỗng hoặc không đạt điều kiện sẽ bị từ chối.

Một snapshot SmallBank sử dụng transaction `REPEATABLE READ READ ONLY`, tổng hợp cả ba bảng trong cùng snapshot. Checksum MD5 được tính từ các chunk có thứ tự theo `custid`. Kết quả được dùng để đối chiếu dữ liệu logic; PostgreSQL page checksum là cơ chế kiểm tra khác.

Lệnh `writer-check` tạo schema phụ trợ và thực hiện một transaction có `pg_sleep(3)`. Connection writer được định danh bằng `application_name=writer_<schema>`. Runner quan sát PID, query, transaction start và wait event trong `pg_stat_activity`, sau đó để transaction commit bình thường. Lệnh này không gây crash; schema thử nghiệm được giữ lại để kiểm tra.

## 5 Kịch bản Crash Recovery

1. Ghi nhận cấu hình, LSN, thống kê archiver/checkpointer và snapshot SmallBank.
2. Tạo dữ liệu chuyển tiền trong schema riêng và chạy writer.
3. Chờ đủ ACK tối thiểu; quan sát đúng writer ở trạng thái active, `wait_event_type=Timeout` và `wait_event=PgSleep`.
4. Ghi mốc sự cố, thực hiện `docker kill --signal=KILL dbms-postgres` và dừng writer.
5. Khởi động lại cùng container trên data volume nguồn.
6. Thực hiện SELECT vào bảng journal và chờ `pg_is_in_recovery() = false`.
7. Đối chiếu ACK, journal, số dư và snapshot SmallBank; thu thập log PostgreSQL.

PostgreSQL phục hồi trên data files và WAL hiện có. Kịch bản này không khôi phục base backup.

RTO được đo từ mốc bắt đầu gây sự cố, ghi nhận trước lời gọi kill, đến khi truy vấn bảng thành công. Thời gian bao gồm điều phối Docker, chờ writer kết thúc và khởi động lại. Kiểm tra checksum đầy đủ được thực hiện sau mốc truy vấn thành công.

RPO được ghi nhận theo số giao dịch đã ACK nhưng thiếu sau phục hồi. Phép đo áp dụng cho tập giao dịch được theo dõi; không quy đổi thành RPO theo giây.

Việc quan sát writer và gửi kill có độ trễ điều phối. Bằng chứng ghi trạng thái quan sát được trước khi gọi Docker; không xác định chính xác trạng thái transaction tại thời điểm hệ điều hành xử lý tín hiệu.

## 6 Kịch bản PITR do xóa nhầm

1. Tạo schema thử nghiệm, sau đó lấy physical backup bằng `pg_basebackup -Fp -Xs --checkpoint=fast`.
2. Xác minh backup trong container bằng `pg_verifybackup`, sao chép ra host và xác minh lại bản host qua mount read-only.
3. Thực hiện N giao dịch sau khi backup hoàn tất; lưu ACK và snapshot tại target.
4. Tạo named restore point `before_delete_<UUID>`, ghi LSN và tên WAL segment; switch WAL rồi chờ archive có nội dung khớp segment nguồn.
5. Thực hiện thêm một giao dịch hợp lệ sau target, sau đó DELETE N dòng journal trước target và COMMIT.
6. Tạo mốc sau lỗi và xác nhận WAL archive, ghi nhận archive đã chứa cả các thay đổi sau target.
7. Tạo volume mới, sao chép base backup và chạy `pg_verifybackup /target` trên bản trong volume phục hồi.
8. Tạo `recovery.signal`, thiết lập ownership, khởi chạy container cùng image ID với nguồn và mount WAL archive read-only.
9. Phục hồi đến named target rồi promote; chờ truy vấn journal thành công.
10. Đối chiếu dữ liệu phục hồi với snapshot tại target, kiểm tra invariant và xác nhận giao dịch sau target không còn trong trạng thái phục hồi.

Các tham số phục hồi:

| Tham số | Giá trị |
|---|---|
| `archive_mode` | `off` |
| `hot_standby` | `off` |
| `restore_command` | `cp /wal-archive/%f %p` |
| `recovery_target_name` | Restore point của lần chạy |
| `recovery_target_timeline` | `current` |
| `recovery_target_action` | `promote` |

Container phục hồi không công bố cổng host và sử dụng network `none`; các truy vấn kiểm tra thực hiện qua `docker exec`. Thao tác DELETE chỉ tác động journal trong schema thử nghiệm. Ba bảng SmallBank được giữ nguyên và đối chiếu tại target.

RTO PITR bắt đầu trước khi tạo volume và sao chép backup, kết thúc khi truy vấn thành công sau promotion. Thời gian tạo backup, chuẩn bị dữ liệu và gây lỗi không nằm trong RTO này. Giao dịch hợp lệ sau target bị loại theo chủ đích của PITR và được ghi riêng khi diễn giải RPO.

Checkpoint fast được dùng trong bước chuẩn bị backup trước workload PITR. Điều kiện checkpoint và backup cần được ghi nhận khi thiết kế các phép đo so sánh.

## 7 Bằng chứng thực nghiệm

| Đường dẫn | Nội dung |
|---|---|
| `experiments/crash-recovery/postgres/<run>/` | Bằng chứng Crash Recovery |
| `experiments/pitr/postgres/<run>/` | Bằng chứng PITR |
| `experiments/setup/postgres/<run>/` | Kiểm tra đầu vào, writer hoặc backup riêng |
| `backups/postgres/<run>/base/` | Bản backup vật lý trên host |

Các file chính:

| File | Nội dung |
|---|---|
| `run.json`, `result.json` | Định danh lần chạy, SHA-256 runner và kết quả |
| `preflight.json`, `smallbank-preflight.json` | Cấu hình và kiểm tra dữ liệu đầu vào |
| `commit-acks.jsonl` | Giao dịch đã được client ghi nhận thành công |
| `inflight-observation.json`, `fault.json` | Writer quan sát được và cách tạo sự cố |
| `initial-state.json`, `target-state.json`, `recovered-state.json` | Trạng thái phục vụ đối chiếu |
| `smallbank-*.json` | Snapshot SmallBank |
| `backup.json`, `backup_manifest.json` | Thông tin backup và xác minh |
| `target.json`, `after-fault-archive.json` | Target, LSN và WAL archive |
| `restore-resources.json`, `restore-copy-verification.json` | Tài nguyên restore và xác minh bản copy |
| `source-server.log`, `restore-server.log` | Log PostgreSQL để đối chiếu recovery |

File được sinh theo bước thực tế đã thực hiện. Lần chạy thất bại lưu `passed=false` và nguyên nhân trong `result.json`. Lỗi thu thập log được lưu ở file lỗi tương ứng. Khi phân tích, đối chiếu hash runner và các artifact của cùng lần chạy.

## 8 Quản lý tài nguyên

Mỗi lần chạy sử dụng tên schema, container và volume riêng. Backup tạm tại `/tmp/recovery_base_<UUID>`, bản backup host, schema thử nghiệm và volume phục hồi được giữ lại để kiểm tra.

Thông tin tài nguyên PITR nằm trong `restore-resources.json`. Có thể dừng container phục hồi để giải phóng RAM. Khi dọn dữ liệu, xác định đúng tài nguyên của lần chạy cần xóa và giữ nguyên data volume cùng WAL archive nguồn. Không sử dụng `docker compose down -v` để dọn kết quả thực nghiệm.

File `.env` và backup toàn cluster không đưa vào Git. Bằng chứng nhẹ như manifest, snapshot và kết quả JSON được quản lý cùng tài liệu thực nghiệm.

## 9 Kiểm thử

Kiểm thử logic:

```powershell
python -B -m unittest discover -s tests -t . -p "test_*.py" -v
```

Kiểm thử tích hợp writer trên PostgreSQL thật:

```powershell
$env:RECOVERY_DOCKER_TESTS = "1"
python -B -m unittest discover -s tests -t . -p "test_*.py" -v
Remove-Item Env:\RECOVERY_DOCKER_TESTS
```

Integration test gọi `writer-check` và yêu cầu Docker cùng dữ liệu đầu vào sẵn sàng. Kết quả test logic, quan sát writer và thực nghiệm recovery là các loại bằng chứng riêng. Việc nghiệm thu recovery căn cứ vào truy vấn sau phục hồi, ACK, invariant, snapshot và log của kịch bản tương ứng.

## 10 Điều kiện diễn giải kết quả

Runner sử dụng một writer tuần tự qua Docker CLI. RTO phản ánh thời gian phục hồi có cả chi phí điều phối trên host. RPO chỉ áp dụng cho các giao dịch có theo dõi ACK. Backup và WAL archive cùng host không bao phủ sự cố mất toàn bộ host.

Khi so sánh với MySQL/InnoDB, cần giữ tương đương tài nguyên, dữ liệu, workload, cấu hình độ bền và định nghĩa mốc đo. Failover, hỏng dữ liệu vật lý và tải BenchBase đa luồng cần thiết kế thực nghiệm riêng.

## Tài liệu tham khảo

- [PostgreSQL 17 — Continuous Archiving and PITR](https://www.postgresql.org/docs/17/continuous-archiving.html)
- [PostgreSQL 17 — pg_basebackup](https://www.postgresql.org/docs/17/app-pgbasebackup.html)
- [PostgreSQL 17 — pg_verifybackup](https://www.postgresql.org/docs/17/app-pgverifybackup.html)
- [PostgreSQL 17 — Monitoring Statistics](https://www.postgresql.org/docs/17/monitoring-stats.html)
