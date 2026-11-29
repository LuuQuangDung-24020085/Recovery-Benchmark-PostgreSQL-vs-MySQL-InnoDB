"""Offline orchestration tests; no actual crash, workload or database is used."""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import contextlib
import copy
import io
import json
import queue
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
from scripts.postgres import matched_protocol as protocol
from scripts.postgres import matched_recovery as matched
from scripts.postgres import run_matched_trials as suite


def snapshot(changed=False, missing=False):
    return {'accounts': {'rows': 1000000, 'null_custid': 0, 'null_name': 0, 'md5_ordered_chunks': 'accounts'},
            'checking': {'rows': 999000 if missing else 1000000, 'null_custid': 0, 'null_balance': 0, 'md5_ordered_chunks': 'new' if changed else 'old'},
            'savings': {'rows': 1000000, 'null_custid': 0, 'null_balance': 0, 'md5_ordered_chunks': 'savings'},
            'orphan_checking': 0, 'orphan_savings': 0}


class FakePitrLab:
    def __init__(self, out, corrupt=False):
        self.out = Path(out)
        self.container, self.archive_volume, self.image = 'isolated-source', 'isolated-wal', 'sha256:pg17'
        self.uid = self.gid = '999'
        self.user, self.database = 'bench', 'benchbase'
        self.args = SimpleNamespace(timeout=30, backup_timeout=30)
        self.commands, self.queries, self.changed, self.deleted = [], [], False, False
        self.corrupt = corrupt

    def preflight(self):
        return {}

    def backup(self, path):
        self.commands.append(('backup',))
        return {'path': '/verified/base'}

    def smallbank(self, container=None):
        if container:
            self.commands.append(('verify_restored',))
            return snapshot(changed=not self.corrupt)
        return snapshot(self.changed, self.deleted)

    def archive_marker(self, name):
        self.commands.append(('archive', name))
        return {'name': name}

    def sql(self, query, container=None, **kwargs):
        self.queries.append(query)
        if 'SELECT count(*) FROM pg_stat_activity' in query:
            return '0'
        if 'DELETE FROM public.checking' in query:
            self.deleted = True
            return '1000'
        if 'UPDATE public.checking' in query:
            self.changed = True
            return ''
        if 'pg_is_in_recovery' in query:
            return 'f'
        raise AssertionError('Unexpected SQL: ' + query)

    def docker(self, *args, **kwargs):
        self.commands.append(args)
        return ''


