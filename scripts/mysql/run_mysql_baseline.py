"""Run a new official MySQL baseline campaign using the verified supplied runtime.

Resets only benchbase's three SmallBank tables from the pinned MySQL dump before
every run, verifies the full seed, then executes exactly one 60-second workload.
No PostgreSQL operations or MySQL source/config edits. Default prints plan only.
"""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import csv
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import statistics
import subprocess
import time
import xml.etree.ElementTree as ET

from scripts.common import check_benchbase_pair as pair
from scripts.postgres import matched_protocol as protocol
from scripts.mysql import mysql_peer_runtime as peer
from scripts.common.premeasurement_check import ROOT, SEED_PATH, SEED_SHA256, seed_check, config_check
from scripts.postgres import smallbank_seed
from scripts.common import verify_common_seed_pair as verify


def utc():
    return datetime.now(timezone.utc).isoformat()


def save(path,value):
    path.write_text(json.dumps(value,indent=2)+'\n',encoding='utf-8')


def mysql_command(cli):
    return [cli,'exec','-i','mysql-db','sh','-c',
            'export MYSQL_PWD=$MYSQL_ROOT_PASSWORD; exec mysql -uroot --binary-mode --batch --raw --skip-column-names']


def redact(text,secrets):
    for secret in sorted((v for v in secrets if v),key=len,reverse=True):
        variants={secret,json.dumps(secret,ensure_ascii=True)[1:-1],json.dumps(secret,ensure_ascii=False)[1:-1],html.escape(secret),html.escape(secret,quote=False)}
        for variant in sorted(variants,key=len,reverse=True):
            text=text.replace(variant,'REDACTED')
    return text


def sql(cli,query):
    result=subprocess.run(mysql_command(cli),input=query.encode(),capture_output=True,timeout=60)
    if result.returncode:
        raise ValueError('MySQL control query failed; no workload started')
    return result.stdout.decode('utf-8').strip()


def check_reset_scope(cli):
    names=sql(cli,"SELECT TABLE_NAME FROM information_schema.tables WHERE TABLE_SCHEMA='benchbase' ORDER BY TABLE_NAME;").splitlines()
    if names!=['accounts','checking','savings']:
        raise ValueError('Reset requires exactly accounts/checking/savings in benchbase; refusing to alter unexpected tables')
    if sql(cli,"SELECT COUNT(*) FROM information_schema.processlist WHERE DB='benchbase' AND ID<>CONNECTION_ID();")!='0':
        raise ValueError('Close other benchbase clients/workloads before reset')
    dependencies=sql(cli,"SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE WHERE REFERENCED_TABLE_SCHEMA='benchbase' AND REFERENCED_TABLE_NAME IN ('accounts','checking','savings') AND (TABLE_SCHEMA<>'benchbase' OR TABLE_NAME NOT IN ('accounts','checking','savings'));")
    if dependencies!='0':
        raise ValueError('External FK dependency on SmallBank; reset refused')


def reset_and_verify(cli,expected,directory,secrets):
    if not seed_check(SEED_PATH)['passed']:
        raise ValueError('Seed source checksum changed; reset refused')
    check_reset_scope(cli)
    started=utc()
    with SEED_PATH.open('rb') as source:
        result=subprocess.run(mysql_command(cli),stdin=source,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=1800)
    (directory/'reset.log').write_text(redact(result.stdout.decode('utf-8',errors='replace'),secrets),encoding='utf-8')
    if result.returncode:
        raise ValueError('Seed reset failed and may be partial; stop campaign and inspect reset.log, do not auto-retry')
    exported=directory/'seed-verification.tsv'
    with exported.open('wb') as output:
        checked=subprocess.run(mysql_command(cli),input=verify.mysql_sql().encode(),stdout=output,stderr=subprocess.PIPE,timeout=900)
    if checked.returncode:
        raise ValueError('Full seed verification query failed; workload not started')
    verification=verify.parse_export(exported,expected)
    save(directory/'seed-verification.json',{'reset_started_at':started,'verified_at':utc(),
         'source_sha256':SEED_SHA256,**verification,'measurement_time_includes_reset':False})
    return verification


