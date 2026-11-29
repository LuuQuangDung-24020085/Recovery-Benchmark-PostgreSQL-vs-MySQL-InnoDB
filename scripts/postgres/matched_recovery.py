"""PostgreSQL recovery cases aligned to MySQL's observable protocol.

Execution is explicit. CR02 remains an approximate observed window, never an
identical internal commit point. No results, volumes or lab containers are deleted.
"""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import copy
import hashlib
import json
import os
import queue
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit
import uuid
import xml.etree.ElementTree as ET

from scripts.postgres import recovery
from scripts.postgres import matched_protocol as protocol
from scripts.postgres import smallbank_seed
from scripts.postgres.commit_phase_crash import Psql

ROOT = recovery.ROOT
from scripts.postgres import postgres_baseline as baseline


def balance_columns(lab):
    return baseline.smallbank_balance_columns(lab.sql)


def controlled_outcome(rows):
    if rows == [[1, 1000], [2, 1000]]:
        return 'ROLLED_BACK'
    if rows == [[1, 900], [2, 1100]]:
        return 'COMMITTED'
    return 'INCONSISTENT'


def observed_commit(observation):
    return bool(observation and observation.get('state') == 'active'
                and observation.get('query', '').strip().rstrip(';').upper() == 'COMMIT')


def observe_preconnected(observer,application,timeout):
    """Use an already-running psql backend; no docker/psql startup in the COMMIT window."""
    recovery.identifier(application)
    observer.send("SELECT 'COMMIT_OBSERVE|' || COALESCE((SELECT row_to_json(a)::text FROM "
        "(SELECT state,query,wait_event_type,wait_event FROM pg_stat_activity "
        f"WHERE datname=current_database() AND application_name='{application}') a),'null');\n")
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        try:
            line=observer.lines.get(timeout=max(0.001,deadline-time.monotonic()))
        except queue.Empty:
            break
        if line is None:
            raise RuntimeError('MISSED_WINDOW: observer disconnected; no crash injected')
        if line.startswith('COMMIT_OBSERVE|'):
            return json.loads(line.split('|',1)[1])
    raise RuntimeError('MISSED_WINDOW: observer timed out; no crash injected')


