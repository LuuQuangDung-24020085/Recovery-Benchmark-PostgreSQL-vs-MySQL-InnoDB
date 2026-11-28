"""Run SmallBank on an existing dataset. Run this script with Python 3 inside Ubuntu/WSL."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / 'benchbase/configs/postgres/smallbank_baseline.xml'


def utc():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def embedded_commit(jar):
    with zipfile.ZipFile(jar) as archive:
        if 'git.properties' in archive.namelist():
            for line in archive.read('git.properties').decode('utf-8').splitlines():
                if line.startswith('git.commit.id.full='):
                    return line.split('=', 1)[1].strip()
    return None


def wal_delta(before, after):
    if before['postmaster_start'] != after['postmaster_start'] or before['stats_reset'] != after['stats_reset']:
        raise RuntimeError('PostgreSQL restarted or WAL statistics reset during measurement')
    def lsn_number(value):
        high, low = value.split('/')
        return (int(high, 16) << 32) + int(low, 16)
    delta = {f'{field}_generated': int(after[field]) - int(before[field])
             for field in ('wal_bytes', 'wal_records', 'wal_fpi')}
    delta['wal_lsn_span_bytes'] = lsn_number(after['insert_lsn']) - lsn_number(before['insert_lsn'])
    if min(delta.values()) < 0:
        raise RuntimeError('WAL counters decreased during measurement')
    delta['interval_seconds'] = (datetime.fromisoformat(after['observed_at']) - datetime.fromisoformat(before['observed_at'])).total_seconds()
    return delta


def command(args, cwd=None, timeout=60, secrets=()):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=timeout)
    if result.returncode:
        detail = (result.stderr or result.stdout or 'No diagnostic output').strip()
        for secret in secrets:
            if secret:
                detail = detail.replace(secret, 'REDACTED')
        raise RuntimeError(f'{args[0]} failed (exit {result.returncode}):\n{detail[-4000:]}')
    return result.stdout + result.stderr


def select_docker():
    """Check engine access, including Windows CLI when WSL integration is absent."""
    candidates = [shutil.which('docker'), shutil.which('docker.exe')]
    windows_cli = Path('/mnt/c/Users/Admin/AppData/Local/Programs/DockerDesktop/resources/bin/docker.exe')
    if windows_cli.is_file():
        candidates.append(str(windows_cli))
    failures = []
    for candidate in dict.fromkeys(c for c in candidates if c):
        try:
            command([candidate, 'info', '--format', '{{.ServerVersion}}'], timeout=20)
            print(f'Docker CLI: {candidate}', flush=True)
            return candidate
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            failures.append(str(error))
    detail = '\n\n'.join(failures) or 'No Docker CLI found in Ubuntu or Windows PATH.'
    raise RuntimeError('Cannot connect to Docker Engine from Ubuntu/WSL.\n' + detail)


def smallbank_balance_columns(sql):
    columns = json.loads(sql("""SELECT COALESCE(json_object_agg(table_name, names), '{}'::json)
