"""Plan (default), read-only preflight, or explicitly execute aligned PostgreSQL trials.

No MySQL scripts are modified or run. Build-pair checks precede every suite
execution that uses BenchBase. Output and logs live exclusively in ignored paths.
"""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time
import zipfile

from scripts.common import check_benchbase_pair as builds
from scripts.postgres import matched_protocol as protocol
from scripts.postgres import recovery
from scripts.postgres import smallbank_seed

ROOT = recovery.ROOT
SCENARIOS = ('baseline','cr01','cr02','cr03','cr04','pitr01','pitr02')


def plan(scenarios, trials, offsets=None):
    if trials < 1:
        raise ValueError('trials must be positive')
    if len(set(scenarios)) != len(scenarios) or any(s not in SCENARIOS for s in scenarios):
        raise ValueError('Unknown or duplicate scenario')
    if offsets is not None and (len(offsets) != trials or 'cr04' not in scenarios):
        raise ValueError('Provide exactly one CR04 offset per trial, only when CR04 is selected')
    chosen = [protocol.validate_offset(n) for n in offsets] if offsets is not None else [random.SystemRandom().randint(60,240) for _ in range(trials)]
    return [{'scenario': scenario, 'trial': trial + 1,
             'offset': chosen[trial] if scenario == 'cr04' else None,
             'reset_policy': 'fresh isolated seed source' if scenario.startswith('pitr') else 'common seed reset before individual trial'}
            for scenario in scenarios for trial in range(trials)]


def command_for(row, args, output):
    base = [sys.executable, '-B']
    common = ['--distribution', str(args.pg_dist), '--java-bin', args.java_bin, '--output-dir', str(output)]
    if row['scenario'] == 'baseline':
        return base + [str(ROOT / 'scripts/postgres/postgres_baseline.py'), '--runs', '1', '--warmup-seconds', '0'] + common
    if row['scenario'] == 'cr04':
        return base + [str(ROOT / 'scripts/postgres/postgres_smallbank_crash.py'), '--offset', str(row['offset'])] + common
    return base + [str(ROOT / 'scripts/postgres/matched_recovery.py'), '--execute', '--scenario', row['scenario']] + common


def check_builds(args):
    postgres = {'java': builds.java_info(args.java_bin), 'build': builds.jar_info(args.pg_dist, 'postgres')}
    mysql = {'java': builds.java_info(args.mysql_java or args.java_bin), 'build': builds.jar_info(args.mysql_dist, 'mysql')}
    report = builds.compare(postgres, mysql)
    if not report['passed']:
        raise ValueError('Build/runtime pair does not match: ' + ', '.join(report['problems']))
    return report


def preflight(args, rows):
    # This is read-only, including no seed reset. No workload or container creation.
    tables = smallbank_seed.validate_package(smallbank_seed.SEED_PATH, smallbank_seed.CSV_DIR, smallbank_seed.PACKAGE)
    report = {'seed_package_valid': True, 'seed_tables': tables, 'benchmark_executed': False}
    cli = smallbank_seed.docker_command()[0]
    resource_format = '{"nano_cpus":{{.HostConfig.NanoCpus}},"memory_bytes":{{.HostConfig.Memory}}}'
    report['main_resources'] = {}
    for name in ('dbms-postgres','mysql-db'):
        inspected = subprocess.run([cli,'inspect','--format',resource_format,name],
                                   capture_output=True,text=True,timeout=20)
        if inspected.returncode:
            if name == 'dbms-postgres':
                raise ValueError('Cannot inspect main PostgreSQL resource limits')
            report['main_resources'][name] = {'status': 'not_confirmed_on_this_engine'}
        else:
            report['main_resources'][name] = json.loads(inspected.stdout)
    pg_resources = report['main_resources']['dbms-postgres']
    mysql_resources = report['main_resources']['mysql-db']
    if 'nano_cpus' in mysql_resources and pg_resources != mysql_resources:
        raise ValueError('Main PostgreSQL/MySQL CPU/RAM limits differ; no workload started')
    report['main_resource_pair_confirmed'] = 'nano_cpus' in mysql_resources
    if any(row['scenario'] in ('baseline','cr04','pitr02') for row in rows):
        report['build_pair'] = check_builds(args)
    if args.check_only:
        checked = smallbank_seed.execute('verify', smallbank_seed.SEED_PATH, smallbank_seed.CSV_DIR, smallbank_seed.PACKAGE)
        if not checked['passed']:
            raise ValueError('Current PostgreSQL dataset differs from common seed')
        report['database_seed_verified'] = True
    return report