def run_controlled(args, out, lab):
    protocol.reset_trial(lab.container, 'benchbase', out / 'seed-reset.json')
    lab.preflight()
    before = lab.smallbank()
    schema = 'matched_' + uuid.uuid4().hex[:16]
    application = 'matched_writer_' + uuid.uuid4().hex[:12]
    lab.sql(f'CREATE SCHEMA {schema}; CREATE TABLE {schema}.probe(id integer PRIMARY KEY, bal bigint NOT NULL); INSERT INTO {schema}.probe VALUES(1,1000),(2,1000);')
    writer = observer = None
    injected = False
    metrics = None
    try:
        writer = Psql(lab, application)
        if args.scenario == 'cr02':
            # Actual PostgreSQL range is recorded, rather than pretending MySQL's 1s is supported.
            delay = int(lab.sql("SELECT max_val FROM pg_settings WHERE name='commit_delay';"))
            delay = min(delay, 100000)
            writer.send(f'SET commit_delay={delay}; SET commit_siblings=0;\n')
        writer.send(f'BEGIN;\nUPDATE {schema}.probe SET bal=bal-100 WHERE id=1;\nUPDATE {schema}.probe SET bal=bal+100 WHERE id=2;\n\\echo UPDATED\n')
        writer.wait('UPDATED', args.timeout)
        if args.scenario == 'cr02':
            # Complete observer process/connection startup BEFORE submitting COMMIT.
            observer = Psql(lab,'matched_observer_'+uuid.uuid4().hex[:12])
        if args.scenario != 'cr01':
            writer.send('COMMIT;\n\\echo COMMIT_ACK\n')
        if args.scenario == 'cr03':
            writer.wait('COMMIT_ACK', args.timeout)
        elif args.scenario == 'cr02':
            deadline = time.monotonic() + 2
            observation = None
            while time.monotonic() < deadline and 'COMMIT_ACK' not in writer.tail:
                observation = observe_preconnected(observer,application,max(0.001,deadline-time.monotonic()))
                if observed_commit(observation):
                    break
            if not observed_commit(observation) or 'COMMIT_ACK' in writer.tail:
                raise RuntimeError('MISSED_WINDOW: COMMIT not observed before ACK; no crash injected')
            recovery.save(out / 'commit-observed.json', {'observation': observation,
                'postgres_commit_delay_us': delay, 'mysql_group_commit_delay_us': 1000000,
                'observer_protocol': 'Persistent psql connection opened before COMMIT; autocommit snapshots per poll',
                'identical_internal_window': False})
        else:
            recovery.save(out / 'phase-evidence.json', {'phase': args.scenario,
                'client_marker': 'COMMIT_ACK' if args.scenario == 'cr03' else 'UPDATED'})
        if args.scenario in ('cr01','cr03'):
            visible = json.loads(lab.sql(f"SELECT json_agg(p ORDER BY id) FROM (SELECT id,bal FROM {schema}.probe) p;"))
            visible_outcome = controlled_outcome([[r['id'],r['bal']] for r in visible])
            required = 'ROLLED_BACK' if args.scenario == 'cr01' else 'COMMITTED'
            if visible_outcome != required:
                raise RuntimeError('Independent session did not confirm expected visibility before crash')
        injected = True
        metrics = protocol.recover_crash(lab)
        # Preserve the same RTO endpoint and cleanup order as MySQL.
        writer.close()
        if args.scenario == 'cr02' and 'COMMIT_ACK' in writer.tail:
            raise RuntimeError('MISSED_WINDOW: ACK received before disconnect; exclude CR02 trial')
        rows = json.loads(lab.sql(f"SELECT json_agg(p ORDER BY id) FROM (SELECT id,bal FROM {schema}.probe) p;"))
        actual = controlled_outcome([[r['id'], r['bal']] for r in rows])
        expected = {'cr01': 'ROLLED_BACK', 'cr02': 'EITHER', 'cr03': 'COMMITTED'}[args.scenario]
        after = lab.smallbank()
        passed = actual != 'INCONSISTENT' and (expected == 'EITHER' or actual == expected) and before == after
        return {'scenario': args.scenario, 'passed': passed, **metrics, 'expected_outcome': expected,
            'actual_outcome': actual, 'probe_rows': rows, 'smallbank_unchanged': before == after,
            'transactions_before_target': 0, 'initial_balances': [1000,1000], 'transfer_amount': 100,
            'rpo_confirmed_lost_transactions': None,
            'comparison_limitations': ['CR02 observes COMMIT; PostgreSQL delay <=100ms versus MySQL 1s, so internal windows are not equivalent'] if args.scenario == 'cr02' else [],
            'dataset_provenance': protocol.provenance()}
    finally:
        if observer:
            observer.close()
        if writer:
            writer.close()
        if injected:
            lab.docker('start', lab.container)
        lab.logs()


def pitr01_transactions(lab, columns):
    c, s = columns['checking'], columns['savings']
    # Same two lowest custids and three post-backup business transactions as MySQL.
    lab.sql(f'''BEGIN; UPDATE public.checking SET {c}={c}-100 WHERE custid=0;
UPDATE public.checking SET {c}={c}+100 WHERE custid=1; COMMIT;
BEGIN; UPDATE public.savings SET {s}={s}+250 WHERE custid=0; COMMIT;
BEGIN; UPDATE public.checking SET {c}={c}+75 WHERE custid=1; COMMIT;''')


def run_workload(lab, args, config, distribution, out):
    java = shutil.which(str(Path(args.java_bin).expanduser()))
    if not java:
        raise RuntimeError('Java not found')
    safe = copy.deepcopy(config)
    secret = config.findtext('password') or ''
    safe.find('password').text = 'REDACTED'
    ET.ElementTree(safe).write(out / 'config.redacted.xml', encoding='utf-8')
    def redact(value):
        return value.replace(secret, 'REDACTED') if secret else value
    with tempfile.TemporaryDirectory(prefix='matched-pitr-') as temporary:
        private = Path(temporary) / 'config.xml'
        private.touch(mode=0o600)
        ET.ElementTree(config).write(private, encoding='utf-8')
        output = Path(temporary) / 'output'
        output.mkdir()
        try:
            result = subprocess.run([java, '-jar', 'benchbase.jar', '-b', 'smallbank', '-c', str(private),
                                     '--execute=true', '-d', str(output)], cwd=distribution,
                                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=1200)
            (out / 'benchbase-console.log').write_text(redact(result.stdout + result.stderr), encoding='utf-8')
            if result.returncode:
                raise RuntimeError('PITR02 BenchBase failed; inspect redacted log')
            summaries = list(output.glob('*.summary.json'))
            if len(summaries) != 1:
                raise RuntimeError('Missing PITR02 summary')
            summary = json.loads(summaries[0].read_text())
            if summary.get('Measured Requests', 0) <= 0 or summary.get('DBMS Type') != 'POSTGRES':
                raise RuntimeError('PITR02 has no PostgreSQL workload requests')
            return {'measured_requests': summary['Measured Requests'],
                    'throughput_req_s': summary.get('Throughput (requests/second)'),
                    'goodput_req_s': summary.get('Goodput (requests/second)')}
        finally:
            for path in output.rglob('*'):
                if path.is_file():
                    dest = out / 'benchbase-output' / path.relative_to(output)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(redact(path.read_text(encoding='utf-8', errors='replace')), encoding='utf-8')


