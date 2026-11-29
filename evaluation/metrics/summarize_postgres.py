"""Summarize saved PostgreSQL runs without executing database commands."""
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]


def stats(values):
    return {'median': statistics.median(values), 'min': min(values), 'max': max(values),
            'sample_stddev': statistics.stdev(values) if len(values) > 1 else None} if values else None


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def signature(directory, metadata, baseline=False):
    path = directory / ('run-01/config.redacted.xml' if baseline else 'config.redacted.xml')
    xml = ET.parse(path).getroot()
    workload = {key: xml.findtext(key) for key in ('isolation', 'batchsize', 'scalefactor', 'terminals', 'works/work/rate', 'works/work/weights')}
    workload['transaction_order'] = [n.text for n in xml.findall('transactiontypes/transactiontype/name')]
    return {'jar_sha256': metadata['jar_sha256'], 'image_id': metadata['image_id'],
            'resources': metadata.get('resources', metadata.get('nano_cpus_and_memory_bytes')),
            'workload': workload}


def validate_recovery(directory, scenario):
    if scenario == 'smallbank-pitr':
        target, restored = read(directory / 'smallbank-target.json'), read(directory / 'smallbank-restored.json')
        if target != restored or target != read(directory / 'smallbank-source-repaired.json'):
            raise RuntimeError(f'PITR snapshot mismatch: {directory.name}')
        fault = read(directory / 'fault.json')
        damaged = read(directory / 'smallbank-damaged.json')
        if fault['table'] != 'public.checking' or fault['deleted_rows'] != 100 or damaged['checking']['rows'] != target['checking']['rows'] - 100:
            raise RuntimeError(f'PITR deletion evidence mismatch: {directory.name}')
    else:
        target, restored = read(directory / 'smallbank-before.json'), read(directory / 'smallbank-after.json')
    for table in ('accounts', 'checking', 'savings'):
        if restored[table]['rows'] != target[table]['rows'] or restored[table]['null_custid'] != 0:
            raise RuntimeError(f'Row-count/NULL mismatch: {directory.name}/{table}')
        if restored[table]['null_name' if table == 'accounts' else 'null_balance']:
            raise RuntimeError(f'NULL data: {directory.name}/{table}')
    if restored['orphan_checking'] or restored['orphan_savings']:
        raise RuntimeError(f'Orphan data: {directory.name}')


