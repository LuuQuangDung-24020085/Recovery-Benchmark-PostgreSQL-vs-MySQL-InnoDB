"""Controlled COMMIT-boundary crash tests, with an external durable ACK journal.

Uses instrumented transfers in a separate schema, not BenchBase transactions.
The during-commit case blocks a deferred trigger inside COMMIT, before durability.
"""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
from collections import deque
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import queue
import random
import statistics
import subprocess
import sys
import threading
import time
import uuid

from scripts.postgres import recovery

ROOT = Path(__file__).resolve().parents[2]
PHASES = ('before-commit', 'during-commit', 'after-commit', 'random')


class Journal:
    def __init__(self, directory):
        self.lock = threading.RLock()
        self.file = (Path(directory) / 'client-events.jsonl').open('x', encoding='utf-8')
        self.events = []

    def record(self, kind, seq):
        with self.lock:
            event = {'kind': kind, 'seq': int(seq), 'observed_at': recovery.utc(),
                     'observed_monotonic': time.monotonic()}
            self.file.write(json.dumps(event) + '\n')
            self.file.flush()
            os.fsync(self.file.fileno())
            event['durable_monotonic'] = time.monotonic()
            self.events.append(event)

    def snapshot(self, cutoff=None):
        with self.lock:
            selected = [dict(e) for e in self.events
                        if cutoff is None or e['durable_monotonic'] <= cutoff]
        return {kind: sorted({e['seq'] for e in selected if e['kind'] == kind})
                for kind in ('attempt', 'commit-submit', 'ack')} | {'events': selected}

    def close(self):
        with self.lock:
            self.file.close()


class Psql:
    def __init__(self, lab, name, journal=None):
        recovery.identifier(name)
        self.lab, self.name, self.journal = lab, name, journal
        self.lines, self.tail = queue.Queue(), deque(maxlen=20)
        self.log = (lab.out / (name + '.log')).open('x', encoding='utf-8')
        self.process = subprocess.Popen([getattr(lab, 'docker_cli', 'docker'), 'exec', '-i', lab.container, 'psql', '-X', '-qAt',
            '-v', 'ON_ERROR_STOP=1', '-U', lab.user, '-d', lab.database],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding='utf-8', errors='replace', bufsize=1)
        self.reader_error = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            self.send(f"SET application_name='{name}'; SET synchronous_commit=on; SET default_transaction_isolation='serializable';\n\\echo READY\n")
            self.wait('READY', lab.args.timeout)
        except Exception:
            self.close()
            raise

    def _read(self):
        try:
            for raw in self.process.stdout:
                line = raw.strip()
                self.log.write(raw)
                self.log.flush()
                self.tail.append(line)
                if line.startswith('ACK|') and self.journal is not None:
                    self.journal.record('ack', int(line.split('|')[1]))
                self.lines.put(line)
        except Exception as error:
            self.reader_error = str(error)
        finally:
            self.lines.put(None)

    def send(self, sql):
        if self.process.poll() is not None:
            raise RuntimeError(f'{self.name} stopped: ' + ' / '.join(self.tail))
        self.process.stdin.write(sql)
        self.process.stdin.flush()

    def wait(self, marker, timeout):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f'Timed out waiting for {marker} from {self.name}')
            try:
                line = self.lines.get(timeout=remaining)
            except queue.Empty:
                raise RuntimeError(f'Timed out waiting for {marker} from {self.name}')
            if line is None:
                raise RuntimeError(f'{self.name} connection ended: {self.reader_error or " / ".join(self.tail)}')
            if line == marker:
                return

    def close(self):
        try:
            if self.process.stdin and not self.process.stdin.closed:
                self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        self.reader.join(timeout=5)
        if self.reader.is_alive():
            raise RuntimeError(f'{self.name} output reader did not stop')
        self.process.stdout.close()
        if not self.log.closed:
            self.log.close()


def prepare(client, schema, seq, journal, delay=0):
    recovery.identifier(schema)
    journal.record('attempt', seq)
    client.send(f"BEGIN;\nUPDATE {schema}.accounts SET balance=balance-1 WHERE id=1;\n"
                f"SELECT pg_sleep({float(delay)});\n"
                f"UPDATE {schema}.accounts SET balance=balance+1 WHERE id=2;\n"
                f"INSERT INTO {schema}.journal VALUES ({int(seq)},'transfer_{int(seq)}');\n"
                f"\\echo UPDATED|{int(seq)}\n")
    client.wait(f'UPDATED|{seq}', client.lab.args.timeout)