def copy_base(lab, backup, volume):
    lab.docker('run', '--rm', '--network', 'none', '--user', '0:0',
        '--mount', f"type=bind,source={backup['path']},target=/base,readonly",
        '--mount', f'type=volume,source={volume},target=/target', lab.image,
        'sh', '-c', 'test -z "$(ls -A /target)" && cp -a /base/. /target/ && pg_verifybackup /target && touch /target/recovery.signal && chown -R "$1:$2" /target && chmod 700 /target',
        'copy-base', lab.uid, lab.gid, timeout=lab.args.backup_timeout)


def create_source(main_lab, args, out, token):
    # Fresh source per PITR trial, like MySQL; no limits on either PITR container,
    # matching the current MySQL scripts. Main Compose DB keeps its limits.
    name, data, wal = 'pg-common-source-' + token, 'pg-common-data-' + token, 'pg-common-wal-' + token
    resources = {'source_container': name, 'source_data_volume': data, 'archive_volume': wal,
                 'source_created': False,
                 'resource_policy': 'No --cpus/--memory for isolated PITR source/target, matching MySQL'}
    recovery.save(out / 'pitr-resources.json', resources)
    main_lab.docker('volume', 'create', data)
    main_lab.docker('volume', 'create', wal)
    # A disposable source uses trust authentication and exposes only a loopback port
    # for PITR02. No production password is placed in command lines or Docker Env.
    network = ['--publish', '127.0.0.1::5432'] if args.scenario == 'pitr02' else ['--network', 'none']
    main_lab.docker('run', '-d', '--name', name, '--restart', 'no', *network,
        '-e', 'POSTGRES_USER=' + main_lab.user, '-e', 'POSTGRES_DB=benchbase', '-e', 'POSTGRES_HOST_AUTH_METHOD=trust',
        '--mount', f'type=volume,source={data},target=/var/lib/postgresql/data',
        '--mount', f'type=volume,source={wal},target=/wal-archive', main_lab.image,
        'postgres', '-c', 'wal_level=replica', '-c', 'archive_mode=on', '-c', 'archive_timeout=60s',
        '-c', 'archive_command=cp %p /wal-archive/%f', '-c', 'fsync=on', '-c', 'synchronous_commit=on', '-c', 'full_page_writes=on')
    resources['source_created'] = True
    recovery.save(out / 'pitr-resources.json', resources)
    lab = recovery.Lab(SimpleNamespace(container=name, timeout=args.timeout, backup_timeout=args.backup_timeout,
                                      docker_cli=main_lab.docker_cli), out)
    lab.user, lab.database = main_lab.user, 'benchbase'
    protocol.wait_select_one(lab)
    schema = main_lab.docker('exec', main_lab.container, 'pg_dump', '-U', main_lab.user, '-d', 'benchbase',
        '--schema-only', '--no-owner', '--no-privileges', '-t', 'public.accounts', '-t', 'public.checking', '-t', 'public.savings')
    lab.sql(schema, timeout=300)
    with (smallbank_seed.PACKAGE / 'postgres_seed.sql').open('rb') as stream:
        command = [lab.docker_cli, 'exec', '-i', name, 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', '-U', lab.user, '-d', 'benchbase']
        with (out / 'source-seed.log').open('wb') as log:
            loaded = subprocess.run(command, stdin=stream, stdout=log, stderr=subprocess.STDOUT, timeout=3600)
    if loaded.returncode:
        raise RuntimeError('Isolated source seed failed; see source-seed.log')
    lab.preflight()
    return lab


def pitr_target_verified(lab, container, expected):
    actual = lab.smallbank(container)
    return actual, actual == expected and recovery.smallbank_valid(actual)


def run_pitr(args, out, main_lab):
    smallbank_seed.validate_package(smallbank_seed.SEED_PATH, smallbank_seed.CSV_DIR, smallbank_seed.PACKAGE)
    main_lab.preflight()
    if main_lab.container != 'dbms-postgres' or main_lab.database != 'benchbase':
        raise RuntimeError('Main PITR template must be dbms-postgres/benchbase')
    token = uuid.uuid4().hex[:20]
    lab = None
    restore = 'pg-common-target-' + token
    restore_created = False
    workload_metrics = {}
    try:
        lab = create_source(main_lab, args, out, token)
        columns = balance_columns(lab)
        backup = lab.backup(ROOT / 'backups/postgres' / ('matched-' + token) / 'base')
        initial = lab.smallbank()
        if args.scenario == 'pitr01':
            pitr01_transactions(lab, columns)
        else:
            distribution = args.distribution.expanduser().resolve()
            config = ET.parse(baseline.TEMPLATE).getroot()
            sample = ET.parse(distribution / 'config/postgres/sample_smallbank_config.xml').getroot()
            if [n.text for n in sample.findall('transactiontypes/transactiontype/name')] != [n.text for n in config.findall('transactiontypes/transactiontype/name')]:
                raise RuntimeError('PITR02 installed transaction order differs')
            for key in ('type','driver','username','password'):
                config.find(key).text = sample.findtext(key)
            if config.findtext('type') != 'POSTGRES' or config.findtext('username') != lab.user:
                raise RuntimeError('PITR02 distribution DBMS/user mismatch')
            port = lab.docker('port', lab.container, '5432/tcp').strip().split(':')[-1]
            url = urlsplit(sample.findtext('url').removeprefix('jdbc:'))
            if url.username or url.password:
                raise RuntimeError('JDBC URL must not contain credentials')
            config.find('url').text = 'jdbc:' + urlunsplit(url._replace(netloc='127.0.0.1:' + port, path='/benchbase'))
            config.find('works/work/time').text = '300'
            java = shutil.which(str(Path(args.java_bin).expanduser()))
            if not java:
                raise RuntimeError('PITR02 Java executable missing')
            recovery.save(out / 'benchbase-build.json', {'java_executable': java,
                'java_version': baseline.command([java, '-version']).strip(),
                'embedded_commit': baseline.embedded_commit(distribution / 'benchbase.jar'),
                'jar_sha256': hashlib.sha256((distribution / 'benchbase.jar').read_bytes()).hexdigest()})
            workload_metrics = run_workload(lab, args, config, distribution, out)
        if lab.sql("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND backend_type='client backend';") != '0':
            raise RuntimeError('PITR writer still connected')
        expected = lab.smallbank()
        if expected['accounts'] != initial['accounts'] or expected == initial or not recovery.smallbank_valid(expected):
            raise RuntimeError('PITR valid changes absent or accounts/integrity changed')
        recovery.save(out / 'smallbank-target.json', expected)
        target_name = 'common_target_' + token
        target = lab.archive_marker(target_name)
        # Exactly first 1000 checking IDs (0..999); no auxiliary journal transactions.
        deleted = int(lab.sql('WITH d AS (DELETE FROM public.checking WHERE custid IN (SELECT custid FROM public.checking ORDER BY custid LIMIT 1000) RETURNING custid) SELECT count(*) FROM d;'))
        if deleted != protocol.DELETE_ROWS:
            raise RuntimeError('PITR did not delete exactly 1000 checking rows')
        damaged = lab.smallbank()
        if damaged['checking']['rows'] != expected['checking']['rows'] - deleted:
            raise RuntimeError('PITR damage count mismatch')
        recovery.save(out / 'fault.json', {'deleted_rows': deleted, 'table': 'public.checking', 'source': lab.container, 'committed_at': recovery.utc()})
        lab.archive_marker('common_after_' + token)
        volume = 'pg-common-restore-' + token
        recovery.save(out / 'restore-resources.json', {'container': restore, 'volume': volume, 'archive_volume': lab.archive_volume})
        # Like MySQL target_provision_ms, resource allocation is before recovery0.
        provision0 = time.monotonic()
        lab.docker('volume', 'create', volume)
        provision_ms = (time.monotonic() - provision0) * 1000
        recovery0 = time.monotonic()
        copy0 = time.monotonic()
        copy_base(lab, backup, volume)
        copy_ms = (time.monotonic() - copy0) * 1000
        replay0 = time.monotonic()
        lab.docker('run', '-d', '--name', restore, '--network', 'none', '--restart', 'no',
            '--mount', f'type=volume,source={volume},target=/var/lib/postgresql/data',
            '--mount', f'type=volume,source={lab.archive_volume},target=/wal-archive,readonly',
            lab.image, 'postgres', '-c', 'archive_mode=off', '-c', 'hot_standby=off',
            '-c', 'restore_command=cp /wal-archive/%f %p', '-c', 'recovery_target_name=' + target_name,
            '-c', 'recovery_target_timeline=current', '-c', 'recovery_target_action=promote')
        restore_created = True
        protocol.wait_select_one(lab, restore)
        if lab.sql('SELECT pg_is_in_recovery();', restore) != 'f':
            raise RuntimeError('PITR target has not promoted')
        replay_ms = (time.monotonic() - replay0) * 1000
        verify0 = time.monotonic()
        actual, passed = pitr_target_verified(lab, restore, expected)
        recovery.save(out / 'smallbank-restored.json', actual)
        verification_ms = (time.monotonic() - verify0) * 1000
        elapsed = (time.monotonic() - recovery0) * 1000
        return {'scenario': args.scenario, 'passed': passed, 'deleted_rows': deleted,
            'workload_seconds': 300 if args.scenario == 'pitr02' else None,
            'controlled_business_transactions': 3 if args.scenario == 'pitr01' else None,
            **workload_metrics,
            'target_provision_ms': provision_ms, 'restore_ms': copy_ms, 'replay_ms': replay_ms,
            'verification_ms': verification_ms, 'pitr_recovery_ms': elapsed, 'rto_seconds': elapsed / 1000,
            'rto_definition': 'Start full physical restore through replay, promotion and complete target data verification; source setup, backup, WAL collection and volume allocation excluded; target PostgreSQL startup is necessarily included',
            'rto_component_difference': 'MySQL starts an empty target before restore; PostgreSQL cannot start its physical target before copying PGDATA. Startup is reported within replay_ms; do not silently treat provisioning costs as identical.',
            'target': target, 'dataset_provenance': protocol.provenance(),
            'resource_policy': 'Isolated PITR source and target have no CPU/RAM limits, matching current MySQL docker run scripts',
            'rpo_confirmed_lost_transactions': None,
            'rpo_note': 'Target-state equality only; no global BenchBase ACK journal or wall-clock RPO claim'}
    finally:
        # Preserve every created container/volume/backup. Stop only this trial's resources.
        resources = out / 'pitr-resources.json'
        names = [restore] if restore_created else []
        if resources.is_file():
            resource_info = json.loads(resources.read_text())
            if resource_info.get('source_created'):
                names.append(resource_info['source_container'])
        cleanup_errors = []
        for name in names:
            try:
                main_lab.docker('stop', name)
            except RuntimeError as error:
                cleanup_errors.append(str(error))
        if cleanup_errors:
            recovery.save(out / 'cleanup-errors.json', cleanup_errors)
            raise RuntimeError('PITR trial containers could not be stopped; stop suite and inspect cleanup-errors.json')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario', choices=['cr01','cr02','cr03','pitr01','pitr02'], default='pitr02')
    parser.add_argument('--execute', action='store_true', help='Explicitly run one fault-injection case; omission prints policy only')
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--distribution', type=Path, default=Path('/home/nhan/database-recovery/dist/postgres/benchbase-postgres'))
    parser.add_argument('--java-bin', default=os.environ.get('JAVA_BIN','java'))
    parser.add_argument('--timeout', type=int, default=180)
    parser.add_argument('--backup-timeout', type=int, default=1800)
    args = parser.parse_args(argv)
    if args.timeout < 30 or args.backup_timeout < 30:
        parser.error('timeouts must be >=30')
    if not args.execute:
        print(json.dumps({'execute': False, 'scenario': args.scenario, 'policy': protocol.provenance()}))
        return 0
    out = protocol.output_directory(args.output_dir, args.scenario)
    result = {'scenario': args.scenario, 'passed': False}
    try:
        recovery.save(out / 'run.json', {'scenario': args.scenario, 'started_at': recovery.utc(),
            'dataset_provenance': protocol.provenance(), 'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})
        lab = recovery.Lab(SimpleNamespace(container='dbms-postgres', timeout=args.timeout,
            backup_timeout=args.backup_timeout, docker_cli=baseline.select_docker()), out)
        result = run_pitr(args, out, lab) if args.scenario.startswith('pitr') else run_controlled(args, out, lab)
    except Exception as error:
        result['error'] = str(error)
        result['excluded'] = 'MISSED_WINDOW' in str(error)
    result['completed_at'] = recovery.utc()
    recovery.save(out / 'result.json', result)
    print(json.dumps(result, indent=2))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
