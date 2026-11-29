import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('verify_common_seed_pair',ROOT/'scripts/common/verify_common_seed_pair.py')
pair=importlib.util.module_from_spec(spec)
spec.loader.exec_module(pair)


class PairDataTests(unittest.TestCase):
    def fixture(self):
        metrics={key:0 for key in ('accounts_nulls','checking_nulls','savings_nulls','orphan_checking','orphan_savings','checking_fractional','savings_fractional')}
        metrics['innodb_tables']=3
        content='SEED_METRICS|'+json.dumps(metrics)+'\n'
        expected={}
        for table,value in (('accounts','0'*64),('checking','10'),('savings','20')):
            row='0\t'+value+'\n'
            content+='SEED_TABLE|'+table+'\n'+row
            expected[table]={'rows':1,'canonical_sha256':hashlib.sha256(row.encode()).hexdigest()}
            if table!='accounts':
                expected[table]['balance_sum']=int(value)
        return content+'SEED_END\n',expected

    def parse(self,content,expected):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'export.tsv'
            path.write_bytes(content.encode())
            return pair.parse_export(path,expected)

    def test_complete_exact_data_passes(self):
        content,expected=self.fixture()
        self.assertTrue(self.parse(content,expected)['passed'])

    def test_changed_name_or_balance_is_detected(self):
        content,expected=self.fixture()
        for changed in (content.replace('0'*64,'1'+'0'*63),content.replace('0\t10\n','0\t11\n')):
            with self.assertRaises(ValueError):
                self.parse(changed,expected)

    def test_fractional_or_orphan_check_blocks_normalized_hash(self):
        content,expected=self.fixture()
        for key in ('checking_fractional','orphan_checking'):
            with self.assertRaisesRegex(ValueError,'check failed'):
                self.parse(content.replace('"'+key+'": 0','"'+key+'": 1'),expected)

    def test_truncated_export_is_rejected(self):
        content,expected=self.fixture()
        with self.assertRaisesRegex(ValueError,'Incomplete'):
            self.parse(content.replace('SEED_END\n',''),expected)

    def test_sql_is_read_only_and_one_snapshot(self):
        sql=pair.mysql_sql()
        self.assertIn('WITH CONSISTENT SNAPSHOT, READ ONLY',sql)
        self.assertEqual(sql.count('START TRANSACTION'),1)
        for word in ('INSERT ','UPDATE ','DELETE ','TRUNCATE ','ALTER ','DROP '):
            self.assertNotIn(word,sql)


if __name__=='__main__':
    unittest.main()
