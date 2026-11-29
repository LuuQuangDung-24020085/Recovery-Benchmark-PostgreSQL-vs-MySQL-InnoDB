"""Run the existing MySQL suite from LF-only temporary execution copies.

Original MySQL files, dataset policies, arguments and result paths are preserved.
The original --confirm-lab requirement remains in force. --prepare-only validates
the execution copies without Docker, database access or benchmark execution.
"""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pathlib import Path
import hashlib
import argparse
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[2]
ANCHOR = "    scripts=repo/'scripts/mysql'"


def prepare(destination):
    source = ROOT / 'scripts/mysql'
    hashes = {}
    for path in source.rglob('*.sh'):
        data = path.read_bytes()
        hashes[path] = hashlib.sha256(data).hexdigest()
        target = destination / 'mysql' / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data.replace(b'\r\n', b'\n'))
    crash = destination / 'mysql/crash/cr04_random_workload.sh'
    crash_source = crash.read_text(encoding='utf-8')
    config_line = 'CONFIG="$REPO/benchbase/configs/mysql/smallbank_crash.xml"'
    if crash_source.count(config_line) != 1:
        raise ValueError('Unexpected CR04 config selection; no benchmark started')
    crash.write_text(crash_source.replace(config_line,
        'CONFIG="${DBMS_MYSQL_CRASH_CONFIG:?Verified private CR04 configuration required}"'),
        encoding='utf-8', newline='\n')
    wrapper = (destination / 'mysql/run_recovery_trials.sh').read_text(encoding='utf-8')
    marker = "exec python3 - \"$@\" <<'PY'\n"
    if wrapper.count(marker) != 1 or not wrapper.endswith('PY\n'):
        raise ValueError('Unexpected MySQL launcher format; no benchmark started')
    body = wrapper.split(marker, 1)[1][:-len('PY\n')]
    if body.count(ANCHOR) != 1:
        raise ValueError('Unexpected MySQL child-script mapping; no benchmark started')
    # Only the execution-copy location changes; repo and output locations do not.
    body = body.replace(ANCHOR, "    scripts=pathlib.Path(__file__).resolve().parent/'mysql'")
    compile(body, 'mysql_lf_execution.py', 'exec')
    runner = destination / 'mysql_lf_execution.py'
    runner.write_text(body, encoding='utf-8', newline='\n')
    return runner, hashes


def needs_cr04(args):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--scenario')
    parser.add_argument('--suite', default='all')
    parser.add_argument('--confirm-lab', action='store_true')
    options, _ = parser.parse_known_args(args)
    return options.confirm_lab and (options.scenario == 'cr04' or
        (options.scenario is None and options.suite in ('all', 'crash')))


def create_crash_config(destination, runtime):
    from scripts.common.premeasurement_check import config_check
    baseline_path = Path(runtime['private_config'])
    if not config_check(baseline_path)['passed']:
        raise ValueError('Verified baseline configuration changed; no reset started')
    baseline = ET.parse(baseline_path).getroot()
    url = baseline.findtext('url') or ''
    expected_url = ('jdbc:mysql://127.0.0.1:3307/benchbase?rewriteBatchedStatements=true'
                    '&allowPublicKeyRetrieval=true&sslMode=DISABLED')
    if url != expected_url or not baseline.findtext('username') or not baseline.findtext('password'):
        raise ValueError('Unexpected verified baseline endpoint or credentials; no reset started')
    tree = ET.parse(ROOT / 'benchbase/configs/mysql/smallbank_crash.xml')
    root = tree.getroot()
    if root.findtext('works/work/time') != '300' or root.findtext('type') != 'MYSQL':
        raise ValueError('Expected 300-second MySQL CR04 workload; no reset started')
    for key in ('username', 'password'):
        root.find(key).text = baseline.findtext(key)
    # The original CR04 guard requires localhost; the port/database remain pinned.
    root.find('url').text = url.replace('jdbc:mysql://127.0.0.1:', 'jdbc:mysql://localhost:', 1)
    config = destination / 'mysql-cr04.private.xml'
    config.touch(mode=0o600)
    tree.write(config, encoding='utf-8', xml_declaration=True)
    # Reuse the baseline protocol validator with only its duration restored to 60.
    root.find('works/work/time').text = '60'
    validation = destination / 'mysql-cr04.protocol-check.xml'
    validation.touch(mode=0o600)
    tree.write(validation, encoding='utf-8', xml_declaration=True)
    if not config_check(validation)['passed']:
        raise ValueError('CR04 workload differs from agreed SmallBank protocol; no reset started')
    validation.unlink()
    return config, baseline.findtext('password')


def verified_cr04(destination, env):
    from scripts.mysql import mysql_peer_runtime as peer
    from scripts.mysql.run_mysql_baseline import load_runtime, redact
    runtime = load_runtime()
    distribution = Path(runtime['distribution'])
    build = peer.inspect_supplied(distribution)
    java = peer.choose_java(env.get('JAVA_BIN') or runtime['java']['executable'],
                            build['minimum_java_major'], False)
    config, secret = create_crash_config(destination, runtime)
    probe = destination / 'PeerJdbcCheck.java'
    probe.write_text(peer.PROBE, encoding='utf-8')
    checked = subprocess.run([java['executable'], '--class-path',
        str(distribution / 'benchbase.jar') + os.pathsep + str(distribution / 'lib/*'),
        str(probe), str(config)], cwd=distribution, capture_output=True,
        text=True, encoding='utf-8', errors='replace', timeout=90)
    if checked.returncode or 'JDBC_OK' not in checked.stdout:
        raise ValueError('CR04 JDBC check failed BEFORE reset/crash: ' +
            redact((checked.stdout + checked.stderr)[-4000:], (secret,)))
    env.update({'DBMS_MYSQL_CRASH_CONFIG': str(config), 'BENCHBASE_HOME': str(distribution),
                'JAVA_BIN': java['executable']})
    print('CR04 JDBC CHECK PASSED: baseline credentials; 300-second workload; no reset/crash yet.', flush=True)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    prepare_only = args == ['--prepare-only']
    if not prepare_only and sys.platform != 'linux':
        raise ValueError('Execute this launcher inside Ubuntu/WSL')
    with tempfile.TemporaryDirectory(prefix='dbms-mysql-lf-') as temporary:
        runner, hashes = prepare(Path(temporary))
        if prepare_only:
            print(f'PREPARE PASSED: {len(hashes)} LF execution copies; Python launcher compiles; no database accessed.')
            return 0
        print('Using temporary LF copies; original MySQL scripts and result paths unchanged.', flush=True)
        env = os.environ.copy()
        env['REPO_ROOT'] = str(ROOT)
        if needs_cr04(args):
            verified_cr04(Path(temporary), env)
        try:
            return subprocess.run([sys.executable, str(runner), *args], cwd=ROOT, env=env).returncode
        finally:
            if any(hashlib.sha256(path.read_bytes()).hexdigest() != digest for path, digest in hashes.items()):
                print('NOTICE: an original MySQL script changed during execution; inspect workspace changes.', file=sys.stderr)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        raise SystemExit(2)
