# Công cụ dùng chung

| File | Vai trò | Tác động khi chạy |
|---|---|---|
| `premeasurement_check.py` | Kiểm SHA256 seed và tham số XML của hai hệ | Đọc tệp, không truy cập database |
| `prepare_mysql_seed.py` | Kiểm dump seed gốc; tùy chọn xuất CSV dùng chuyển dữ liệu | Không truy cập database; `--output` tạo gói mới |
| `check_benchbase_pair.py` | Đối chiếu commit nhúng trong JAR, Java/runtime và bytecode | Không build, không chạy workload |
| `build_benchbase_pair.py` | Build hai profile từ cùng nguồn và JDK | Tạo clone/build/distribution riêng; Maven có thể tải dependency |
| `verify_common_seed_pair.py` | Đối chiếu dữ liệu MySQL và PostgreSQL với seed | Đọc database; PostgreSQL dùng khóa SHARE tạm thời khi kiểm chứng |
| `inspect_benchbase.py` | Đọc metadata/hash JAR PostgreSQL và checkout nguồn cục bộ | Ghi `docs/architecture/benchbase-provenance.json`; không benchmark |
| `__init__.py` | Khai báo package Python | Không phải lệnh vận hành |
| `.gitkeep` | Giữ thư mục khi trống | Có thể giữ hoặc bỏ |

`prepare_mysql_seed.py` nằm trong nhóm chung vì nguồn dữ liệu là dump MySQL nhưng CSV xuất ra dùng để chuẩn hóa dữ liệu cho cả hai hệ. `verify_common_seed_pair.py` dùng các helper riêng PostgreSQL; nó không phải một gói độc lập tách khỏi repository.

## Lệnh xem tham số

```bash
python3 -B scripts/common/premeasurement_check.py --help
python3 -B scripts/common/prepare_mysql_seed.py --help
python3 -B scripts/common/check_benchbase_pair.py --help
python3 -B scripts/common/build_benchbase_pair.py --help
python3 -B scripts/common/verify_common_seed_pair.py --help
```

`inspect_benchbase.py` không có parser `--help`; không chạy nó với `--help` để chỉ xem hướng dẫn. Nó dùng đường dẫn cài đặt cố định `/home/nhan/database-recovery`, cần kiểm tra đường dẫn trước khi dùng ở máy khác. Công cụ kiểm tra hai profile có tham số rõ ràng là `check_benchbase_pair.py`.

Xem [chuẩn bị](../../docs/setup/premeasurement.md), [build BenchBase](../../docs/setup/benchbase-build-pair.md) và [seed](../../docs/setup/smallbank-seed.md). Mã nguồn nên lên Git; distribution, CSV, metadata và log sinh ra giữ riêng.