def commit(client, seq, journal, wait=True):
    # Records intent before submitting; this is not an ACK or evidence of server commit.
    journal.record('commit-submit', seq)
    client.send(f'COMMIT;\n\\echo ACK|{int(seq)}\n')
    if wait:
        client.wait(f'ACK|{seq}', client.lab.args.timeout)


def observe(lab, application):
    recovery.identifier(application)
    value = lab.sql(f"""SELECT row_to_json(a) FROM (
SELECT pid,application_name,state,xact_start,query,wait_event_type,wait_event,
       pg_blocking_pids(pid) AS blocking_pids
FROM pg_stat_activity WHERE datname=current_database() AND application_name='{application}'
LIMIT 1) a;""")
    return json.loads(value) if value else None


def phase_confirmed(phase, observation, client_state, target):
    if phase == 'random':
        return target in client_state['attempt']  # Timer-driven; exact phase is not claimed.
    acked, submitted = set(client_state['ack']), set(client_state['commit-submit'])
    if phase == 'after-commit':
        return target in acked
    if not observation:
        return False
    if phase == 'before-commit':
        return (target not in submitted and target not in acked
                and observation['state'] == 'idle in transaction' and bool(observation['xact_start']))
    return (target in submitted and target not in acked
            and observation['state'] == 'active'
            and observation['query'].lstrip().upper().startswith('COMMIT')
            and observation['wait_event_type'] == 'Lock'
            and observation['wait_event'] == 'advisory'
            and bool(observation['blocking_pids']))


def evaluate(phase, state, client_state, target, at_fault=None):
    result = recovery.assess(state, client_state['ack'])
    present, attempted = set(state['seqs']), set(client_state['attempt'])
    unknown = set(client_state['commit-submit']) - set(client_state['ack'])
    expected = (target not in present if phase in ('before-commit', 'during-commit')
                else target in present if phase == 'after-commit' else True)
    result.update({'target_seq': target if phase != 'random' else None,
                   'target_present_after_recovery': target in present if phase != 'random' else None,
                   'target_expectation_met': expected,
                   'untracked_recovered_sequences': sorted(present - attempted),
                   'unknown_commit_outcomes': [{'seq': seq, 'present_after_recovery': seq in present}
                                               for seq in sorted(unknown)],
                   'not_submitted_to_commit': sorted(attempted - set(client_state['commit-submit']))})
    if at_fault is not None:
        pending = set(at_fault['commit-submit']) - set(at_fault['ack'])
        result['unknown_at_fault_resolved'] = [{'seq': seq, 'present_after_recovery': seq in present}
                                             for seq in sorted(pending)]
        result['acknowledged_before_fault'] = at_fault['ack']
        result['rpo_lost_acknowledged_before_fault_transactions'] = len(set(at_fault['ack']) - present)
    result['passed'] &= expected and not (present - attempted)
    return result


