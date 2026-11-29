# Tổ chức file và chuẩn bị Git

## Quy tắc đặt file

- `scripts/common/`: công cụ dùng cho cả hai hệ.
- `scripts/postgres/`, `scripts/mysql/`: điều phối và thao tác riêng từng hệ. Nội dung thực thi các file Bash/PowerShell MySQL hiện có được giữ nguyên.
- `benchbase/configs/`: chỉ chứa cấu hình tải. Các script chạy PostgreSQL nằm trong `scripts/postgres/`; công cụ kiểm tra BenchBase nằm trong `scripts/common/`.
- `tests/common/`, `tests/postgres/`, `tests/mysql/`: kiểm thử theo nhóm mã nguồn.
- `docs/setup/`: cài đặt; `docs/methodology/`: phương pháp và kịch bản.
- `scripts/README.md` và README từng nhóm: danh mục file và điểm chạy; `benchbase/README.md`, `docker/README.md`: vai trò cấu hình môi trường.
- `evaluation/`: xử lý kết quả; `results/`: đầu ra do bộ đo sinh ra.
- `experiments/`: khung kịch bản và nhật ký cục bộ; chỉ tài liệu khung và `.gitkeep` thuộc mã nguồn.

Kết quả đo, seed, backup và báo cáo đã sinh được giữ trên máy. `.gitignore` ngăn thêm mới chúng vào Git; không xóa hoặc đổi đường dẫn đầu ra cũ. File đã được theo dõi từ trước không tự bị bỏ theo dõi khi thêm quy tắc ignore.

## Những nhóm đã chuyển

| Vị trí trước | Vị trí mới |
|---|---|
| Công cụ build/check BenchBase, kiểm tra cấu hình, đọc seed và đối chiếu seed ở `scripts/postgres/` | `scripts/common/` |
| `mysql_peer_runtime.py`, `run_mysql_baseline.py`, `run_mysql_recovery_wsl.py` ở `scripts/postgres/` | `scripts/mysql/` |
| `BUILD_PAIR.md`, `PREMEASUREMENT.md`, `SMALLBANK_SEED.md` ở `scripts/postgres/` | `docs/setup/benchbase-build-pair.md`, `premeasurement.md`, `smallbank-seed.md` |
| `scripts/postgres/MATCHED_TRIALS.md` | `docs/methodology/matched-trials.md` |
| `README_PITR.md`, `README_PITR02.md`, `README_RECOVERY_TRIALS.md` | `docs/methodology/mysql-pitr.md`, `mysql-pitr02.md`, `mysql-recovery-trials.md` |
| `docs/ROLE1_MYSQL_EXECUTION.md` | `docs/setup/mysql-recovery.md` |
| Ba mảnh cấu hình `docs/mysql*` | `docs/setup/examples/mysql/` |
| Kiểm thử build/config/seed chung trước ở `tests/postgres/` | `tests/common/` |
| Kiểm thử runtime và baseline MySQL trước ở `tests/postgres/` | `tests/mysql/` |
| Ba script baseline/crash/PITR PostgreSQL trước ở `benchbase/scripts/` | `scripts/postgres/` |
| Công cụ `inspect_benchbase.py` trước ở `benchbase/scripts/` | `scripts/common/inspect_benchbase.py` |

`benchbase/` không còn là package Python và không còn thư mục script. File `scripts/postgres/postgres_smallbank_pitr.py` vẫn được giữ làm điểm gọi sang `matched_recovery.py`; tham số thực thi không đổi. Với phạm vi PITR01, chọn rõ `--scenario pitr01`.

Lệnh cũ có đường dẫn đã chuyển cần dùng đường dẫn mới. CLI/tham số giữ nguyên; import Python chuyển sang package của repository. Có thể gọi trực tiếp file hoặc dùng `python -m scripts.common.premeasurement_check`.

## Kiểm tra trước khi stage

Chạy từ thư mục gốc repository:

```powershell
git status
git --no-pager diff --name-only --diff-filter=U
git --no-pager diff --check
git --no-pager diff --cached --check
python -B -m unittest discover -s tests -t . -p "test_*.py" -v
```

Nếu `--diff-filter=U` còn file thì cần xử lý xung đột. Các thay đổi đã stage từ quá trình merge cần được rà riêng; sắp xếp thư mục không tự tạo commit hoặc kết thúc merge.

Sau khi đã kiểm tra, chủ động stage mã nguồn, tài liệu và việc di chuyển:

```powershell
git add -A -- .env.example .gitignore .gitattributes README.md docker-compose.yml docker benchbase scripts tests evaluation docs experiments
git add -u -- README_PITR.md README_PITR02.md README_RECOVERY_TRIALS.md
git --no-pager diff --cached --name-status
git --no-pager diff --cached --check
```

Đây là lệnh hướng dẫn để người thực hiện chủ động chạy. Dòng thứ hai ghi nhận việc ba README ở gốc được chuyển vào `docs/`; chỉ chạy khi các đường dẫn cũ vẫn có trong index. `git add -A` ghi nhận file mới và đường dẫn cũ bị di chuyển; các file chưa theo dõi bị ignore được bỏ qua. Không dùng `-f` để thêm kết quả đo.

Danh sách staged không được chứa `.env`, seed SQL, backup, JAR, log hoặc nội dung từng lượt trong `experiments/` và `results/`. Nếu đã stage nhầm từ trước, bỏ stage riêng trước khi commit. Không dùng `git clean`, xóa volume hoặc xóa kết quả để làm sạch Git.

## Công bố kết quả

Khi cần công bố bộ số liệu/bản Word, chuẩn bị gói riêng có manifest và nguồn, hoặc chủ động chọn bản báo cáo để quản lý phiên bản. Không bỏ quy tắc ignore toàn bộ đầu ra chỉ để đưa một bảng tổng hợp lên Git.
