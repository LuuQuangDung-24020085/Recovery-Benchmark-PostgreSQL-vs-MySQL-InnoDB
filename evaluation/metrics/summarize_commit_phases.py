"""Validate and summarize saved controlled COMMIT-phase runs; no database access."""
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[2]
PHASES = ('before-commit', 'during-commit', 'after-commit', 'random')


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def validate_case(directory, result):
    client = read(directory / 'client-state-final.json')
    events = [json.loads(line) for line in (directory / 'client-events.jsonl').read_text(encoding='utf-8').splitlines()]
    logged_acks = {e['seq'] for e in events if e['kind'] == 'ack'}
    if logged_acks != set(client['ack']):
        raise RuntimeError(f'ACK journal differs from final client snapshot: {directory}')
    state = read(directory / 'recovered-state.json')
    present = set(state['seqs'])
    count = len(present)
    balances = {int(k): int(v) for k, v in state['balances'].items()}
    if balances != {1: 1_000_000_000-count, 2: count}:
        raise RuntimeError(f'Atomic transfer invariant fails: {directory}')
    missing = logged_acks - present
    if len(missing) != result['rpo_confirmed_lost_transactions'] or missing:
        raise RuntimeError(f'Missing acknowledged transactions: {directory}')
    if present - set(client['attempt']):
        raise RuntimeError(f'Untracked recovered transactions: {directory}')
    if read(directory / 'smallbank-before.json') != read(directory / 'smallbank-after.json'):
        raise RuntimeError(f'Unexpected SmallBank modification: {directory}')
    evidence = read(directory / 'phase-evidence.json')
    target = result['target_seq']
    phase = result['phase']
    observation = evidence['observation']
    if not evidence['confirmed']:
        raise RuntimeError(f'Unconfirmed phase: {directory}')
    if phase in ('before-commit', 'during-commit') and target in present:
        raise RuntimeError(f'Uncommitted target survived: {directory}')
    if phase == 'before-commit':
        if target in evidence['client_state']['commit-submit'] or observation['state'] != 'idle in transaction':
            raise RuntimeError(f'Wrong pre-COMMIT condition: {directory}')
    elif phase == 'during-commit':
        if not (observation['query'].lstrip().upper().startswith('COMMIT')
                and observation['wait_event_type'] == 'Lock' and observation['wait_event'] == 'advisory'
                and observation['blocking_pids'] and target not in evidence['client_state']['ack']):
            raise RuntimeError(f'Missing deferred-trigger COMMIT gate: {directory}')
    elif phase == 'after-commit':
        if target not in present or target not in read(directory / 'client-state-at-fault.json')['ack']:
            raise RuntimeError(f'Target was not acknowledged before fault or did not survive: {directory}')
    else:
        if result['seed'] != evidence['seed'] or result['random_delay_seconds'] != evidence['random_delay_seconds']:
            raise RuntimeError(f'Random timer evidence differs: {directory}')
    unknown = set(client['commit-submit']) - logged_acks
    outcomes = {o['seq']: o['present_after_recovery'] for o in result['unknown_commit_outcomes']}
    if outcomes != {seq: seq in present for seq in unknown}:
        raise RuntimeError(f'UNKNOWN outcomes differ from recovered journal: {directory}')


