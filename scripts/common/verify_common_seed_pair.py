"""Read-only data comparison: mysql-db and dbms-postgres against the pinned seed.

Streams all MySQL rows from one consistent read-only snapshot; does not import,
reset, build or run BenchBase. PostgreSQL verification takes temporary SHARE locks.
"""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess

from scripts.postgres import matched_protocol
from scripts.postgres import smallbank_seed as seed


def mysql_sql():
    checks = {
        'accounts_nulls': 'SELECT count(*) FROM benchbase.accounts WHERE custid IS NULL OR name IS NULL',
        'checking_nulls': 'SELECT count(*) FROM benchbase.checking WHERE custid IS NULL OR bal IS NULL',
        'savings_nulls': 'SELECT count(*) FROM benchbase.savings WHERE custid IS NULL OR bal IS NULL',
        'orphan_checking': 'SELECT count(*) FROM benchbase.checking c LEFT JOIN benchbase.accounts a USING(custid) WHERE a.custid IS NULL',
        'orphan_savings': 'SELECT count(*) FROM benchbase.savings s LEFT JOIN benchbase.accounts a USING(custid) WHERE a.custid IS NULL',
        'checking_fractional': 'SELECT count(*) FROM benchbase.checking WHERE bal <> CAST(bal AS SIGNED)',
        'savings_fractional': 'SELECT count(*) FROM benchbase.savings WHERE bal <> CAST(bal AS SIGNED)',
        'innodb_tables': "SELECT count(*) FROM information_schema.tables WHERE table_schema='benchbase' AND table_name IN ('accounts','checking','savings') AND engine='InnoDB'",
    }
    fields = ','.join("'" + key + "',(" + query + ')' for key,query in checks.items())
    statements = ['SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ;',
                  'START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;',
                  "SELECT CONCAT('SEED_METRICS|',JSON_OBJECT(" + fields + '));']
    for table in seed.TABLES:
        value = 'name' if table == 'accounts' else 'CAST(bal AS SIGNED)'
        statements += ["SELECT 'SEED_TABLE|" + table + "';",
                       f'SELECT CONCAT(custid,CHAR(9),{value}) FROM benchbase.{table} ORDER BY custid;']
    return '\n'.join(statements + ['COMMIT;', "SELECT 'SEED_END';"]) + '\n'


def parse_export(path, expected):
    counts = dict.fromkeys(seed.TABLES,0)
    totals = {'checking':0,'savings':0}
    hashes = {t:hashlib.sha256() for t in seed.TABLES}
    seen, current, metrics, complete = [],None,None,False
    with Path(path).open('rb') as stream:
        for raw in stream:
            line = raw.replace(b'\r\n',b'\n')
            if complete:
                raise ValueError('Unexpected output after final MySQL marker')
            if line.startswith(b'SEED_METRICS|'):
                if metrics is not None or seen:
                    raise ValueError('Unexpected MySQL metrics position')
                metrics = json.loads(line.split(b'|',1)[1])
                if set(metrics) != {'accounts_nulls','checking_nulls','savings_nulls','orphan_checking',
                                    'orphan_savings','checking_fractional','savings_fractional','innodb_tables'}:
                    raise ValueError('Incomplete MySQL integrity metrics')
                if any(value != (3 if key=='innodb_tables' else 0) for key,value in metrics.items()):
                    raise ValueError('MySQL NULL/orphan/fractional/engine check failed: ' + str(metrics))
                continue
            if line.startswith(b'SEED_TABLE|'):
                current = line.split(b'|',1)[1].strip().decode('ascii')
                seen.append(current)
                if metrics is None or seen != list(seed.TABLES[:len(seen)]):
                    raise ValueError('Unexpected MySQL table order')
                continue
            if line == b'SEED_END\n':
                complete = True
                continue
            if current is None:
                raise ValueError('MySQL row before table marker')
            pattern = rb'(0|[1-9][0-9]*)\t([0-9]{64})\n' if current=='accounts' else rb'(0|[1-9][0-9]*)\t(-?(?:0|[1-9][0-9]*))\n'
            row = re.fullmatch(pattern,line)
            if row is None or int(row[1]) != counts[current]:
                raise ValueError('MySQL row format/key order differs: ' + current)
            hashes[current].update(line)
            counts[current] += 1
            if current != 'accounts':
                totals[current] += int(row[2])
    if not complete or seen != list(seed.TABLES):
        raise ValueError('Incomplete MySQL export')
    tables = {}
    for table in seed.TABLES:
        actual = {'rows':counts[table],'canonical_sha256':hashes[table].hexdigest()}
        if table != 'accounts':
            actual['balance_sum'] = totals[table]
        if any(value != expected[table][key] for key,value in actual.items()):
            raise ValueError('MySQL full data differs from pinned seed: ' + table)
        tables[table] = actual
    return {'passed':True,'integrity':metrics,'tables':tables}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    out = None
    try:
        expected = seed.validate_package(seed.SEED_PATH,seed.CSV_DIR,seed.PACKAGE)
        cli = seed.docker_command()[0]
        out = matched_protocol.output_directory(None,'seed-pair-verification')
        command = [cli,'exec','-i','mysql-db','sh','-c',
                   'export MYSQL_PWD=$MYSQL_ROOT_PASSWORD; exec mysql -uroot --batch --raw --quick --skip-column-names']
        exported = out/'mysql-canonical.tsv'
        with exported.open('wb') as data,(out/'mysql-stderr.log').open('wb') as errors:
            completed = subprocess.run(command,input=mysql_sql().encode('utf-8'),stdout=data,stderr=errors,timeout=900)
        if completed.returncode:
            raise ValueError('MySQL read-only export failed; inspect mysql-stderr.log')
        mysql = parse_export(exported,expected)
        postgres = seed.execute('verify',seed.SEED_PATH,seed.CSV_DIR,seed.PACKAGE)
        result = {'passed':bool(postgres['passed']),'mysql':mysql,'postgres':postgres,
                  'source_sha256':seed.SEED_SHA256,'benchmark_executed':False,'data_modified':False,
                  'comparison_scope':'Sequential snapshots matched to immutable common seed; keep both workloads stopped',
                  'output':str(out),'completed_at':datetime.now(timezone.utc).isoformat()}
    except (OSError,ValueError,KeyError,subprocess.TimeoutExpired) as error:
        result = {'passed':False,'error':str(error),'benchmark_executed':False,'data_modified':False}
    if out is not None:
        (out/'result.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,indent=2))
    return 0 if result['passed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
