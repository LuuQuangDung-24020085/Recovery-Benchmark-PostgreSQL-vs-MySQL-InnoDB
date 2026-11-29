# PITR01 PostgreSQL: phục hồi trước DELETE

Điểm thực thi chính: `scripts/postgres/matched_recovery.py --scenario pitr01`. `scripts/postgres/postgres_smallbank_pitr.py` gọi chuyển tiếp sang cùng runner. `legacy_main()` trong file chuyển tiếp giữ triển khai cũ để tra cứu, không được gọi bởi `main()` hiện tại.

## Quy trình hiện tại

1. Kiểm môi trường, tạo nguồn PostgreSQL riêng và nạp/kiểm seed chung. Không xóa dữ liệu trên `dbms-postgres` để tạo lỗi PITR.
2. Tạo physical base backup và xác minh vật liệu phục hồi.
3. Thực hiện ba giao dịch hợp lệ: chuyển 100 giữa checking khách 0/1, cộng 250 savings khách 0, cộng 75 checking khách 1.
4. Lưu snapshot đích, tạo named restore point và xác nhận WAL chứa target đã archive.
5. DELETE 1000 checking đầu tiên theo custid và COMMIT trên nguồn riêng; xác nhận lỗi.
6. Restore backup vào đích riêng, replay WAL đến restore point và promotion.
7. Kiểm dữ liệu phục hồi khớp toàn bộ snapshot target, gồm số dư nghiệp vụ và những dòng đã xóa.

Không thực hiện bước chèn trả 100 dòng vào nguồn chính của triển khai cũ. Nguồn/đích thử nghiệm và volume được giữ để đối chiếu; container thử nghiệm được dừng sau xử lý theo runner.

## Lập chính sách và thực thi

Chạy trong Ubuntu/WSL, từ thư mục gốc:

```bash
python3 -B scripts/postgres/matched_recovery.py --scenario pitr01
```

Không có `--execute`, lệnh chỉ in chính sách. Lệnh sau thực thi thật trên nguồn/đích PITR riêng:

```bash
python3 -B scripts/postgres/matched_recovery.py --scenario pitr01 --execute
```

Nếu dùng file chuyển tiếp, giữ nguyên `--scenario pitr01`; mặc định parser của nó là PITR02, không thuộc phạm vi chính. Chạy lặp qua [matched-trials](matched-trials.md) với `--scenarios pitr01 --trials 3`.

## Đầu ra và mốc thời gian

Mặc định: `results/raw/postgres-aligned/pitr01/<mã_lượt>/`, hoặc thư mục con suite. Các tệp chính: `backup.json`, `backup_manifest.json`, `fault.json`, thông tin tài nguyên, `smallbank-target.json`, `smallbank-restored.json`, `result.json`.

`pitr_recovery_ms` bao quanh restore, replay/promotion và kiểm chứng. Không gồm chuẩn bị nguồn, backup, thu thập WAL và cấp phát volume. `replay_ms` PostgreSQL bao gồm startup đích; MySQL chuẩn bị đích rỗng trước restore nên hai công đoạn không tương đương nội bộ. Các container PITR riêng không tự thừa hưởng giới hạn2 CPU/2 GiB của Compose.

Khớp snapshot target chứng minh đúng điểm phục hồi; không tự chứng minh RPO toàn workload bằng 0. Phân biệt với [PITR phụ trợ có nhật ký ACK](postgresql-auxiliary-recovery.md). PITR02 còn trong mã cho mở rộng, không gộp vào PITR01.