def summarize():
    rows, fingerprints, suites = [], set(), []
    for suite in sorted((ROOT / 'experiments/commit-phases/postgres').glob('*')):
        if not suite.is_dir():
            continue
        path = suite / 'suite-result.json'
        if path.exists():
            summary = read(path)
            suites.append({'suite': suite.name, 'complete': summary.get('complete', False),
                           'passed': summary['passed'], 'completed_runs': summary['completed_runs'],
                           'planned_runs': summary['planned_runs']})
        for path in sorted(suite.glob('*/result.json')):
            result = read(path)
            if result.get('scenario') != 'commit-phase-crash':
                continue
            row = {'suite': suite.name, 'run': path.parent.name, 'phase': result['phase'],
                   'passed': result['passed'], 'rto_seconds': result.get('rto_seconds'),
                   'acknowledged_count': result.get('acknowledged_count'),
                   'recovered_count': result.get('recovered_count'),
                   'lost_acknowledged_transactions': result.get('rpo_confirmed_lost_transactions'),
                   'unknown_without_ack_count': len(result.get('unknown_commit_outcomes', [])),
                   'unknown_resolved_present': sum(o['present_after_recovery'] for o in result.get('unknown_commit_outcomes', [])),
                   'unknown_resolved_absent': sum(not o['present_after_recovery'] for o in result.get('unknown_commit_outcomes', [])),
                   'unknown_at_fault_request_count': len(result.get('unknown_at_fault_resolved', [])),
                   'seed': result.get('seed'), 'random_delay_seconds': result.get('random_delay_seconds')}
            if result['passed']:
                validate_case(path.parent, result)
                metadata = read(path.parent / 'run.json')
                fingerprints.add(json.dumps({k: metadata.get(k) for k in (
                    'runner_sha256','recovery_runner_sha256','image_id','resources','transactions_before_target')}, sort_keys=True))
            else:
                row['error'] = result.get('error')
            rows.append(row)
    if len(fingerprints) > 1:
        raise RuntimeError('Multiple runner/image/resource configurations; split the groups before pooling')
    groups = {}
    for phase in PHASES:
        cases = [r for r in rows if r['phase'] == phase]
        passed = [r for r in cases if r['passed']]
        times = [r['rto_seconds'] for r in passed]
        groups[phase] = {'runs': len(cases), 'passed_runs': len(passed), 'failed_runs': len(cases)-len(passed),
            'rto_seconds': {'median': statistics.median(times), 'min': min(times), 'max': max(times),
                            'sample_stddev': statistics.stdev(times) if len(times)>1 else None} if times else None,
            'total_recorded_acks': sum(r['acknowledged_count'] for r in passed),
            'lost_acknowledged_transactions': sum(r['lost_acknowledged_transactions'] for r in passed),
            'unknown_without_ack_count': sum(r['unknown_without_ack_count'] for r in passed),
            'unknown_resolved_present': sum(r['unknown_resolved_present'] for r in passed),
            'unknown_resolved_absent': sum(r['unknown_resolved_absent'] for r in passed)}
    return {'generated_at':datetime.now(timezone.utc).isoformat(), 'suites':suites, 'groups':groups,
            'same_configuration':len(fingerprints)==1, 'configurations':[json.loads(s) for s in sorted(fingerprints)],
            'total_runs':len(rows), 'runs':rows,
            'scope':'Instrumented isolated-schema transfers, not BenchBase SmallBank; RPO in lost acknowledged transactions, not seconds.'}


