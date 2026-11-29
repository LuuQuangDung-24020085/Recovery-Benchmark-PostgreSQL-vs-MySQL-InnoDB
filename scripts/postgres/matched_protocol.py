"""Shared PostgreSQL comparison policy derived from the current MySQL launchers."""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import json
from pathlib import Path
import subprocess
import time
import uuid
from urllib.parse import urlsplit

from scripts.postgres import smallbank_seed
from scripts.common.premeasurement_check import SEED_SHA256

WORKLOAD_SECONDS = 300
OFFSET_MIN, OFFSET_MAX = 60, 240
TRIALS, COOLDOWN_SECONDS = 3, 5
DELETE_ROWS = 1000


def validate_main_endpoint(jdbc_url):
    url = urlsplit(jdbc_url.removeprefix('jdbc:'))
    if (url.scheme != 'postgresql' or url.hostname not in ('localhost','127.0.0.1')
        or url.port != 5434 or url.path != '/benchbase' or url.username or url.password):
        raise ValueError('Main BenchBase URL must target localhost:5434/benchbase without embedded credentials')
    return url


def reset_trial(container, database, evidence=None):
    if container != 'dbms-postgres' or database != 'benchbase':
        raise ValueError('Common-seed reset is restricted to dbms-postgres/benchbase')
    result = smallbank_seed.execute('reset', smallbank_seed.SEED_PATH,
                                    smallbank_seed.CSV_DIR, smallbank_seed.PACKAGE)
    if not result['passed']:
        raise RuntimeError('Common-seed reset failed; no workload may start')
    if evidence is not None:
        Path(evidence).write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    return result


def wait_select_one(lab, container=None):
    deadline = time.monotonic() + lab.args.timeout
    while time.monotonic() < deadline:
        try:
            if lab.sql('SELECT 1;', container, timeout=3).strip() == '1':
                return {'readiness': 'SELECT 1', 'completed_monotonic': time.monotonic()}
        except RuntimeError:
            pass
        time.sleep(0.25)
    raise RuntimeError('SELECT 1 did not succeed within readiness timeout')


def recover_crash(lab):
    """RTO ends before client handling and full data verification, like MySQL."""
    started = time.monotonic()
    lab.docker('kill', '--signal=KILL', lab.container)
    exit_code = int(lab.docker('inspect', lab.container, '--format', '{{.State.ExitCode}}'))
    lab.docker('start', lab.container)
    probe = wait_select_one(lab)
    elapsed = time.monotonic() - started
    if exit_code != 137:
        raise RuntimeError(f'Expected SIGKILL exit 137; observed {exit_code}')
    return {'rto_seconds': elapsed, 'rto_ms': elapsed * 1000, 'exit_code': exit_code,
            'fault_monotonic': started,
            'probe': probe, 'rto_definition': 'Immediately before Docker SIGKILL to SELECT 1 success; restart included; client handling and integrity excluded'}


def validate_offset(value):
    if not OFFSET_MIN <= value <= OFFSET_MAX:
        raise ValueError('CR04 offset must be in [60,240] seconds')
    return value


def provenance():
    return {'dataset': 'common_mysql_seed', 'source_sha256': SEED_SHA256,
            'comparison_status': 'protocol_aligned_build_pair_and_live_validation_pending'}


def output_directory(path, kind):
    root = smallbank_seed.ROOT / 'results/raw/postgres-aligned'
    target = Path(path).resolve() if path else root / kind / uuid.uuid4().hex
    target.relative_to((smallbank_seed.ROOT / 'results/raw').resolve())
    check = subprocess.run(['git', 'check-ignore', '-q', '--', str(target / 'result.json')],
                           cwd=smallbank_seed.ROOT, capture_output=True)
    if check.returncode:
        raise ValueError('Measurement output must be Git-ignored')
    target.mkdir(parents=True, exist_ok=False)
    return target