class MatchedTests(unittest.TestCase):
    def test_reset_does_not_start_any_workload_if_seed_reset_fails(self):
        with patch.object(protocol.smallbank_seed, 'execute', return_value={'passed': False}) as reset:
            with self.assertRaises(RuntimeError):
                protocol.reset_trial('dbms-postgres','benchbase')
            self.assertEqual(reset.call_count, 1)
        with self.assertRaises(ValueError):
            protocol.reset_trial('other-container','benchbase')

    def test_crash_order_and_rto_readiness_exclude_client_cleanup(self):
        events = []
        class Lab:
            container = 'dbms-postgres'
            args = SimpleNamespace(timeout=30)
            def docker(self,*args):
                events.append(args[0])
                return '137' if args[0]=='inspect' else ''
            def sql(self,*args,**kwargs):
                events.append('SELECT 1')
                return '1'
        result = protocol.recover_crash(Lab())
        self.assertEqual(events, ['kill','inspect','start','SELECT 1'])
        self.assertEqual(result['exit_code'],137)
        self.assertIn('client handling and integrity excluded',result['rto_definition'])

    def test_wrong_crash_exit_never_passes(self):
        class Lab:
            container = 'dbms-postgres'
            args = SimpleNamespace(timeout=30)
            def docker(self,*args):
                return '0'
            def sql(self,*args,**kwargs):
                return '1'
        with self.assertRaisesRegex(RuntimeError,'137'):
            protocol.recover_crash(Lab())

    def test_observed_commit_has_no_advisory_gate_requirement(self):
        self.assertTrue(matched.observed_commit({'state':'active','query':'COMMIT;'}))
        self.assertTrue(matched.observed_commit({'state':'active','query':'COMMIT'}))
        self.assertFalse(matched.observed_commit({'state':'idle','query':'COMMIT;'}))
        self.assertFalse(matched.observed_commit({'state':'active','query':'UPDATE checking ...'}))

    def test_controlled_outcome_rejects_partial_and_wrong_transfer(self):
        self.assertEqual(matched.controlled_outcome([[1,1000],[2,1000]]),'ROLLED_BACK')
        self.assertEqual(matched.controlled_outcome([[1,900],[2,1100]]),'COMMITTED')
        for rows in ([[1,900],[2,1000]], [[1,999],[2,1001]], []):
            self.assertEqual(matched.controlled_outcome(rows),'INCONSISTENT')

    def test_suite_offsets_defaults_and_routing(self):
        rows = suite.plan(['baseline','cr04','pitr01'],2,[60,240])
        self.assertEqual(len(rows),6)
        self.assertEqual([r['offset'] for r in rows if r['scenario']=='cr04'],[60,240])
        args = SimpleNamespace(pg_dist=Path('/dist/pg'),java_bin='/jdk23/bin/java')
        baseline = suite.command_for(rows[0],args,Path('/out'))
        self.assertEqual(baseline[baseline.index('--runs')+1],'1')
        self.assertEqual(baseline[baseline.index('--warmup-seconds')+1],'0')
        for invalid in ([59,240],[60],[60,241]):
            with self.assertRaises(ValueError):
                suite.plan(['cr04'],2,invalid)
        self.assertNotIn('commit_phase_crash.py',' '.join(suite.command_for(rows[-1],args,Path('/out'))))

    def test_plan_never_calls_preflight_or_subprocess(self):
        with patch.object(suite,'preflight') as preflight, patch.object(suite.subprocess,'run') as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(suite.main(['--scenarios','cr01','--trials','1']),0)
        preflight.assert_not_called()
        run.assert_not_called()

    def test_failed_pair_preflight_prevents_outputs_reset_and_workload(self):
        with patch.object(suite,'preflight',side_effect=ValueError('missing peer distribution')), patch.object(protocol,'output_directory') as output, patch.object(suite.subprocess,'run') as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(suite.main(['--execute','--scenarios','baseline','--trials','1']),2)
        output.assert_not_called()
        run.assert_not_called()

    def test_missed_commit_window_never_injects_crash(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            out=Path(directory)
            lab=Mock(container='dbms-postgres')
            lab.sql.return_value='100000'
            writer=Mock()
            writer.tail=['COMMIT_ACK']
            observer=Mock()
            args=SimpleNamespace(scenario='cr02',timeout=30)
            with patch.object(protocol,'reset_trial'), patch.object(matched,'Psql',side_effect=[writer,observer]), patch.object(protocol,'recover_crash') as crash:
                with self.assertRaisesRegex(RuntimeError,'MISSED_WINDOW'):
                    matched.run_controlled(args,out,lab)
            crash.assert_not_called()
            writer.close.assert_called_once()
            observer.close.assert_called_once()

    def test_preconnected_observer_returns_fresh_json_without_docker_startup(self):
        from unittest.mock import Mock
        observer=Mock()
        observer.lines=queue.Queue()
        observer.lines.put('COMMIT_OBSERVE|'+json.dumps({'state':'active','query':'COMMIT;'}))
        with patch.object(matched.subprocess,'run') as run:
            observed=matched.observe_preconnected(observer,'writer_test',1)
        self.assertTrue(matched.observed_commit(observed))
        observer.send.assert_called_once()
        self.assertIn('pg_stat_activity',observer.send.call_args.args[0])
        run.assert_not_called()

    def test_disconnected_observer_cannot_confirm_commit(self):
        from unittest.mock import Mock
        observer=Mock()
        observer.lines=queue.Queue()
        observer.lines.put(None)
        with self.assertRaisesRegex(RuntimeError,'MISSED_WINDOW'):
            matched.observe_preconnected(observer,'writer_test',1)

    def test_pitr01_exact_three_business_transactions(self):
        with tempfile.TemporaryDirectory() as directory:
            lab = FakePitrLab(directory)
            matched.pitr01_transactions(lab,{'checking':'balance','savings':'bal'})
            sql = lab.queries[0]
            self.assertEqual(sql.count('COMMIT;'),3)
            self.assertIn('balance=balance-100 WHERE custid=0',sql)
            self.assertIn('balance=balance+75 WHERE custid=1',sql)
            self.assertIn('bal=bal+250 WHERE custid=0',sql)
            self.assertNotIn('journal',sql)

    def test_pitr_restore_validates_full_state_and_preserves_resources(self):
        for corrupt in (False,True):
            with self.subTest(corrupt=corrupt), tempfile.TemporaryDirectory() as directory:
                out = Path(directory)
                lab = FakePitrLab(out,corrupt)
                main_lab = FakePitrLab(out)
                main_lab.container = 'dbms-postgres'
                args = SimpleNamespace(scenario='pitr01')
                with patch.object(matched.smallbank_seed,'validate_package'), patch.object(matched,'create_source',return_value=lab), patch.object(matched,'balance_columns',return_value={'checking':'bal','savings':'bal'}), patch.object(matched,'copy_base') as copier, patch.object(protocol,'wait_select_one',return_value={}):
                    result = matched.run_pitr(args,out,main_lab)
                self.assertEqual(result['passed'],not corrupt)
                self.assertEqual(result['deleted_rows'],1000)
                self.assertEqual(result['controlled_business_transactions'],3)
                self.assertGreaterEqual(result['pitr_recovery_ms'],result['verification_ms'])
                self.assertIn(('verify_restored',),lab.commands)
                self.assertTrue(copier.called)
                run = next(c for c in lab.commands if c[:2]==('run','-d'))
                self.assertNotIn('--cpus',run)
                self.assertNotIn('--memory',run)
                self.assertIn('--network',run)
                self.assertIn('none',run)
                for command in lab.commands:
                    self.assertNotIn('rm',command)
                self.assertFalse(any('.journal' in sql for sql in lab.queries))

    def test_main_endpoint_rejects_wrong_port_database_and_credentials(self):
        protocol.validate_main_endpoint('jdbc:postgresql://localhost:5434/benchbase')
        for url in ('jdbc:postgresql://localhost:5432/benchbase','jdbc:postgresql://localhost:5434/other',
                    'jdbc:postgresql://user:secret@localhost:5434/benchbase','jdbc:postgresql://remote:5434/benchbase'):
            with self.assertRaises(ValueError):
                protocol.validate_main_endpoint(url)

    def test_isolated_source_only_publishes_loopback_and_loads_into_new_container(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            out=Path(directory)
            package=out/'package'
            package.mkdir()
            (package/'postgres_seed.sql').write_text('-- offline fixture')
            main=Mock(container='dbms-postgres',user='bench',database='benchbase',image='sha256:pg17',docker_cli='docker')
            main.docker.return_value='-- fixture schema'
            isolated=Mock()
            isolated.user='bench'
            args=SimpleNamespace(scenario='pitr02',timeout=30,backup_timeout=30)
            with patch.object(matched.recovery,'Lab',return_value=isolated), patch.object(protocol,'wait_select_one'), patch.object(matched.smallbank_seed,'PACKAGE',package), patch.object(matched.subprocess,'run',return_value=SimpleNamespace(returncode=0)) as run:
                matched.create_source(main,args,out,'testtoken')
            commands=[call.args for call in main.docker.call_args_list]
            start=next(c for c in commands if c[:2]==('run','-d'))
            self.assertIn('127.0.0.1::5432',start)
            self.assertNotIn('--cpus',start)
            self.assertNotIn('--memory',start)
            self.assertIn('POSTGRES_HOST_AUTH_METHOD=trust',start)
            self.assertNotIn('POSTGRES_PASSWORD', ' '.join(start))
            self.assertEqual(run.call_args.args[0][3],'pg-common-source-testtoken')
            isolated.preflight.assert_called_once()


if __name__ == '__main__':
    unittest.main()
