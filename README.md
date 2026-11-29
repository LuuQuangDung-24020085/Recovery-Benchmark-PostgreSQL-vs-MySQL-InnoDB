# Phục hồi dữ liệu PostgreSQL và MySQL/InnoDB

Bộ thực nghiệm so sánh phục hồi sau dừng đột ngột (**Crash Recovery**) và khôi phục đến điểm trước thao tác xóa nhầm (**PITR**). PostgreSQL dùng WAL và bản sao lưu vật lý; MySQL/InnoDB dùng redo/undo cho crash, dump SQL và binlog cho PITR.

## Cấu trúc project

| Đường dẫn | Vai trò |
|---|---|
| `docker-compose.yml`, `.env.example` | Hai dịch vụ và cấu hình mẫu dùng chung |
| `docker/{postgres,mysql}/` | Image và cấu hình riêng từng hệ |
| `docker/mysql-binlog-tools/` | Công cụ đọc/phát lại binlog |
| `benchbase/configs/{postgres,mysql}/` | Cấu hình tải SmallBank |
| `scripts/common/` | Kiểm tra seed/cấu hình, build/kiểm tra BenchBase và đối chiếu hai hệ |
| `scripts/postgres/` | Chạy BenchBase PostgreSQL, nạp seed, CR01–CR04/PITR và kiểm chứng ACK phụ trợ |
| `scripts/mysql/` | Baseline/crash/PITR và chuẩn bị runtime MySQL |
| `tests/{common,postgres,mysql}/` | Kiểm thử logic ngoại tuyến theo nhóm |
| `evaluation/` | Tổng hợp chỉ số, kiểm chứng, trực quan hóa |
| `docs/setup/`, `docs/methodology/` | Cài đặt, dữ liệu đầu vào và phương pháp đo |
| `docs/architecture/`, `docs/reports/` | Kiến trúc và báo cáo |
| `experiments/` | Khung kịch bản và nhật ký cục bộ |
| `results/{raw,processed,figures}/` | Minh chứng gốc, bảng tổng hợp và hình sinh ra |

JAR, seed SQL, backup, dữ liệu volume và kết quả chạy không thuộc phần mã nguồn. Đầu ra hiện có được giữ nguyên đường dẫn để bảo toàn liên kết minh chứng và script phân tích.

Danh mục và vai trò từng file: [scripts chung](scripts/README.md), [common](scripts/common/README.md), [PostgreSQL](scripts/postgres/README.md), [MySQL](scripts/mysql/README.md), [cấu hình BenchBase](benchbase/README.md), [Docker](docker/README.md).

## Môi trường và khởi động

- Docker Desktop với Linux containers; Ubuntu/WSL cho BenchBase và Bash.
- Python 3.10 trở lên; công cụ Python và kiểm thử hiện tại dùng thư viện chuẩn.
- Java/Maven phù hợp bản BenchBase thực tế. Kiểm tra hai profile từ cùng nguồn và Java trước khi so sánh.
- Seed SmallBank chung: `accounts`, `checking`, `savings`, mỗi bảng 1.000.000 dòng. Seed là đầu vào riêng, không phân phối trong repository.

Từ thư mục gốc repository, tạo `.env` theo `.env.example`, điền cấu hình cục bộ rồi chạy:

```powershell
docker compose config --quiet
docker compose up -d --build --wait postgres mysql
docker compose ps
```

PostgreSQL: `dbms-postgres`, `127.0.0.1:5434`. MySQL: `mysql-db`, `127.0.0.1:3307`. Container chính mặc định 2 CPU/2 GiB. Nguồn/đích PITR riêng có chính sách tài nguyên theo script; không suy giới hạn container chính cho mọi container.

## Chuẩn bị bộ đo

Thực hiện trong Ubuntu/WSL, tại thư mục gốc repository:

```bash
python3 -B scripts/common/premeasurement_check.py
python3 -B scripts/common/check_benchbase_pair.py --help
python3 -B scripts/common/prepare_mysql_seed.py --help
python3 -B scripts/postgres/smallbank_seed.py --help
python3 -B scripts/common/verify_common_seed_pair.py --help
```

`--help` chỉ hiển thị tham số. Seed, cấu hình kết nối và distribution BenchBase cần chuẩn bị riêng trên máy chạy. Nạp lại seed thay dữ liệu ba bảng, vì vậy phải dừng workload trước khi thực hiện.

