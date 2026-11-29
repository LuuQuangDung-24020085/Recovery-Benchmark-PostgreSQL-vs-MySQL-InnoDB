"""SmallBank PITR: backup, real workload, committed DELETE, restore and source repair. Run in Ubuntu/WSL."""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

from scripts.postgres import postgres_baseline as baseline

ROOT = Path(__file__).resolve().parents[2]
from scripts.postgres import recovery


def repair_source(lab):
    rows_file = lab.out / 'checking-before-delete.json'
    if not rows_file.exists():
        return {'needed': False, 'passed': True}
    # Use original JSON text to preserve PostgreSQL's numeric serialization.
    literal = rows_file.read_text(encoding='utf-8').replace("'", "''")
    lab.sql("INSERT INTO public.checking SELECT * FROM json_populate_recordset(NULL::public.checking, '"
            + literal + "'::json) ON CONFLICT (custid) DO NOTHING;")
    repaired = lab.smallbank()
    expected = json.loads((lab.out / 'smallbank-target.json').read_text(encoding='utf-8'))
    recovery.save(lab.out / 'smallbank-source-repaired.json', repaired)
    return {'needed': True, 'passed': repaired == expected,
            'note': 'After PITR validation, reinsert original deleted checking rows on source; not included in RTO'}


def legacy_main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--distribution', type=Path,
                        default=Path('/home/nhan/database-recovery/dist/postgres/benchbase-postgres'))
    parser.add_argument('--container', default='dbms-postgres')
    parser.add_argument('--java-bin', default=os.environ.get('JAVA_BIN', 'java'), help='Exact Java executable; defaults to JAVA_BIN or PATH java')
    parser.add_argument('--workload-seconds', type=int, default=60)
    parser.add_argument('--backup-timeout', type=int, default=1800)
    parser.add_argument('--timeout', type=int, default=180)
    parser.add_argument('--transactions', type=int, default=20)
    args = parser.parse_args()
    if not 10 <= args.workload_seconds <= 600 or args.backup_timeout < 30 or args.timeout < 30 or not 1 <= args.transactions <= 10000:
        parser.error('workload-seconds must be 10..600; timeouts >=30; transactions 1..10000')
    dist = args.distribution.expanduser().resolve()
    java = shutil.which(str(Path(args.java_bin).expanduser()))
    jar = dist / 'benchbase.jar'
    if not java or not jar.is_file():
        raise RuntimeError('Java and BenchBase distribution are required')
    source = ET.parse(dist / 'config/postgres/sample_smallbank_config.xml').getroot()
    config = ET.parse(baseline.TEMPLATE).getroot()
    for key in ('type', 'driver', 'url', 'username', 'password'):
        value = source.findtext(key)
        if value is None:
            raise RuntimeError(f'Distribution sample missing {key}')
        config.find(key).text = value
    if source.findtext('type') != 'POSTGRES' or [n.text for n in source.findall('transactiontypes/transactiontype/name')] != [n.text for n in config.findall('transactiontypes/transactiontype/name')]:
        raise RuntimeError('DBMS/transaction order differs from installed sample')
    config.find('works/work/time').text = str(args.workload_seconds)
    secret = config.findtext('password') or ''
    def redact(text):
        return text.replace(secret, 'REDACTED') if secret else text

    run_id = 'sb-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
    out = ROOT / 'experiments/pitr/postgres' / run_id
    out.mkdir(parents=True, exist_ok=False)
    lab = recovery.Lab(args, out)
    result = {'scenario': 'smallbank-pitr', 'passed': False}
    def workload(active_lab):
        from urllib.parse import urlsplit
        url = urlsplit(config.findtext('url').removeprefix('jdbc:'))
        if url.username or url.password or active_lab.database != url.path.lstrip('/') or active_lab.user != config.findtext('username'):
            raise RuntimeError('BenchBase database/user does not match PostgreSQL source')
        before = active_lab.smallbank()
        recovery.save(out / 'smallbank-before-workload.json', before)
        safe = copy.deepcopy(config)
        safe.find('password').text = 'REDACTED'
        ET.ElementTree(safe).write(out / 'config.redacted.xml', encoding='utf-8', xml_declaration=True)
        print(f'Backup verified; running SmallBank for {args.workload_seconds}s.', flush=True)
        with tempfile.TemporaryDirectory(prefix='smallbank-pitr-') as temporary:
            private_config = Path(temporary) / 'config.xml'
            private_config.touch(mode=0o600)
            ET.ElementTree(config).write(private_config, encoding='utf-8', xml_declaration=True)
            output = Path(temporary) / 'output'
            output.mkdir()
            try:
                executed = subprocess.run([java, '-jar', 'benchbase.jar', '-b', 'smallbank',
                    '-c', str(private_config), '--execute=true', '-d', str(output)], cwd=dist,
                    capture_output=True, text=True, encoding='utf-8', errors='replace',
                    timeout=max(180, args.workload_seconds * 3))
                (out / 'benchbase-console.log').write_text(redact(executed.stdout + executed.stderr), encoding='utf-8')
                if executed.returncode:
                    raise RuntimeError('BenchBase workload failed; see benchbase-console.log')
                summaries = list(output.glob('*.summary.json'))
                if len(summaries) != 1:
                    raise RuntimeError('Missing BenchBase summary')
                summary = json.loads(summaries[0].read_text(encoding='utf-8'))
                if summary.get('DBMS Type') != 'POSTGRES' or summary.get('Measured Requests', 0) <= 0:
                    raise RuntimeError('No measured PostgreSQL SmallBank requests')
            finally:
                for path in output.rglob('*'):
                    if path.is_file():
                        dest = out / 'benchbase-output' / path.relative_to(output)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_text(redact(path.read_text(encoding='utf-8', errors='replace')), encoding='utf-8')
        clients = active_lab.sql("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND backend_type='client backend';")
        if clients != '0':
            raise RuntimeError('Database clients still connected after workload; refusing PITR target/DELETE')
        after = active_lab.smallbank()
        if not recovery.smallbank_valid(after) or all(before[t]['md5_ordered_chunks'] == after[t]['md5_ordered_chunks'] for t in ('checking', 'savings')):
            raise RuntimeError('SmallBank data invalid or no balance changes observed after workload')
        recovery.save(out / 'smallbank-after-workload.json', after)

    try:
        print(f'Evidence: {out}', flush=True)
        lab.preflight()
        recovery.save(out / 'run.json', {'scenario': 'smallbank-pitr', 'started_at': recovery.utc(),
            'jar_sha256': hashlib.sha256(jar.read_bytes()).hexdigest(),
            'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'recovery_runner_sha256': hashlib.sha256(Path(recovery.__file__).read_bytes()).hexdigest(),
            'workload_seconds': args.workload_seconds, 'image_id': lab.image,
            'java_version': baseline.command([java, '-version']).strip(),
            'resources': lab.docker('inspect', args.container, '--format', '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}'),
            'comparison_status': 'provisional_until_MySQL_configuration_and_build_provenance_agreed'})
        result = recovery.pitr(lab, 'recovery_' + uuid.uuid4().hex[:16], run_id, smallbank_workload=workload)
        # ACK-based fields inherited from the auxiliary transfer journal are not SmallBank RPO.
        result['auxiliary_ack_validation'] = {k: result.pop(k) for k in (
            'acknowledged_count', 'recovered_count', 'missing_acknowledged', 'present_without_recorded_ack',
            'atomic_transfer_invariant', 'rpo_confirmed_lost_transactions', 'rpo_scope')}
        result['rpo_confirmed_lost_transactions'] = None
        result['rpo_note'] = 'SmallBank validated against target snapshot; no external ACK journal for individual BenchBase transactions'
        fault = json.loads((out / 'fault.json').read_text(encoding='utf-8'))
        result['pitr_target_gap_seconds_observed'] = (
            datetime.fromisoformat(fault['delete_committed_at'])
            - datetime.fromisoformat(result['target']['created_at_observed'])).total_seconds()
        result['target_gap_definition'] = 'Observed restore-point creation to DELETE commit; reported separately from crash RPO'
    except Exception as error:
        result = {'scenario': 'smallbank-pitr', 'passed': False, 'error': redact(str(error))}
    finally:
        try:
            result['source_repair'] = repair_source(lab)
            result['passed'] = result['passed'] and result['source_repair']['passed']
        except Exception as error:
            result['passed'] = False
            result['source_repair'] = {'passed': False, 'error': redact(str(error))}
        if getattr(lab, 'restore_container', None):
            try:
                # Preserve backup/container/volume evidence, release RAM before the next run.
                lab.docker('stop', lab.restore_container, timeout=60)
                result['restore_container_stopped'] = True
            except Exception as error:
                result['restore_container_stopped'] = False
                result['cleanup_error'] = redact(str(error))
                result['passed'] = False
        lab.logs()
        result['completed_at'] = recovery.utc()
        recovery.save(out / 'result.json', result)
        print(json.dumps(result, indent=2), flush=True)
    return 0 if result['passed'] else 1


def main():
    # The old auxiliary-journal PITR is retained for historical interpretation.
    # This entry point now uses the matched SmallBank protocol and requires --execute.
    from scripts.postgres import matched_recovery
    return matched_recovery.main()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(f'FAILED: {error}', file=sys.stderr)
        sys.exit(1)