FROM (SELECT table_name, json_agg(column_name ORDER BY ordinal_position) AS names
      FROM information_schema.columns WHERE table_schema='public'
      AND table_name IN ('accounts','checking','savings') GROUP BY table_name) c;"""))
    for table, required in [('accounts', {'custid', 'name'}),
                            ('checking', {'custid'}), ('savings', {'custid'})]:
        if not required.issubset(columns.get(table, [])):
            raise RuntimeError(f'SmallBank public.{table} missing required columns; found {columns.get(table, [])}')
    selected = {}
    for table in ('checking', 'savings'):
        matches = [name for name in ('bal', 'balance') if name in columns[table]]
        if len(matches) != 1:
            raise RuntimeError(f'Expected one balance column (bal or balance) in public.{table}; found {columns[table]}')
        selected[table] = matches[0]
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--distribution', type=Path,
                        default=Path('/home/nhan/database-recovery/dist/postgres/benchbase-postgres'))
    parser.add_argument('--source-dir', type=Path, help='Optional BenchBase source checkout; HEAD is recorded, not proof of JAR build provenance')
    parser.add_argument('--container', default='dbms-postgres')
    parser.add_argument('--runs', type=int, default=5)
    parser.add_argument('--warmup-seconds', type=int, default=30)
    parser.add_argument('--check-only', action='store_true', help='Check dependencies, DB and config; do not execute workload')
    parser.add_argument('--measure-wal', action='store_true', help='Measure cluster-wide WAL counters around each measured run; save separately under experiments/wal')
    args = parser.parse_args()
    if args.runs < 1 or args.warmup_seconds < 0:
        parser.error('runs must be positive and warmup-seconds must be nonnegative')
    dist = args.distribution.expanduser().resolve()
    jar = dist / 'benchbase.jar'
    sample = dist / 'config/postgres/sample_smallbank_config.xml'
    if not jar.is_file() or not sample.is_file():
        raise RuntimeError('Distribution must contain benchbase.jar and config/postgres/sample_smallbank_config.xml')
    java = shutil.which('java')
    if not java:
        raise RuntimeError('Java must be available inside Ubuntu/WSL')
    docker = select_docker()
    source = ET.parse(sample).getroot()
    config = ET.parse(TEMPLATE).getroot()
    for key in ('type', 'driver', 'url', 'username', 'password'):
        value = source.findtext(key)
        if value is None or (key != 'password' and not value.strip()):
            raise RuntimeError(f'Distribution sample is missing {key}')
        config.find(key).text = value
    if config.findtext('type') != 'POSTGRES':
        raise RuntimeError('Expected PostgreSQL distribution sample')
    expected_types = [n.text for n in config.findall('transactiontypes/transactiontype/name')]
    actual_types = [n.text for n in source.findall('transactiontypes/transactiontype/name')]
    if actual_types != expected_types:
        raise RuntimeError('Transaction order differs from installed sample; review config before running')
    parsed_url = urlsplit(config.findtext('url').removeprefix('jdbc:'))
    database = parsed_url.path.lstrip('/')
    user = config.findtext('username')
    if not database or parsed_url.username or parsed_url.password:
        raise RuntimeError('Expected JDBC URL without embedded credentials and with database name')
    secret = config.findtext('password') or ''
    def redact(value):
        return value.replace(secret, 'REDACTED') if secret else value

    def sql(query):
        return command([docker, 'exec', args.container, 'psql', '-X', '-qAt',
                        '-v', 'ON_ERROR_STOP=1', '-U', user, '-d', database, '-c', query],
                       timeout=120, secrets=(secret,)).strip()

    balance_columns = smallbank_balance_columns(sql)
    print(f'SmallBank balance columns: {balance_columns}', flush=True)
    integrity_query = f"""BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT json_build_object(
 'accounts',(SELECT count(*) FROM public.accounts),
 'checking',(SELECT count(*) FROM public.checking),
 'savings',(SELECT count(*) FROM public.savings),
 'nulls',(SELECT count(*) FROM public.accounts WHERE custid IS NULL OR name IS NULL)
       +(SELECT count(*) FROM public.checking WHERE custid IS NULL OR "{balance_columns['checking']}" IS NULL)
       +(SELECT count(*) FROM public.savings WHERE custid IS NULL OR "{balance_columns['savings']}" IS NULL),
 'orphans',(SELECT count(*) FROM public.checking c LEFT JOIN public.accounts a USING(custid) WHERE a.custid IS NULL)
          +(SELECT count(*) FROM public.savings s LEFT JOIN public.accounts a USING(custid) WHERE a.custid IS NULL));