def summarize(batch, rows):
    recovery.save(batch / 'trials.json', rows)
    columns = ['scenario','trial','passed','excluded','rto_ms','pitr_recovery_ms','verification_ms',
               'planned_offset_s','actual_offset_ms','measured_requests','throughput_req_s','goodput_req_s',
               'mean_latency_ms','p95_latency_ms','p99_latency_ms','result_path']
    with (batch / 'summary.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenarios', default=','.join(SCENARIOS))
    parser.add_argument('--trials', type=int, default=protocol.TRIALS)
    parser.add_argument('--cooldown', type=float, default=protocol.COOLDOWN_SECONDS)
    parser.add_argument('--offsets', help='Comma-separated CR04 integer offsets, one per trial')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--execute', action='store_true')
    mode.add_argument('--check-only', action='store_true')
    parser.add_argument('--keep-going', action='store_true')
    parser.add_argument('--pg-dist', type=Path, default=Path('/home/nhan/database-recovery/dist/postgres/benchbase-postgres'))
    parser.add_argument('--mysql-dist', type=Path, default=Path.home() / 'database-recovery/dist/mysql/benchbase-mysql')
    preferred = Path.home() / '.local/jdks/temurin-23/bin/java'
    parser.add_argument('--java-bin', default=os.environ.get('JAVA_BIN', str(preferred) if preferred.is_file() else 'java'))
    parser.add_argument('--mysql-java', help='Actual Java selected for MySQL; defaults to --java-bin')
    args = parser.parse_args(argv)
    try:
        if args.cooldown < 0:
            raise ValueError('cooldown must be nonnegative')
        rows = plan(args.scenarios.split(','), args.trials,
                    [int(n) for n in args.offsets.split(',')] if args.offsets else None)
        policy = {'plan': rows, 'cooldown_seconds': args.cooldown,
                  'baseline_seconds': 60, 'baseline_warmup_seconds': 0, 'benchbase_workload_seconds': 300,
                  'crash_readiness': 'SELECT 1', 'pitr_deleted_rows': 1000,
                  'rpo': 'Not measured globally; target/probe checks only',
                  'limitations': ['CR02 delay/window differs (PG <=100ms; MySQL 1s)',
                                 'PITR physical restore includes target startup; MySQL provisioning starts empty target before restore',
                                 'Actual paired builds/runtime and live fault recovery must still pass'],
                  'execution_requested': args.execute}
        if not args.execute and not args.check_only:
            print(json.dumps(policy, indent=2))
            return 0
        verified = preflight(args, rows)
        if args.check_only:
            print(json.dumps({'passed': True, 'read_only_preflight': verified, **policy}, indent=2))
            return 0
        batch = protocol.output_directory(None, 'suite')
        recovery.save(batch / 'plan.json', policy)
        recovery.save(batch / 'preflight.json', verified)
        # Freeze protocol sources used by this batch; never put generated files in Git.
        sources = [Path(__file__), ROOT / 'scripts/postgres/matched_recovery.py', ROOT / 'scripts/postgres/matched_protocol.py',
            ROOT / 'scripts/postgres/postgres_baseline.py', ROOT / 'scripts/postgres/postgres_smallbank_crash.py',
            ROOT / 'scripts/postgres/recovery.py', ROOT / 'scripts/postgres/smallbank_seed.py',
            ROOT / 'benchbase/configs/postgres/smallbank_baseline.xml', ROOT / 'benchbase/configs/mysql/smallbank_baseline.xml',
            ROOT / 'scripts/mysql/run_recovery_trials.sh', ROOT / 'scripts/mysql/crash/cr04_random_workload.sh',
            ROOT / 'scripts/mysql/pitr/pitr01_accidental_delete.sh', ROOT / 'scripts/mysql/pitr/pitr02_workload_delete.sh']
        recovery.save(batch / 'runner-sha256.json', {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources})
        completed = []
        for index, row in enumerate(rows):
            trial = batch / f"{row['scenario']}-{row['trial']:02d}"
            with (batch / f"{row['scenario']}-{row['trial']:02d}.log").open('wb') as log:
                executed = subprocess.run(command_for(row, args, trial), cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            path = trial / 'result.json'
            result = json.loads(path.read_text()) if path.is_file() else {'passed': False, 'error': 'No result file'}
            record = {**row, **result, 'scenario': row['scenario'], 'result_path': str(path), 'passed': executed.returncode == 0 and bool(result.get('passed'))}
            if row['scenario'] == 'baseline' and record['passed']:
                measurements = json.loads((trial / 'measurements.json').read_text())
                record.update({k:v for k,v in measurements[0].items() if k != 'run'})
            completed.append(record)
            summarize(batch, completed)
            print(f"{row['scenario']} #{row['trial']}: {'PASS' if record['passed'] else 'FAIL'}; {path}", flush=True)
            if not record['passed'] and not args.keep_going:
                break
            if index < len(rows) - 1:
                time.sleep(args.cooldown)
        passed = len(completed) == len(rows) and all(r['passed'] for r in completed)
        recovery.save(batch / 'result.json', {'passed': passed, 'attempted': len(completed), 'planned': len(rows),
            'completed_at': datetime.now(timezone.utc).isoformat(), 'official_comparability': 'CR02/window and physical PITR component limitations remain; live peer validation required'})
        print(f'Suite output: {batch}')
        return 0 if passed else 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
        print(json.dumps({'passed': False, 'error': str(error), 'workload_not_started_by_preflight': True}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