def main():
    report = summarize()
    output = ROOT / 'results/processed/postgres'
    output.mkdir(parents=True, exist_ok=True)
    (output / 'commit_phase_summary.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    with (output / 'commit_phase_runs.csv').open('w', newline='', encoding='utf-8') as file:
        fields = list(dict.fromkeys(k for row in report['runs'] for k in row)) or ['suite','run','phase','passed']
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(report['runs'])
    lines = ['# Kết quả crash theo thời điểm COMMIT ngày 28 tháng 11 năm 2026', '',
             f"Đã đọc {report['total_runs']} lượt kiểm thử từ các suite được liệt kê ở cuối báo cáo. "
             'Kết quả từng lượt đã được đối chiếu lại với ACK journal, số dư, journal database, '
             'snapshot SmallBank và bằng chứng pha gây crash.', '',
             '## Kết quả', '',
             '| Kịch bản | Đạt / số lượt | RTO median (s) | Min (s) | Max (s) | Độ lệch chuẩn mẫu (s) | ACK bị mất |',
             '|---|---:|---:|---:|---:|---:|---:|']
    fmt = lambda value: f'{value:.3f}' if value is not None else '—'
    for name, group in report['groups'].items():
        s = group['rto_seconds']
        if s:
            lines.append(f"| {name} | {group['passed_runs']}/{group['runs']} | {fmt(s['median'])} | {fmt(s['min'])} | {fmt(s['max'])} | {fmt(s['sample_stddev'])} | {group['lost_acknowledged_transactions']} |")
    lines += ['', 'RTO từ trước lời gọi Docker kill tới truy vấn bảng thành công, gồm dừng client và khởi động '
              'lại có chủ động. Các số đo giữ nguyên toàn bộ lượt, kể cả lượt có RTO cao hơn. '
              'Không diễn giải RTO này là thời gian replay WAL thuần hoặc suy ra một pha COMMIT phục hồi nhanh hơn chỉ từ bảng này.', '',
              '## Kết quả giao dịch', '',
              '| Kịch bản | Tổng ACK ghi nhận | Không có ACK: có sau recovery | Không có ACK: không có sau recovery |',
              '|---|---:|---:|---:|']
    for name, g in report['groups'].items():
        lines.append(f"| {name} | {g['total_recorded_acks']} | {g['unknown_resolved_present']} | {g['unknown_resolved_absent']} |")
    lines += ['', 'Trước COMMIT: giao dịch mục tiêu chưa được gửi COMMIT và không có hiệu lực sau recovery. '
              'Đang COMMIT: server đã nhận COMMIT nhưng đang chờ deferred constraint trigger/advisory lock; '
              'gate nằm trước durable commit nên giao dịch mục tiêu không tồn tại sau recovery. '
              'Sau ACK: tất cả giao dịch mục tiêu đã ACK đều còn đầy đủ.', '',
              'Ngẫu nhiên: các giao dịch chưa có ACK có thể tồn tại hoặc không tồn tại sau recovery. '
              'Trường hợp tồn tại là commit đã có hiệu lực nhưng client chưa ghi được ACK; không tính là mất '
              'giao dịch đã xác nhận. Chỉ số UNKNOWN tại fault-request có thể khác số chưa có ACK cuối lượt '
              'vì transaction vẫn có thể chạy trong độ trễ từ lúc yêu cầu kill tới lúc tín hiệu được xử lý.', '',
              '## Phạm vi kết luận', '',
              '- RPO ở đây là số giao dịch đã ACK bị mất trong workload chuyển tiền được theo dõi, không phải RPO theo giây hoặc RPO của BenchBase.',
              '- Pha during-commit chỉ kiểm thử tại deferred trigger trước durable commit; không khẳng định đã gây lỗi đúng trong WAL flush/fsync.',
              '- Snapshot SmallBank giữ nguyên; workload nằm trong schema phụ trợ. Giữ kết quả crash SmallBank cũ vì chúng đo workload khác.',
              f"- Đối chiếu hash runner, image, CPU/RAM và số giao dịch chuẩn bị: {'cùng cấu hình' if report['same_configuration'] else 'chưa có đủ bằng chứng cấu hình' }.", '',
              '## Chạy lại và bằng chứng', '',
              'Hướng dẫn: [crash theo pha COMMIT](../methodology/postgresql-commit-phases.md). '
              'Chạy tổng hợp: `python evaluation/metrics/summarize_commit_phases.py`.', '',
              '| Suite | Hoàn thành | Số lượt | Đạt |', '|---|---|---:|---|']
    for s in report['suites']:
        lines.append(f"| `{s['suite']}` | {s['complete']} | {s['completed_runs']}/{s['planned_runs']} | {s['passed']} |")
    dest = ROOT / 'docs/reports/postgresql-commit-phases-2026-11-28.md'
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text('\n'.join(lines)+'\n', encoding='utf-8')
    print(json.dumps({k:report[k] for k in ('total_runs','same_configuration','groups')}, indent=2))


if __name__=='__main__':
    main()