def run_case(args, phase, directory, seed):
    directory.mkdir(parents=True, exist_ok=False)
    lab = recovery.Lab(args, directory)
    suffix = uuid.uuid4().hex[:16]
    schema, application = 'phase_' + suffix, 'phase_writer_' + suffix
    target = args.transactions + 1
    journal = Journal(directory)
    writer = blocker = thread = None
    stop, errors = threading.Event(), []
    injected, fault_clock = False, None
    result = {'scenario': 'commit-phase-crash', 'phase': phase, 'passed': False}
    try:
        print(f'[{phase}] Preflight; evidence: {directory}', flush=True)
        lab.preflight()
        recovery.save(directory / 'run.json', {'phase': phase, 'schema': schema, 'seed': seed,
            'started_at': recovery.utc(), 'image_id': lab.image,
            'transactions_before_target': args.transactions,
            'random_interval_seconds': [args.random_min, args.random_max],
            'resources': lab.docker('inspect', args.container, '--format', '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}'),
            'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'recovery_runner_sha256': hashlib.sha256(Path(recovery.__file__).read_bytes()).hexdigest(),
            'workload': 'Instrumented transfers in isolated schema; NOT BenchBase SmallBank',
            'durability': 'fsync=on, synchronous_commit=on, full_page_writes=on'})
        before = lab.smallbank()
        recovery.save(directory / 'smallbank-before.json', before)
        lab.setup(schema)
        if phase == 'during-commit':
            lock_key = int(uuid.uuid4().hex[:15], 16)
            lab.sql(f"""CREATE FUNCTION {schema}.commit_gate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF current_setting('recovery.commit_gate',true)='on' THEN
  PERFORM pg_advisory_xact_lock({lock_key});
 END IF;
 RETURN NEW;
END; $$;
CREATE CONSTRAINT TRIGGER commit_gate AFTER INSERT ON {schema}.journal
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {schema}.commit_gate();""")
            blocker = Psql(lab, 'phase_blocker_' + suffix)
            blocker.send(f'SELECT pg_advisory_lock({lock_key});\n\\echo BLOCKER_READY\n')
            blocker.wait('BLOCKER_READY', args.timeout)
            recovery.save(directory / 'commit-gate.json', {'lock_key': lock_key,
                'blocker_application': 'phase_blocker_' + suffix,
                'mechanism': 'Deferred constraint trigger waits for session-held advisory lock during COMMIT',
                'commit_record_is_not_yet_durable_at_this_gate': True})
        writer = Psql(lab, application, journal)
        for seq in range(1, args.transactions + 1):
            prepare(writer, schema, seq, journal)
            commit(writer, seq, journal)
        observation, random_delay = None, None
        if phase == 'random':
            random_delay = random.Random(seed).uniform(args.random_min, args.random_max)
            def workload():
                seq = target
                try:
                    while not stop.is_set():
                        prepare(writer, schema, seq, journal, delay=0.02)
                        commit(writer, seq, journal)
                        seq += 1
                except Exception as error:
                    errors.append({'observed_at': recovery.utc(), 'error': str(error)})
            thread = threading.Thread(target=workload, daemon=True)
            thread.start()
            deadline = time.monotonic() + random_delay
            while time.monotonic() < deadline:
                if errors or not thread.is_alive():
                    raise RuntimeError('Writer failed before random crash')
                time.sleep(min(0.01, max(0, deadline - time.monotonic())))
        else:
            if phase == 'during-commit':
                writer.send("SET recovery.commit_gate='on';\n")
            prepare(writer, schema, target, journal)
            if phase != 'before-commit':
                commit(writer, target, journal, wait=phase == 'after-commit')
            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline:
                observation = observe(lab, application)
                if phase_confirmed(phase, observation, journal.snapshot(), target):
                    break
                time.sleep(0.02)
            else:
                raise RuntimeError('Requested phase was not confirmed; crash was not injected')
        frozen = journal.snapshot()
        if not phase_confirmed(phase, observation, frozen, target):
            raise RuntimeError('Phase condition lost before fault; refusing to label this run')
        recovery.save(directory / 'phase-evidence.json', {'phase': phase, 'confirmed': True,
            'observed_at': recovery.utc(), 'observation': observation, 'client_state': frozen,
            'seed': seed if phase == 'random' else None, 'random_delay_seconds': random_delay,
            'interpretation': 'During-COMMIT gate is a deferred trigger before durable commit, not a WAL-flush interception',
            'limitation': 'Observation precedes actual signal delivery; Docker scheduling delay exists'})
        fault_at, fault_clock = recovery.utc(), time.monotonic()
        recovery.save(directory / 'fault.json', {'requested_at': fault_at, 'type': 'docker kill --signal=KILL'})
        injected = True
        lab.docker('kill', '--signal=KILL', lab.container)
        stop.set()
        if thread:
            thread.join(timeout=5)
        # Close the blocker first, also ensuring safe cleanup when testing fails before kill.
        if blocker:
            blocker.close()
            blocker = None
        writer.close()
        writer = None
        if thread and thread.is_alive():
            thread.join(timeout=5)
            if thread.is_alive():
                raise RuntimeError('Writer thread did not stop after fault')
        lab.docker('start', lab.container)
        probe = lab.wait_query(lab.container, schema)
        elapsed = time.monotonic() - fault_clock
        state, after = lab.state(schema), lab.smallbank()
        all_events, at_fault = journal.snapshot(), journal.snapshot(fault_clock)
        recovery.save(directory / 'client-state-at-fault.json', at_fault)
        recovery.save(directory / 'client-state-final.json', all_events)
        recovery.save(directory / 'recovered-state.json', state)
        recovery.save(directory / 'smallbank-after.json', after)
        assessment = evaluate(phase, state, all_events, target, at_fault)
        assessment['smallbank_unchanged'] = before == after
        assessment['passed'] &= before == after and recovery.smallbank_valid(after)
        result = {'scenario': 'commit-phase-crash', 'phase': phase, 'schema': schema,
            'fault_requested_at': fault_at, 'probe': probe, 'rto_seconds': elapsed,
            'rto_definition': 'Before Docker kill invocation to successful table probe; includes client shutdown and manual restart',
            'rpo_unit': 'lost acknowledged transactions, not seconds',
            'workload': 'Instrumented isolated-schema transfers; NOT BenchBase SmallBank',
            'phase_confirmed_before_signal': True, 'seed': seed if phase == 'random' else None,
            'random_delay_seconds': random_delay, 'writer_errors_at_fault': errors, **assessment}
    except Exception as error:
        result.update({'passed': False, 'error': str(error), 'crash_injected': injected})
    finally:
        stop.set()
        for client in (blocker, writer):
            if client:
                try:
                    client.close()
                except Exception as error:
                    result['passed'] = False
                    result.setdefault('cleanup_errors', []).append(str(error))
        if thread:
            thread.join(timeout=5)
        if injected:
            try:
                lab.docker('start', lab.container)
            except Exception as error:
                result['passed'] = False
                result.setdefault('cleanup_errors', []).append(str(error))
        journal.close()
        lab.logs()
        result['completed_at'] = recovery.utc()
        recovery.save(directory / 'result.json', result)
        print(json.dumps(result, indent=2), flush=True)
    return result


