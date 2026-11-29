"""Offline protocol/outcome tests. They do not prove actual PostgreSQL recovery."""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import io
import contextlib
import json
from pathlib import Path
import queue
import re
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/postgres'))
from scripts.postgres import commit_phase_crash as phase


def state(seqs, balance_count=None):
    seqs = list(seqs)
    count = len(seqs) if balance_count is None else balance_count
    return {'seqs': seqs, 'balances': {'1': phase.recovery.INITIAL_BALANCE-count, '2': count}}


def snapshot():
    return {'accounts': {'rows':100, 'null_custid':0, 'null_name':0, 'md5_ordered_chunks':'same'},
            'checking': {'rows':100,'null_custid':0,'null_balance':0,'md5_ordered_chunks':'same'},
            'savings': {'rows':100,'null_custid':0,'null_balance':0,'md5_ordered_chunks':'same'},
            'orphan_checking':0, 'orphan_savings':0}


class FakeLab:
    def __init__(self, args, out):
        self.args, self.out = args, Path(out)
        self.container = args.container
        self.user, self.database, self.image = 'admin', 'benchbase', 'fixture-image'
        self.present, self.commands, self.clients = [], [], []
        self.crashed = False
        self.lock = threading.RLock()

    def preflight(self):
        return {}

    def smallbank(self):
        return snapshot()

    def setup(self, schema):
        self.present = []

    def sql(self, query):
        if 'CREATE FUNCTION' in query:
            return ''
        raise AssertionError(query)

    def docker(self, *args):
        self.commands.append(args)
        with self.lock:
            if args[0] == 'kill':
                self.crashed = True
            elif args[0] == 'start':
                self.crashed = False
        return 'fixture'

    def wait_query(self, container, schema):
        return {'completed_at':'fixture', 'answer':{'in_recovery':False,'count':len(self.present)}}

    def state(self, schema):
        return state(self.present)

    def logs(self):
        pass


class FakePsql:
    def __init__(self, lab, name, journal=None):
        self.lab, self.name, self.journal = lab, name, journal
        self.pending = None
        self.gated, self.closed = False, False
        lab.clients.append(self)

    def send(self, sql):
        with self.lab.lock:
            if self.lab.crashed:
                raise RuntimeError('server killed')
            if "SET recovery.commit_gate='on'" in sql:
                self.gated = True
            match = re.search(r'INSERT INTO .*?VALUES \((\d+),', sql)
            if match:
                self.pending = int(match.group(1))
            if sql.startswith('COMMIT;') and not self.gated:
                self.lab.present.append(self.pending)
                self.journal.record('ack', self.pending)
                self.pending = None

    def wait(self, marker, timeout):
        if self.lab.crashed:
            raise RuntimeError('connection ended')

    def close(self):
        self.closed = True


def fake_observation(lab, app):
    client = next(c for c in lab.clients if c.name == app)
    if client.gated:
        return {'pid':11, 'state':'active', 'xact_start':'fixture', 'query':'COMMIT;',
                'wait_event_type':'Lock', 'wait_event':'advisory', 'blocking_pids':[12]}
    return {'pid':11,'state':'idle in transaction' if client.pending else 'idle',
            'xact_start':'fixture' if client.pending else None, 'query':'INSERT',
            'wait_event_type':'Client','wait_event':'ClientRead','blocking_pids':[]}


