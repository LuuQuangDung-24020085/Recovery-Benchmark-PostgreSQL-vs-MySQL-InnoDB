"""Offline checks of official baseline guards and metric parsing; no DB access."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('run_mysql_baseline',ROOT/'scripts/mysql/run_mysql_baseline.py')
runner=importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class BaselineTests(unittest.TestCase):
    def test_default_is_plan_only(self):
        with patch.object(sys,'argv',['runner']),patch.object(runner,'execute') as execute,contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(runner.main(),0)
        execute.assert_not_called()
        self.assertFalse(json.loads(output.getvalue())['execute'])

    def test_extra_table_blocks_reset(self):
        with patch.object(runner,'sql',return_value='accounts\nchecking\nextra\nsavings'):
            with self.assertRaisesRegex(ValueError,'exactly'):
                runner.check_reset_scope('docker')

    def test_connected_client_or_foreign_dependency_blocks_reset(self):
        for replies in (['accounts\nchecking\nsavings','1'],['accounts\nchecking\nsavings','0','1']):
            with self.subTest(replies=replies),patch.object(runner,'sql',side_effect=replies):
                with self.assertRaises(ValueError):
                    runner.check_reset_scope('docker')

    def test_bad_hash_prevents_any_database_command(self):
        with patch.object(runner,'seed_check',return_value={'passed':False}),patch.object(runner,'check_reset_scope') as scope,patch.object(runner.subprocess,'run') as run:
            with self.assertRaisesRegex(ValueError,'checksum'):
                runner.reset_and_verify('docker',{},Path('/unused'),())
        scope.assert_not_called()
        run.assert_not_called()

    def test_failed_reset_never_reaches_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            source=base/'seed.sql'
            source.write_text('-- fixture')
            with patch.object(runner,'SEED_PATH',source),patch.object(runner,'seed_check',return_value={'passed':True}),patch.object(runner,'check_reset_scope'),patch.object(runner.subprocess,'run',return_value=SimpleNamespace(returncode=1,stdout=b'error')) as run,patch.object(runner.verify,'parse_export') as verify:
                with self.assertRaisesRegex(ValueError,'partial'):
                    runner.reset_and_verify('docker',{},base,())
            self.assertEqual(run.call_count,1)
            verify.assert_not_called()

    def test_summary_metrics_and_units(self):
        summary={'DBMS Type':'MYSQL','Measured Requests':6001,'Throughput (requests/second)':100,
                 'Latency Distribution':{'Average Latency (microseconds)':1200,'95th Percentile Latency (microseconds)':2000,'99th Percentile Latency (microseconds)':3000}}
        actual=runner.summary_metrics(summary)
        self.assertEqual(actual['mean_latency_ms'],1.2)
        self.assertEqual(actual['p95_latency_ms'],2)
        self.assertIsNone(actual['goodput_req_s'])
        summary['Measured Requests']=0
        with self.assertRaises(ValueError):
            runner.summary_metrics(summary)

    def test_secret_redaction_covers_xml_and_json_encodings(self):
        secret='p<&"ss'
        text=' '.join((secret,runner.html.escape(secret),json.dumps(secret)[1:-1]))
        redacted=runner.redact(text,(secret,))
        self.assertEqual(redacted,'REDACTED REDACTED REDACTED')


if __name__=='__main__':
    unittest.main()