def main():
    groups = {'smallbank-crash': ROOT / 'experiments/crash-recovery/postgres',
              'smallbank-pitr': ROOT / 'experiments/pitr/postgres'}
    report = {'generated_at': datetime.now(timezone.utc).isoformat(), 'groups': {}}
    records, signatures = [], []
    for scenario, directory in groups.items():
        runs, fingerprints = [], set()
        for path in sorted(directory.glob('*/result.json')):
            result = json.loads(path.read_text(encoding='utf-8'))
            if result.get('scenario') != scenario:
                continue
            row = {'scenario': scenario, 'run': path.parent.name, 'passed': result['passed'],
                   'rto_seconds': result.get('rto_seconds'), 'rpo': result.get('rpo_confirmed_lost_transactions')}
            if result['passed']:
                validate_recovery(path.parent, scenario)
                metadata = read(path.parent / 'run.json')
                fingerprint = signature(path.parent, metadata)
                signatures.append(fingerprint)
                fingerprints.add(json.dumps(fingerprint, sort_keys=True))
                row['runner_sha256'] = metadata.get('runner_sha256')
                if scenario == 'smallbank-pitr':
                    backup = read(path.parent / 'backup.json')
                    for field in ('basebackup_seconds', 'source_verify_seconds', 'host_copy_seconds', 'host_verify_seconds', 'backup_size_bytes'):
                        row[field] = backup[field]
                    for field in ('restore_copy_and_verify_seconds', 'startup_replay_probe_seconds', 'pitr_target_gap_seconds_observed'):
                        row[field] = result[field]
            runs.append(row)
            records.append(row)
        values = [r['rto_seconds'] for r in runs if r['passed'] and r['rto_seconds'] is not None]
        if len(fingerprints) > 1:
            raise RuntimeError(f'Multiple workload/image/resource configurations in {scenario}; group them before aggregation')
        report['groups'][scenario] = {'runs': runs, 'successful_runs': len(values),
            'failed_runs': sum(not r['passed'] for r in runs),
            'rto_seconds': stats(values),
            'note': 'All saved matching scenarios included; failures listed. Verify build/config equivalence before pooling future runs. BenchBase RPO is not measured.'}
        if scenario == 'smallbank-pitr':
            report['groups'][scenario]['phase_statistics'] = {
                field: stats([r[field] for r in runs if r['passed']])
                for field in ('basebackup_seconds', 'source_verify_seconds', 'host_copy_seconds', 'host_verify_seconds',
                              'backup_size_bytes', 'restore_copy_and_verify_seconds', 'startup_replay_probe_seconds', 'pitr_target_gap_seconds_observed')}
    baselines = []
    for directory in sorted((ROOT / 'experiments/baseline/postgres').iterdir()):
        if not directory.is_dir() or not (directory / 'result.json').exists():
            continue
        result, metadata = read(directory / 'result.json'), read(directory / 'run.json')
        measurements = read(directory / 'measurements.json')
        fingerprint = signature(directory, metadata, baseline=True)
        signatures.append(fingerprint)
        if result['passed'] and len(measurements) != result['runs']:
            raise RuntimeError(f'Incomplete baseline measurements: {directory.name}')
        for measurement in measurements:
            integrity = read(directory / f"run-{measurement['run']:02d}/integrity-after.json")
            if integrity != metadata['integrity_before']:
                raise RuntimeError(f'Baseline integrity mismatch: {directory.name}')
        baselines.append({'run': directory.name, 'passed': result['passed'], 'measurements': measurements,
                          'statistics': result.get('statistics')})
    report['baselines'] = baselines
    unique = {json.dumps(s, sort_keys=True) for s in signatures}
    report['common_configurations'] = [json.loads(value) for value in sorted(unique)]
    report['common_configuration_consistent'] = len(unique) == 1
    provenance_path = ROOT / 'docs/architecture/benchbase-provenance.json'
    if provenance_path.exists():
        provenance = read(provenance_path)
        commits = [line.split('=', 1)[1] for lines in provenance['embedded_build_metadata'].values()
                   for line in lines if line.startswith('git.commit.id.full=')]
        commit = commits[0] if len(set(commits)) == 1 else None
        report['build_provenance'] = {'embedded_commit': commit,
            'jar_hash_matches_all_saved_runs': all(s['jar_sha256'] == provenance['jar_sha256'] for s in signatures),
            'matching_clean_sources': [s['path'] for s in provenance['source_checkouts']
                                       if s['head'] == commit and s['working_tree_status'] == '']}
    wal_batches = []
    for path in sorted((ROOT / 'experiments/wal/postgres').glob('*/result.json')):
        result = read(path)
        measurements_path = path.parent / 'measurements.json'
        measurements = read(measurements_path) if measurements_path.exists() else []
        for row in measurements:
            directory = path.parent / f"run-{row['run']:02d}"
            before, after = read(directory / 'wal-before.json'), read(directory / 'wal-after.json')
            if before['postmaster_start'] != after['postmaster_start'] or before['stats_reset'] != after['stats_reset'] or row['wal_bytes_generated'] != int(after['wal_bytes']) - int(before['wal_bytes']):
                raise RuntimeError(f'WAL counter validation failed: {directory}')
        wal_batches.append({'run': path.parent.name, 'passed': result['passed'],
                            'measurements': measurements, 'statistics': result.get('statistics')})
    report['wal_measurements'] = wal_batches
    out = ROOT / 'results/processed/postgres'
    out.mkdir(parents=True, exist_ok=True)
    (out / 'recovery_summary.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    with (out / 'recovery_runs.csv').open('w', newline='', encoding='utf-8') as file:
        fields = list(dict.fromkeys(key for row in records for key in row)) or ['scenario', 'run', 'passed', 'rto_seconds', 'rpo']
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(records)
    report_dir = ROOT / 'docs/reports'
    report_dir.mkdir(parents=True, exist_ok=True)
    lines = ['# Kết quả thực nghiệm PostgreSQL ngày 28 tháng 11 năm 2026', '',
             'Đã chạy baseline và hai kịch bản phục hồi trên PostgreSQL với SmallBank thật. '
             'Các kết quả dưới đây được tổng hợp từ artifact đã lưu, gồm các lượt được liệt kê ở cuối báo cáo.', '',
             '## Cấu hình và phạm vi', '',
             'PostgreSQL 17.12, Java 21; CPU 2 và RAM 2 GiB; SmallBank scale factor 1, '
             'ba bảng có 1.000.000 dòng/bảng trước sự cố. Isolation SERIALIZABLE; một terminal; '
             'rate 100 request/giây; transaction mix 15,15,15,25,15,15 theo thứ tự Amalgamate, '
             'Balance, DepositChecking, SendPayment, TransactSavings, WriteCheck.', '',
             f"Đối chiếu hash JAR, image ID, CPU/RAM và tham số workload giữa các bộ đo: **{'khớp' if len(unique) == 1 else 'có khác biệt, cần xem JSON'}**.", '',
             'Các lượt dùng tiếp dataset hiện có, không reset số dư giữa các lượt. Kết quả phụ thuộc '
             'trạng thái checkpoint, cache và dữ liệu tại mỗi lượt; giữ toàn bộ lượt đo, không loại lượt cao hơn.', '',
             '## Baseline', '',
             'Mỗi lượt có 30 giây warm-up riêng và 60 giây đo; thống kê không gồm warm-up. '
             'Đây là phép đo ở rate cố định, không phải throughput tối đa hoặc số giao dịch commit mỗi giây.', '']
    for b in baselines:
        lines += [f"Bộ `{b['run']}`: {len(b['measurements'])} lượt; trạng thái {'đạt' if b['passed'] else 'không đạt'}.", '',
                  '| Chỉ số | Median | Min | Max | Độ lệch chuẩn mẫu |', '|---|---:|---:|---:|---:|']
        labels = {'throughput_rps': 'Throughput (request/s)', 'mean_latency_ms':'Latency trung bình (ms)',
                  'p95_latency_ms':'P95 mỗi lượt (ms)', 'p99_latency_ms':'P99 mỗi lượt (ms)'}
        for field, label in labels.items():
            s = b['statistics'][field]
            lines.append(f"| {label} | {s['median']:.3f} | {s['min']:.3f} | {s['max']:.3f} | {s['sample_stddev']:.3f} |")
        lines += ['', 'Median của P95/P99 giữa các lượt không phải percentile gộp toàn bộ request.', '']
    lines += ['## Phục hồi', '', '| Kịch bản | Lượt đạt | Lượt lỗi | RTO median (s) | Min (s) | Max (s) | Độ lệch chuẩn (s) |', '|---|---:|---:|---:|---:|---:|---:|']
    for scenario, group in report['groups'].items():
        s = group['rto_seconds']
        if s:
            lines.append(f"| {scenario} | {group['successful_runs']} | {group['failed_runs']} | {s['median']:.3f} | {s['min']:.3f} | {s['max']:.3f} | {s['sample_stddev']:.3f} |")
    lines += ['', 'Crash: RTO tính từ trước lời gọi kill tới truy vấn accounts thành công sau recovery; '
              'gồm thời gian dừng client BenchBase và khởi động lại có chủ động. Kiểm tra số hàng/NULL/orphan đạt; '
              'hash trước/sau được phép khác vì SmallBank có cập nhật hợp lệ. Không kết luận tính đúng ngữ nghĩa của mọi giao dịch chỉ từ các kiểm tra này.', '',
              'PITR: backup trước workload hợp lệ; sau khi workload kết thúc, tạo target, DELETE và COMMIT 100 dòng checking. '
              'Nguồn còn 999.900 dòng checking; phục hồi trên volume mới có lại 1.000.000 dòng và snapshot cả ba bảng khớp target. '
              'Sau kiểm chứng, chèn trả dòng gốc vào nguồn và kiểm tra nguồn; dừng container phục hồi, giữ bằng chứng. '
              'RTO PITR không gồm backup, workload, gây lỗi hay bước sửa nguồn.', '']
    phases = report['groups']['smallbank-pitr'].get('phase_statistics', {})
    if phases and phases['basebackup_seconds']:
        lines += ['## Chi phí PITR', '', '| Pha hoặc chỉ số | Median | Đơn vị |', '|---|---:|---|']
        for field, label, unit in [('basebackup_seconds','Tạo physical base backup','s'), ('source_verify_seconds','Verify backup nguồn','s'),
            ('host_copy_seconds','Chép backup ra host','s'), ('host_verify_seconds','Verify bản host','s'),
            ('restore_copy_and_verify_seconds','Chép và verify volume phục hồi','s'),
            ('startup_replay_probe_seconds','Khởi động, replay và probe','s'),
            ('backup_size_bytes','Dung lượng backup chưa nén','byte'), ('pitr_target_gap_seconds_observed','Khoảng target đến DELETE commit quan sát được','s')]:
            lines.append(f"| {label} | {phases[field]['median']:.3f} | {unit} |")
        lines += ['', 'Thời gian startup/replay/probe là pha tổng hợp, không phải thời gian replay thuần của engine. '
                  'Không cộng median của các pha để suy ra median tổng thời gian.', '']
    lines += ['## Giới hạn và việc còn thiếu', '',
              '- RPO từng transaction BenchBase chưa đo vì chưa có commit-ACK journal. Giá trị được giữ null; không suy ra bằng 0 từ snapshot hay số hàng.',
              '- Các phép thử ACK trên workload chuyển tiền phụ trợ được giữ riêng, không gộp vào kết quả BenchBase.',
              '- Baseline ban đầu chưa ghi hash runner tại thời điểm chạy; không điền ngược giá trị hiện tại vào bằng chứng cũ.',
              '- WAL đo riêng qua pg_stat_wal nếu có bộ kết quả bên dưới; không dùng số segment archive cộng dồn làm log overhead của một lượt.',
              '- Chưa có dữ liệu MySQL và chưa chốt tương đương workload, tài nguyên, phương pháp backup, warm-up và mốc đo giữa hai hệ quản trị.',
              '- Compose hiện chỉ có PostgreSQL; cấu hình MySQL và tích hợp Compose chung còn là phần phối hợp của nhóm.',
              '- Các thay đổi hiện còn ở working tree; chưa bàn giao bằng commit/PR trong lượt tổng hợp này.', '',
              '## Nguồn BenchBase', '']
    provenance = report.get('build_provenance')
    if provenance:
        lines += [f"Metadata git.properties trong JAR ghi commit `{provenance['embedded_commit']}`. "
                  f"SHA-256 của JAR được kiểm tra {'khớp' if provenance['jar_hash_matches_all_saved_runs'] else 'không khớp toàn bộ'} các bộ baseline/crash/PITR đã lưu. "
                  f"Có {len(provenance['matching_clean_sources'])} checkout sạch có HEAD khớp commit trong JAR. "
                  'Đây là đối chiếu metadata build và hash artifact; không chỉ suy ra commit từ HEAD của source.', '']
    else:
        lines += ['Chưa có bản kiểm tra metadata build.', '']
    lines += ['## Đo WAL riêng', '']
    if not wal_batches:
        lines += ['Chưa có kết quả đo WAL riêng. Không suy ra dung lượng WAL của workload từ các lượt cũ.', '']
    for batch in wal_batches:
        lines += [f"Bộ `{batch['run']}`: {len(batch['measurements'])} lượt, trạng thái {'đạt' if batch['passed'] else 'không đạt'}.", '']
        if batch['passed']:
            lines += ['| Chỉ số | Median | Đơn vị |', '|---|---:|---|']
            for field, unit in [('wal_bytes_generated', 'byte'), ('wal_records_generated', 'record'),
                                ('wal_fpi_generated', 'full-page image'), ('wal_lsn_span_bytes','byte vị trí LSN'),
                                ('wal_bytes_per_measured_request', 'byte/request')]:
                lines.append(f"| {field} | {batch['statistics'][field]['median']:.3f} | {unit} |")
        lines += ['', 'WAL là chênh lệch bộ đếm toàn cluster trong khoảng chạy Java đo, không gồm warm-up riêng, '
                  'có thể gồm hoạt động nền và thời gian khởi động/kết thúc tiến trình. LSN span có thể gồm phần '
                  'đệm do chuyển segment và không được coi là số byte WAL record.', '']
    if (report_dir / 'postgresql-commit-phases-2026-11-28.md').exists():
        lines += ['## Kiểm thử theo pha COMMIT', '',
                  'Xem [báo cáo crash theo thời điểm COMMIT](postgresql-commit-phases-2026-11-28.md). '
                  'Bộ này kiểm chứng giao dịch phụ trợ có ACK; kết quả được giữ riêng với SmallBank.', '']
    lines += [
              '## Bằng chứng và chạy lại', '',
              'Các lệnh và định nghĩa phép đo nằm trong [baseline](../methodology/postgresql-baseline.md), '
              '[crash](../methodology/postgresql-smallbank-crash.md) và [PITR](../methodology/postgresql-smallbank-pitr.md).', '',
              'Chạy lại tổng hợp bằng `python evaluation/metrics/summarize_postgres.py`. '
              'Đầu ra CSV/JSON nằm ở `results/processed/postgres/`.', '',
              '| Kịch bản | Thư mục lượt | Trạng thái |', '|---|---|---|']
    for row in records:
        lines.append(f"| {row['scenario']} | `{row['run']}` | {'Đạt' if row['passed'] else 'Lỗi'} |")
    (report_dir / 'postgresql-results-2026-11-28.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