class CommitPhaseTests(unittest.TestCase):
    def test_phase_evidence_rejects_uncontrolled_commit(self):
        submitted = {'attempt':[1], 'commit-submit':[1], 'ack':[]}
        observation = {'state':'active','xact_start':'x','query':'COMMIT;',
                       'wait_event_type':'IO','wait_event':'WALSync','blocking_pids':[]}
        self.assertFalse(phase.phase_confirmed('during-commit', observation, submitted, 1))
        self.assertFalse(phase.phase_confirmed('after-commit', observation, submitted, 1))
        self.assertFalse(phase.phase_confirmed('before-commit', observation, submitted, 1))

    def test_unknown_commit_may_be_present_or_absent_without_claiming_ack_loss(self):
        client = {'attempt':[1,2], 'commit-submit':[1,2], 'ack':[1]}
        for present in ([1], [1,2]):
            result = phase.evaluate('random', state(present), client, 2, client)
            self.assertTrue(result['passed'])
            self.assertEqual(result['rpo_confirmed_lost_transactions'], 0)
            self.assertEqual(result['unknown_commit_outcomes'][0]['present_after_recovery'], 2 in present)

    def test_acknowledged_loss_and_partial_updates_fail(self):
        client = {'attempt':[1,2], 'commit-submit':[1,2], 'ack':[1,2]}
        self.assertFalse(phase.evaluate('after-commit', state([1]), client, 2)['passed'])
        self.assertFalse(phase.evaluate('after-commit', state([1,2], 3), client, 2)['passed'])

    def test_precommit_and_gated_commit_must_not_survive(self):
        client = {'attempt':[1,2], 'commit-submit':[1], 'ack':[1]}
        for name in ('before-commit','during-commit'):
            self.assertTrue(phase.evaluate(name, state([1]), client, 2)['passed'])
            self.assertFalse(phase.evaluate(name, state([1,2]), client, 2)['passed'])

    def test_untracked_commits_fail(self):
        client = {'attempt':[1], 'commit-submit':[1], 'ack':[1]}
        self.assertFalse(phase.evaluate('random', state([1,99]), client, 2)['passed'])

    def test_journal_fsync_and_fault_cutoff(self):
        with tempfile.TemporaryDirectory() as td:
            journal = phase.Journal(td)
            try:
                with patch.object(phase.os, 'fsync') as sync, patch.object(
                        phase.time, 'monotonic', side_effect=[1.0, 2.0, 3.0, 4.0, 5.0]):
                    journal.record('attempt', 1)
                    cutoff = phase.time.monotonic()
                    journal.record('ack', 1)
                    self.assertEqual(sync.call_count, 2)
                self.assertEqual(journal.snapshot(cutoff)['ack'], [])
                self.assertEqual(journal.snapshot()['ack'], [1])
            finally:
                journal.close()
            events = [json.loads(line) for line in (Path(td)/'client-events.jsonl').read_text().splitlines()]
            self.assertEqual([e['kind'] for e in events], ['attempt','ack'])

    def test_psql_only_explicit_ack_marker_records_ack(self):
        with tempfile.TemporaryDirectory() as td:
            journal = phase.Journal(td)
            client = phase.Psql.__new__(phase.Psql)
            client.process = SimpleNamespace(stdout=io.StringIO('COMMIT\nERROR: failed\n'))
            client.lines, client.tail = queue.Queue(), []
            client.log, client.journal, client.reader_error = io.StringIO(), journal, None
            client._read()
            self.assertEqual(journal.snapshot()['ack'], [])
            client.process.stdout = io.StringIO('ACK|7\n')
            client._read()
            self.assertEqual(journal.snapshot()['ack'], [7])
            journal.close()

    def test_three_controlled_phases_orchestration_and_resource_shutdown(self):
        args = SimpleNamespace(container='fixture', transactions=2, timeout=10, random_min=.05, random_max=.06)
        for name in ('before-commit','during-commit','after-commit'):
            with self.subTest(phase=name), tempfile.TemporaryDirectory() as td:
                labs = []
                def lab_factory(*args):
                    lab=FakeLab(*args)
                    labs.append(lab)
                    return lab
                with patch.object(phase.recovery,'Lab',side_effect=lab_factory), patch.object(phase,'Psql',FakePsql), patch.object(phase,'observe',side_effect=fake_observation):
                    result=phase.run_case(args,name,Path(td)/name,123)
                self.assertTrue(result['passed'])
                self.assertEqual(result['target_present_after_recovery'],name=='after-commit')
                self.assertIn(('kill','--signal=KILL','fixture'),labs[0].commands)
                self.assertTrue(all(c.closed for c in labs[0].clients))
                if name=='during-commit':
                    self.assertEqual(result['unknown_commit_outcomes'],[{'seq':3,'present_after_recovery':False}])

    def test_random_timer_seed_and_orchestration(self):
        args = SimpleNamespace(container='fixture', transactions=2, timeout=10, random_min=.05, random_max=.06)
        with tempfile.TemporaryDirectory() as td:
            with patch.object(phase.recovery,'Lab',FakeLab), patch.object(phase,'Psql',FakePsql), contextlib.redirect_stdout(io.StringIO()):
                result=phase.run_case(args,'random',Path(td)/'random',123)
            self.assertTrue(result['passed'])
            self.assertEqual(result['random_delay_seconds'],phase.random.Random(123).uniform(.05,.06))
            self.assertEqual(result['rpo_confirmed_lost_transactions'],0)
            self.assertTrue((Path(td)/'random/client-state-at-fault.json').exists())

    def test_partial_suite_cannot_be_reported_as_passed(self):
        result={'phase':'before-commit','passed':True,'rto_seconds':1.25,'rpo_confirmed_lost_transactions':0}
        summary=phase.summarize_suite([result],phase.PHASES,1)
        self.assertFalse(summary['passed'])
        self.assertFalse(summary['complete'])
        self.assertEqual(summary['completed_runs'],1)
        complete=phase.summarize_suite([{**result,'phase':p} for p in phase.PHASES],phase.PHASES,1)
        self.assertTrue(complete['passed'])
        self.assertEqual(complete['phase_statistics']['before-commit']['rto_seconds']['median'],1.25)


if __name__=='__main__':
    unittest.main()