def summarize_suite(results, phases, runs):
    planned = len(phases) * runs
    complete = len(results) == planned
    report = {'passed': complete and all(r['passed'] for r in results),
              'complete': complete, 'planned_runs': planned, 'completed_runs': len(results),
              'phase_counts': {p: sum(r['phase'] == p and r['passed'] for r in results) for p in phases},
              'results': results, 'phase_statistics': {}}
    for phase in phases:
        cases = [r for r in results if r['phase'] == phase]
        elapsed = [r['rto_seconds'] for r in cases if r['passed']]
        report['phase_statistics'][phase] = {
            'passed_runs': sum(r['passed'] for r in cases),
            'failed_runs': sum(not r['passed'] for r in cases),
            'rto_seconds': {'median': statistics.median(elapsed), 'min': min(elapsed), 'max': max(elapsed),
                            'sample_stddev': statistics.stdev(elapsed) if len(elapsed) > 1 else None} if elapsed else None,
            'lost_acknowledged_transactions': sum(r.get('rpo_confirmed_lost_transactions', 0) for r in cases),
            'unknown_at_fault_count': sum(len(r.get('unknown_at_fault_resolved', [])) for r in cases)}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=(*PHASES, 'all'))
    parser.add_argument('--runs', type=int, default=1, help='Runs per phase; stop the suite on any failure')
    parser.add_argument('--transactions', type=int, default=20, help='Confirmed warm-up transfers before the target/fault')
    parser.add_argument('--seed', type=int, default=20261128)
    parser.add_argument('--random-min', type=float, default=0.2)
    parser.add_argument('--random-max', type=float, default=1.5)
    parser.add_argument('--timeout', type=int, default=120)
    parser.add_argument('--container', default='dbms-postgres')
    args = parser.parse_args()
    if not 1 <= args.runs <= 20 or not 1 <= args.transactions <= 1000 or args.timeout < 10 or not 0.05 <= args.random_min <= args.random_max <= 30:
        parser.error('runs 1..20, transactions 1..1000, timeout >=10, random interval 0.05..30 seconds')
    phases = PHASES if args.phase == 'all' else (args.phase,)
    suite_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
    directory = ROOT / 'experiments/commit-phases/postgres' / suite_id
    directory.mkdir(parents=True, exist_ok=False)
    results = []
    for phase in phases:
        for run in range(1, args.runs + 1):
            print(f'=== {phase} {run}/{args.runs} ===', flush=True)
            result = run_case(args, phase, directory / f'{phase}-{run:02d}', args.seed + run - 1)
            results.append(result)
            recovery.save(directory / 'suite-result.json', summarize_suite(results, phases, args.runs))
            if not result['passed']:
                print(f'SUITE STOPPED: {directory}', file=sys.stderr)
                return 1
    print(f'COMMIT PHASE SUITE PASSED: {directory}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