def load_runtime():
    reports=sorted((ROOT/'results/raw/postgres-aligned/mysql-runtime-check').glob('*/result.json'),
                   key=lambda p:p.stat().st_mtime,reverse=True)
    for path in reports:
        report=json.loads(path.read_text(encoding='utf-8'))
        if report.get('passed'):
            return report
    raise ValueError('No successful MySQL runtime setup report found')


def summary_metrics(summary):
    if summary.get('DBMS Type')!='MYSQL' or summary.get('Measured Requests',0)<=0:
        raise ValueError('Invalid or empty MySQL summary')
    latency=summary['Latency Distribution']
    return {'measured_requests':summary['Measured Requests'],
            'throughput_req_s':summary['Throughput (requests/second)'],
            'goodput_req_s':summary.get('Goodput (requests/second)'),
            'mean_latency_ms':latency['Average Latency (microseconds)']/1000,
            'p95_latency_ms':latency['95th Percentile Latency (microseconds)']/1000,
            'p99_latency_ms':latency['99th Percentile Latency (microseconds)']/1000}


def export_rows(directory,rows):
    save(directory/'measurements.json',rows)
    fields=['trial','passed','measured_requests','throughput_req_s','goodput_req_s',
            'mean_latency_ms','p95_latency_ms','p99_latency_ms','started_at','completed_at']
    with (directory/'measurements.csv').open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def execute(args):
    runtime=load_runtime()
    distribution=Path(runtime['distribution'])
    build=peer.inspect_supplied(distribution)
    java=pair.java_info(runtime['java']['executable'])
    if java['major']<build['minimum_java_major']:
        raise ValueError('Java cannot run supplied MySQL distribution')
    config=Path(runtime['private_config'])
    if not config_check(config)['passed']:
        raise ValueError('Private configuration differs from agreed 60s baseline protocol')
    root=ET.parse(config).getroot()
    url=root.findtext('url')
    if url!='jdbc:mysql://127.0.0.1:3307/benchbase?rewriteBatchedStatements=true&allowPublicKeyRetrieval=true&sslMode=DISABLED':
        raise ValueError('Private configuration must use designated local MySQL endpoint')
    secret=root.findtext('password') or ''
    cli=smallbank_seed.docker_command()[0]
    expected=smallbank_seed.validate_package(SEED_PATH,smallbank_seed.CSV_DIR,smallbank_seed.PACKAGE)
    check_reset_scope(cli)
    out=protocol.output_directory(None,'mysql-baseline-official')
    metadata={'classification':'official_mysql_baseline','started_at':utc(),'planned_runs':args.runs,
              'seconds_per_run':60,'warmup_seconds':0,'cooldown_seconds':args.cooldown,
              'source_sha256':SEED_SHA256,'java':java,'build':build,
              'benchbase_verification':'confirmed_by_user; original embedded dirty metadata preserved',
              'runtime_report':runtime['output'],'dataset_policy':'Reset and full canonical hash verification before every trial',
              'old_or_smoke_results_included':False,'postgres_workload_executed':False}
    save(out/'run.json',metadata)
    safe=ET.parse(config)
    safe.getroot().find('password').text='REDACTED'
    safe.write(out/'config.redacted.xml',encoding='utf-8',xml_declaration=True)
    rows=[]
    try:
        for trial in range(1,args.runs+1):
            directory=out/f'trial-{trial:02d}'
            directory.mkdir()
            print(f'Trial {trial}/{args.runs}: resetting and verifying exact common seed...',flush=True)
            reset_and_verify(cli,expected,directory,(secret,))
            measured=directory/'measured'
            measured.mkdir()
            started=utc()
            print(f'Trial {trial}/{args.runs}: measuring MySQL for 60s (no extra warm-up)...',flush=True)
            result=None
            try:
                result=subprocess.run([java['executable'],'-jar','benchbase.jar','-b','smallbank',
                    '-c',str(config),'--execute=true','-d',str(measured)],cwd=distribution,
                    capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=240)
                (directory/'console.log').write_text(redact(result.stdout+result.stderr,(secret,)),encoding='utf-8')
            finally:
                for path in measured.rglob('*'):
                    if path.is_file() and path.suffix in ('.xml','.json','.log'):
                        path.write_text(redact(path.read_text(encoding='utf-8',errors='replace'),(secret,)),encoding='utf-8')
            if result.returncode:
                raise ValueError(f'Trial {trial} failed; inspect console.log. No further reset/workload attempted.')
            summaries=list(measured.glob('*.summary.json'))
            if len(summaries)!=1:
                raise ValueError('Expected one measured summary per trial')
            metrics=summary_metrics(json.loads(summaries[0].read_text(encoding='utf-8')))
            # Post-workload balances legitimately differ; check structure without requiring seed hashes.
            checked=sql(cli,"SELECT JSON_OBJECT('accounts',(SELECT COUNT(*) FROM benchbase.accounts),'checking',(SELECT COUNT(*) FROM benchbase.checking),'savings',(SELECT COUNT(*) FROM benchbase.savings),'orphans',(SELECT COUNT(*) FROM benchbase.checking c LEFT JOIN benchbase.accounts a USING(custid) WHERE a.custid IS NULL)+(SELECT COUNT(*) FROM benchbase.savings s LEFT JOIN benchbase.accounts a USING(custid) WHERE a.custid IS NULL));")
            integrity=json.loads(checked)
            if any(integrity[t]!=1000000 for t in ('accounts','checking','savings')) or integrity['orphans']!=0:
                raise ValueError('Post-trial structural integrity check failed')
            save(directory/'integrity-after.json',integrity)
            row={'trial':trial,'passed':True,'started_at':started,'completed_at':utc(),**metrics}
            rows.append(row)
            export_rows(out,rows)
            print(f"Trial {trial}/{args.runs}: PASS; throughput={metrics['throughput_req_s']:.3f} req/s",flush=True)
            if trial<args.runs:
                time.sleep(args.cooldown)
        aggregate={}
        for key in ('throughput_req_s','mean_latency_ms','p95_latency_ms','p99_latency_ms'):
            values=[r[key] for r in rows]
            aggregate[key]={'median':statistics.median(values),'min':min(values),'max':max(values),
                            'sample_stddev':statistics.stdev(values) if len(values)>1 else None}
        final={'passed':True,'classification':'official_mysql_baseline','completed_runs':len(rows),
               'statistics':aggregate,'output':str(out),'completed_at':utc()}
    except Exception as error:
        final={'passed':False,'classification':'official_mysql_baseline','completed_runs':len(rows),
               'error':redact(str(error),(secret,)),'output':str(out),'completed_at':utc()}
    save(out/'result.json',final)
    return final


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--runs',type=int,default=protocol.TRIALS)
    parser.add_argument('--cooldown',type=float,default=5)
    args=parser.parse_args()
    if not 1<=args.runs<=20 or args.cooldown<0:
        parser.error('runs must be 1..20; cooldown must be nonnegative')
    if not args.execute:
        print(json.dumps({'execute':False,'runs':args.runs,'seconds_per_run':60,'warmup_seconds':0,
                          'reset_and_verify_each_trial':True,'cooldown_seconds':args.cooldown}))
        return 0
    try:
        result=execute(args)
    except (OSError,ValueError,KeyError,subprocess.TimeoutExpired) as error:
        result={'passed':False,'error':str(error)}
    print(json.dumps(result,indent=2))
    return 0 if result['passed'] else 2


if __name__=='__main__':
    raise SystemExit(main())