- [Chuẩn bị trước khi đo](docs/setup/premeasurement.md).
- [Build hai profile BenchBase](docs/setup/benchbase-build-pair.md).
- [Chuẩn hóa và nạp seed](docs/setup/smallbank-seed.md).
- [Thiết lập PostgreSQL](docs/setup/postgresql-recovery.md).
- [Thiết lập MySQL](docs/setup/mysql-recovery.md).

## Chạy kịch bản so sánh

Chạy lần lượt, không chạy đồng thời hai benchmark trên cùng máy. Crash dừng và khởi động lại container; bộ đo có thể reset ba bảng SmallBank. PITR tạo nguồn/đích riêng, backup và volume cần dung lượng lưu trữ.

### PostgreSQL

In kế hoạch ba lượt cho mỗi mục, không thực thi lỗi hoặc reset:

```bash
python3 -B scripts/postgres/run_matched_trials.py \
  --scenarios baseline,cr01,cr02,cr03,cr04,pitr01 --trials 3 --offsets 60,120,180
```

Chỉ thêm `--execute` sau khi chuẩn bị seed, distribution và Java theo [quy trình đo đối chiếu](docs/methodology/matched-trials.md). Dùng `--pg-dist`, `--mysql-dist`, `--java-bin`, `--mysql-java` để chỉ rõ runtime; không giả định đường dẫn `/home/...` mặc định tồn tại trên máy khác.

### MySQL/InnoDB

```bash
python3 -B scripts/mysql/run_mysql_baseline.py --help
python3 -B scripts/mysql/run_mysql_recovery_wsl.py --help
bash scripts/mysql/run_recovery_trials.sh --help
```

Xem [chạy lặp MySQL](docs/methodology/mysql-recovery-trials.md), [PITR01 MySQL](docs/methodology/mysql-pitr.md) và [CR01–CR04 MySQL](scripts/mysql/crash/README.md). Đặt cùng số lượt và offset cho hai hệ; mặc định các launcher có thể khác nhau.

Mã PITR02 được giữ để tái lập/mở rộng tại [hướng dẫn PITR02](docs/methodology/mysql-pitr02.md). Lệnh ví dụ chính chỉ chọn CR01–CR04 và PITR01.

## Chỉ số và giới hạn

- RTO crash: từ ngay trước SIGKILL đến `SELECT 1` thành công, gồm restart; kiểm chứng cuối thực hiện riêng.
- PITR: tính restore, replay/promotion và kiểm chứng; phân biệt với chuẩn bị backup hay hạ tầng đích.
- CR02 kiểm chứng nguyên tử trong cửa sổ quan sát, không chứng minh hai hệ dừng tại cùng điểm nội bộ.
- Giao dịch kiểm soát có ACK và tải SmallBank là hai phạm vi khác nhau. RPO chưa đo giữ `null`, không tự thay bằng 0.

`scripts/postgres/commit_phase_crash.py` và `recovery.py` giữ vai trò kiểm chứng ACK phụ trợ; không trộn kết quả với bộ SmallBank hiện tại. Xem [kiểm chứng COMMIT/ACK](docs/methodology/postgresql-commit-phases.md).

`recovery.py` đồng thời cung cấp lớp `Lab` và helper cho bộ matched, nên vẫn là phụ thuộc cần giữ. File gọi PITR `scripts/postgres/postgres_smallbank_pitr.py` chuyển tiếp sang `matched_recovery.py`; chọn rõ `--scenario pitr01` vì parser hiện mặc định PITR02. Baseline và CR04 cấp thấp chạy thật khi gọi thông thường; bộ điều phối không có `--execute` chỉ in kế hoạch.

## Kiểm thử ngoại tuyến

```powershell
python -B -m unittest discover -s tests -t . -p "test_*.py" -v
```

Lệnh chạy cả ba nhóm `common`, `postgres`, `mysql`. Kiểm thử tích hợp cần điều kiện riêng; kiểm thử logic không thay thế thực nghiệm DBMS.

## Chuẩn bị Git

`.gitignore` loại `.env`, seed/backup, log, kết quả và báo cáo sinh ra. Khung thư mục được giữ bằng `.gitkeep`. `.gitattributes` quy định LF cho Bash/Python để chạy trong WSL.

Rà danh sách file theo [hướng dẫn tổ chức và Git](docs/setup/repository-layout.md) trước khi commit. Không dùng `git add .` khi chưa kiểm tra; nếu repository đang merge, chỉ kết thúc merge sau khi xử lý và kiểm tra đầy đủ thay đổi.