COMMIT;"""
    def integrity():
        value = json.loads(sql(integrity_query))
        counts = [value[t] for t in ('accounts', 'checking', 'savings')]
        if min(counts) <= 0 or len(set(counts)) != 1 or value['nulls'] or value['orphans']:
            raise RuntimeError('SmallBank row-count/NULL/orphan checks failed')
        return value

    def wal_snapshot():
        return json.loads(sql("""SELECT json_build_object('observed_at',clock_timestamp(),
 'insert_lsn',pg_current_wal_insert_lsn(),'postmaster_start',pg_postmaster_start_time(),
 'stats_reset',stats_reset,'wal_bytes',wal_bytes::text,'wal_records',wal_records,'wal_fpi',wal_fpi)
 FROM pg_stat_wal;"""))

    if args.measure_wal and sql("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND backend_type='client backend';") != '0':
        raise RuntimeError('Close other database clients before WAL measurement')
    before = integrity()
    image = command([docker, 'inspect', args.container, '--format', '{{.Image}}']).strip()
    resources = command([docker, 'inspect', args.container, '--format',
                         '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}']).strip()
    version = sql('SELECT version();')
    metadata = {'started_at': utc(), 'distribution': str(dist), 'jar_sha256': hashlib.sha256(jar.read_bytes()).hexdigest(),
                'benchbase_commit': embedded_commit(jar), 'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                'java_version': command([java, '-version']).strip(), 'db_version': version,
                'image_id': image, 'nano_cpus_and_memory_bytes': resources,
                'source_head': None, 'source_head_proves_jar_build': False,
                'comparison_status': 'provisional_until_MySQL_config_and_build_provenance_agreed',
                'dataset_policy': 'Existing dataset; no create/load/reset. Runs share evolving balances.',
                'warmup_policy': 'Separate execute before EVERY measured run; warmup output excluded from aggregate',
                'warmup_seconds': args.warmup_seconds, 'runs': args.runs, 'integrity_before': before,
                'smallbank_balance_columns': balance_columns}
    metadata['mode'] = 'wal-measurement' if args.measure_wal else 'baseline'
    if args.measure_wal:
        metadata['wal_scope'] = 'Cluster-wide pg_stat_wal counter differences around measured Java execution, excluding separate warmup; includes maintenance/startup/shutdown interval. LSN span may include segment padding.'
    if args.source_dir:
        metadata['source_head'] = command(['git', '-C', str(args.source_dir.expanduser()), 'rev-parse', 'HEAD']).strip()
    safe_config = copy.deepcopy(config)
    safe_config.find('password').text = 'REDACTED'
    if args.check_only:
        print(json.dumps(metadata, ensure_ascii=False, indent=2))
        print('CHECK PASSED: dependencies, XML and existing SmallBank dataset. No benchmark executed.')
        return
    out = ROOT / 'experiments' / ('wal' if args.measure_wal else 'baseline') / 'postgres' / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    out.mkdir(parents=True, exist_ok=False)
    save(out / 'run.json', metadata)
    print(f'Output: {out}', flush=True)
    rows = []
    try:
        with tempfile.TemporaryDirectory(prefix='smallbank-baseline-') as temporary:
            private_config = Path(temporary) / 'config.xml'
            private_config.touch(mode=0o600)
            for run in range(1, args.runs + 1):
                run_dir = out / f'run-{run:02d}'
                run_dir.mkdir()
                ET.ElementTree(safe_config).write(run_dir / 'config.redacted.xml', encoding='utf-8', xml_declaration=True)
                for phase, seconds in [('warmup', args.warmup_seconds), ('measured', int(config.findtext('works/work/time')))]:
                    if not seconds:
                        continue
                    current = copy.deepcopy(config)
                    current.find('works/work/time').text = str(seconds)
                    ET.ElementTree(current).write(private_config, encoding='utf-8', xml_declaration=True)
                    phase_dir = run_dir / phase
                    phase_dir.mkdir()
                    print(f'Run {run}/{args.runs}: {phase} {seconds}s', flush=True)
                    wal_before = wal_snapshot() if args.measure_wal and phase == 'measured' else None
                    if wal_before is not None:
                        save(run_dir / 'wal-before.json', wal_before)
                    try:
                        result = subprocess.run([java, '-jar', 'benchbase.jar', '-b', 'smallbank', '-c', str(private_config),
                                                 '--execute=true', '-d', str(phase_dir)], cwd=dist,
                                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                                encoding='utf-8', errors='replace', timeout=max(180, seconds * 3))
                        (phase_dir / 'console.log').write_text(redact(result.stdout), encoding='utf-8')
                        if result.returncode:
                            raise RuntimeError(f'Run {run} {phase} failed; inspect console.log')
                        if wal_before is not None:
                            wal_after = wal_snapshot()
                            save(run_dir / 'wal-after.json', wal_after)
                            save(run_dir / 'wal-delta.json', wal_delta(wal_before, wal_after))
                    finally:
                        # BenchBase may export connection settings depending on version.
                        for path in phase_dir.rglob('*'):
                            if path.is_file() and path.suffix in ('.xml', '.json', '.log'):
                                text = path.read_text(encoding='utf-8', errors='replace')
                                path.write_text(redact(text), encoding='utf-8')
                summaries = list((run_dir / 'measured').glob('*.summary.json'))
                if len(summaries) != 1:
                    raise RuntimeError('Expected exactly one measured BenchBase summary')
                summary = json.loads(summaries[0].read_text(encoding='utf-8'))
                if summary.get('DBMS Type') != 'POSTGRES' or summary.get('Measured Requests', 0) <= 0:
                    raise RuntimeError('Measured summary has wrong DBMS or no requests')
                latency = summary['Latency Distribution']
                rows.append({'run': run, 'requests': summary['Measured Requests'],
                             'throughput_rps': summary['Throughput (requests/second)'],
                             'mean_latency_ms': latency['Average Latency (microseconds)'] / 1000,
                             'p95_latency_ms': latency['95th Percentile Latency (microseconds)'] / 1000,
                             'p99_latency_ms': latency['99th Percentile Latency (microseconds)'] / 1000})
                if args.measure_wal:
                    delta = json.loads((run_dir / 'wal-delta.json').read_text(encoding='utf-8'))
                    rows[-1].update(delta)
                    rows[-1]['wal_bytes_per_measured_request'] = delta['wal_bytes_generated'] / summary['Measured Requests']
                after = integrity()
                save(run_dir / 'integrity-after.json', after)
                if after != before:
                    raise RuntimeError('SmallBank row counts changed during baseline')
                save(out / 'measurements.json', rows)
        stats = {}
        fields = ['throughput_rps', 'mean_latency_ms', 'p95_latency_ms', 'p99_latency_ms']
        if args.measure_wal:
            fields += ['wal_bytes_generated', 'wal_records_generated', 'wal_fpi_generated', 'wal_lsn_span_bytes', 'wal_bytes_per_measured_request']
        for field in fields:
            values = [row[field] for row in rows]
            stats[field] = {'median': statistics.median(values), 'min': min(values), 'max': max(values),
                            'sample_stddev': statistics.stdev(values) if len(values) > 1 else None}
        save(out / 'result.json', {'passed': True, 'completed_at': utc(), 'runs': len(rows),
                                  'statistics': stats, 'comparison_status': metadata['comparison_status']})
        print(json.dumps(stats, indent=2))
        print(f"{'WAL MEASUREMENT' if args.measure_wal else 'BASELINE'} PASSED: {out}", flush=True)
    except Exception as exc:
        save(out / 'result.json', {'passed': False, 'completed_at': utc(), 'completed_runs': len(rows), 'error': redact(str(exc))})
        raise


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(f'FAILED: {error}', file=sys.stderr)
        sys.exit(1)
