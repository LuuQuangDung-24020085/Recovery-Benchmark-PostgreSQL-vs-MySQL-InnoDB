"""Crash PostgreSQL while real BenchBase SmallBank runs. Execute inside Ubuntu/WSL."""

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
import random
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import uuid
import xml.etree.ElementTree as ET

from scripts.postgres import postgres_baseline as baseline

ROOT = Path(__file__).resolve().parents[2]
from scripts.postgres import recovery
from scripts.postgres import matched_protocol


def structural_integrity(before, after):
    return (recovery.smallbank_valid(before) and recovery.smallbank_valid(after)
            and all(before[t]['rows'] == after[t]['rows'] for t in ('accounts', 'checking', 'savings')))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--distribution', type=Path,
                        default=Path('/home/nhan/database-recovery/dist/postgres/benchbase-postgres'))
    parser.add_argument('--container', default='dbms-postgres')
    parser.add_argument('--java-bin', default=os.environ.get('JAVA_BIN', 'java'), help='Exact Java executable; defaults to JAVA_BIN or PATH java')
    parser.add_argument('--offset', type=int, help='Crash seconds after first observed UPDATE; default uniform integer 60..240')
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--timeout', type=int, default=180)
    args = parser.parse_args()
    if args.timeout < 30:
        parser.error('timeout must be >=30')
    offset = matched_protocol.validate_offset(args.offset if args.offset is not None else random.SystemRandom().randint(60, 240))
    dist = args.distribution.expanduser().resolve()
    jar = dist / 'benchbase.jar'
    source = ET.parse(dist / 'config/postgres/sample_smallbank_config.xml').getroot()
    config = ET.parse(baseline.TEMPLATE).getroot()
    java = shutil.which(str(Path(args.java_bin).expanduser()))
    if not java or not jar.is_file():
        raise RuntimeError('Java and installed BenchBase distribution are required')
    for key in ('type', 'driver', 'url', 'username', 'password'):
        value = source.findtext(key)
        if value is None:
            raise RuntimeError(f'Installed sample missing {key}')
        config.find(key).text = value
    types = lambda root: [n.text for n in root.findall('transactiontypes/transactiontype/name')]
    if source.findtext('type') != 'POSTGRES' or types(source) != types(config):
        raise RuntimeError('Installed sample DBMS/transaction order does not match template')
    secret = config.findtext('password') or ''
    def redact(value):
        return value.replace(secret, 'REDACTED') if secret else value
    run_id = recovery.utc().replace('-', '').replace(':', '').replace('.', '') + '-' + uuid.uuid4().hex[:8]
    application = 'smallbank_crash_' + uuid.uuid4().hex[:12]
    url = matched_protocol.validate_main_endpoint(config.findtext('url'))
    if url.username or url.password:
        raise RuntimeError('JDBC URL must not embed credentials')
    query = [(key, value) for key, value in parse_qsl(url.query) if key.lower() != 'applicationname']
    query.append(('ApplicationName', application))
    config.find('url').text = 'jdbc:' + urlunsplit(url._replace(query=urlencode(query)))
    config.find('works/work/time').text = str(matched_protocol.WORKLOAD_SECONDS)
    out = matched_protocol.output_directory(args.output_dir, 'cr04')
    lab = recovery.Lab(SimpleNamespace(container=args.container, timeout=args.timeout, docker_cli=baseline.select_docker()), out)
    process = None
    injected = False
    capture = None
    temp = None
    try:
        print(f'Evidence: {out}', flush=True)
        matched_protocol.reset_trial(args.container, url.path.lstrip('/'), out / 'seed-reset.json')
        settings = lab.preflight()
        if lab.user != config.findtext('username') or lab.database != url.path.lstrip('/'):
            raise RuntimeError('JDBC config and recovery source database/user differ')
        before = lab.smallbank()
        recovery.save(out / 'smallbank-before.json', before)
        baseline_columns = baseline.smallbank_balance_columns(lab.sql)
        safe = copy.deepcopy(config)
        safe.find('password').text = 'REDACTED'
        ET.ElementTree(safe).write(out / 'config.redacted.xml', encoding='utf-8', xml_declaration=True)
        recovery.save(out / 'run.json', {'scenario': 'smallbank-crash', 'started_at': recovery.utc(),
            'jar_sha256': hashlib.sha256(jar.read_bytes()).hexdigest(),
            'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'java_version': baseline.command([java, '-version']).strip(),
            'image_id': lab.image, 'application_name': application,
            'offset_seconds': offset, 'offset_anchor': 'first_observed_UPDATE',
            'workload_seconds': matched_protocol.WORKLOAD_SECONDS,
            'dataset_provenance': matched_protocol.provenance(), 'balance_columns': baseline_columns,
            'settings': settings,
            'resources': lab.docker('inspect', args.container, '--format', '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}'),
            'comparison_status': 'provisional_until_MySQL_configuration_and_build_provenance_agreed'})
        updates_sql = "SELECT COALESCE(sum(n_tup_upd),0) FROM pg_stat_user_tables WHERE schemaname='public' AND relname IN ('checking','savings');"
        updates_before = int(lab.sql(updates_sql))
        temp = tempfile.TemporaryDirectory(prefix='smallbank-crash-')
        private_config = Path(temp.name) / 'config.xml'
        private_config.touch(mode=0o600)
        ET.ElementTree(config).write(private_config, encoding='utf-8', xml_declaration=True)
        raw_out = Path(temp.name) / 'output'
        raw_out.mkdir()
        capture = (Path(temp.name) / 'console.log').open('w+', encoding='utf-8')
        process = subprocess.Popen([java, '-jar', 'benchbase.jar', '-b', 'smallbank',
            '-c', str(private_config), '--execute=true', '-d', str(raw_out)], cwd=dist,
            stdout=capture, stderr=subprocess.STDOUT)
        print(f'BenchBase started; waiting for UPDATE, then offset {offset}s.', flush=True)
        deadline = time.monotonic() + 60
        observation = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('BenchBase stopped before fault')
            observed = lab.sql(f"SELECT row_to_json(a) FROM (SELECT pid,application_name,state,xact_start,query FROM pg_stat_activity WHERE application_name='{application}' AND state='active' AND ltrim(upper(query)) LIKE 'UPDATE %' LIMIT 1) a;")
            if observed:
                observation = json.loads(observed)
                anchor = time.monotonic()
                break
            time.sleep(0.02)
        if observation is None:
            raise RuntimeError('No UPDATE observed within 60s; no crash injected')
        while time.monotonic() < anchor + offset:
            if process.poll() is not None:
                raise RuntimeError('BenchBase exited before requested CR04 offset; no crash injected')
            time.sleep(0.05)
        recovery.save(out / 'inflight-observation.json', {'observed_at': recovery.utc(),
            'writer': observation, 'table_updates_before': updates_before,
            'table_updates_before_fault': int(lab.sql(updates_sql)),
            'limitation': 'Observed before Docker kill; scheduling delay exists before signal delivery'})
        fault_time = recovery.utc()
        recovery.save(out / 'fault.json', {'requested_at': fault_time, 'type': 'docker kill --signal=KILL'})
        if process.poll() is not None:
            raise RuntimeError('BenchBase stopped before injection; no crash injected')
        injected = True
        metrics = matched_protocol.recover_crash(lab)
        # Match MySQL: client handling follows DB readiness, outside database RTO.
        client_timed_out = False
        try:
            process.wait(timeout=360)
        except subprocess.TimeoutExpired:
            client_timed_out = True
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        after = lab.smallbank()
        recovery.save(out / 'smallbank-after.json', after)
        result = {'scenario': 'smallbank-crash', 'passed': structural_integrity(before, after),
            'fault_requested_at': fault_time, **metrics,
            'scenario_code': 'CR04', 'planned_offset_seconds': offset,
            'actual_offset_seconds': metrics['fault_monotonic'] - anchor,
            'planned_offset_s': offset, 'actual_offset_ms': (metrics['fault_monotonic'] - anchor) * 1000,
            'client_exit_code': process.returncode, 'client_timed_out': client_timed_out,
            'dataset_provenance': matched_protocol.provenance(),
            'workload': 'BenchBase SmallBank, rate 100, one terminal, SERIALIZABLE',
            'rpo_confirmed_lost_transactions': None,
            'rpo_note': 'Not measured: no external commit-ACK journal for BenchBase transactions',
            'integrity_scope': 'Row counts, NULL/orphan and schema checks; before/after hashes may differ due to legitimate transactions',
            'smallbank_hashes_unchanged': all(before[t]['md5_ordered_chunks'] == after[t]['md5_ordered_chunks'] for t in ('accounts','checking','savings')),
            'completed_at': recovery.utc()}
        recovery.save(out / 'result.json', result)
        print(json.dumps(result, indent=2), flush=True)
        return 0 if result['passed'] else 1
    except Exception as error:
        recovery.save(out / 'result.json', {'scenario': 'smallbank-crash', 'passed': False,
            'error': redact(str(error)), 'completed_at': recovery.utc()})
        raise
    finally:
        if process and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if injected:
            try:
                lab.docker('start', lab.container)
            except RuntimeError:
                pass
        if capture:
            capture.flush()
            capture.seek(0)
            (out / 'benchbase-console.log').write_text(redact(capture.read()), encoding='utf-8')
            capture.close()
            for path in raw_out.rglob('*'):
                if path.is_file():
                    dest = out / 'benchbase-output' / path.relative_to(raw_out)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(redact(path.read_text(encoding='utf-8', errors='replace')), encoding='utf-8')
        if temp:
            temp.cleanup()
        lab.logs()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(f'FAILED: {error}', file=sys.stderr)
        sys.exit(1)
