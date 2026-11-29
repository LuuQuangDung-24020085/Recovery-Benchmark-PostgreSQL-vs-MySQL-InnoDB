#!/usr/bin/env bash
# Sequential orchestrator; keeps previously pilot-tested child scripts unchanged.
set -Eeuo pipefail
exec python3 - "$@" <<'PY'
import argparse, csv, datetime as dt, fcntl, json, os, pathlib, random, re
import secrets, shutil, signal, statistics, subprocess, sys, time

SCRIPTS = {
    'cr01':'crash/cr01_before_commit.sh',
    'cr02':'crash/cr02_during_commit.sh',
    'cr03':'crash/cr03_after_commit.sh',
    'cr04':'crash/cr04_random_workload.sh',
    'pitr01':'pitr/pitr01_accidental_delete.sh',
    'pitr02':'pitr/pitr02_workload_delete.sh',
}
CRASHES = list(SCRIPTS)[:4]
PITRS = list(SCRIPTS)[4:]
DURABLE = ['1','ROW','FULL','1','1']
SQL = """SELECT @@global.log_bin,@@global.binlog_format,@@global.binlog_row_image,
@@global.sync_binlog,@@global.innodb_flush_log_at_trx_commit,
@@global.binlog_group_commit_sync_delay,@@global.binlog_group_commit_sync_no_delay_count;"""
FIELDS = """scenario trial planned_offset_s actual_offset_ms status child_exit_code result_dir log_file
mode fault_utc crash_exit_code ready rto_ms expected_outcome actual_outcome
integrity client_exit_code client_timeout client_outcome measured_requests throughput_req_s goodput_req_s
backup_ms binlog_collection_ms replay_payload_ms target_provision_ms restore_ms replay_ms
restore_replay_elapsed_ms backup_only_verification_ms verification_ms pitr_recovery_ms
incident_to_verified_ms deleted_rows valid_changes table_hashes check_table logged_write_commits
replay_bytes collected_binlog_bytes cleanup note""".split()
NUMERIC = """rto_ms actual_offset_ms measured_requests throughput_req_s goodput_req_s backup_ms
binlog_collection_ms replay_payload_ms target_provision_ms restore_ms replay_ms
restore_replay_elapsed_ms backup_only_verification_ms verification_ms pitr_recovery_ms
incident_to_verified_ms logged_write_commits replay_bytes collected_binlog_bytes""".split()
PITR_FIELDS = """backup_ms binlog_collection_ms replay_payload_ms target_provision_ms restore_ms replay_ms
restore_replay_elapsed_ms backup_only_verification_ms verification_ms pitr_recovery_ms
incident_to_verified_ms deleted_rows integrity valid_changes table_hashes check_table
logged_write_commits replay_bytes collected_binlog_bytes""".split()

def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()
def run(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw).stdout.strip()
def fail(msg):
    raise RuntimeError(msg)
def read_one(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        rows=list(csv.DictReader(f))
    if len(rows)!=1 or None in rows[0] or any(v is None for v in rows[0].values()):
        fail(f'Invalid one-row CSV: {path}')
    return rows[0]
def write_csv(path, fields, rows):
    tmp=path.with_suffix('.tmp')
    with tmp.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        writer.writerows({k:row.get(k,'') for k in fields} for row in rows)
    tmp.replace(path)
def readstr(path):
    return path.read_text(encoding='utf-8').strip() if path.is_file() else ''
def health():
    # The wrapper may inspect only the existing designated lab mysql-db.
    identity=run(['docker','inspect','--format','{{.Id}} {{.State.Running}}','mysql-db']).split()
    if len(identity)!=2 or identity[1]!='true':
        fail('mysql-db is not running. Stop and inspect the lab.')
    v=run(['docker','exec','mysql-db','sh','-c',
           'exec env MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -N -B --connect-timeout=2 -e "$1"',
           'mysql',SQL]).split()
    if len(v)!=7 or v[:5]!=DURABLE or v[5:]!=['0','0']:
        fail('mysql-db durability/group-commit settings differ from required baseline: '+str(v))
    return identity[0]
def metrics_from_result(row, path):
    sc=row['scenario']
    if sc in CRASHES:
        recovery=read_one(path/'recovery.csv')
        ver=read_one(path/'verification.csv')
        row.update({k:recovery.get(k,'') for k in ['fault_utc','ready','rto_ms']})
        row['crash_exit_code']=recovery.get('exit_code','')
        row['mode']=readstr(path/'mode.txt') or ('observed' if sc=='cr02' else '')
        row['expected_outcome']=ver.get('expected','')
        row['actual_outcome']=ver.get('actual','')
        row['integrity']=ver.get('result',ver.get('data_structure',''))
        if sc=='cr04':
            offset=read_one(path/'crash_offset.csv')
            row['actual_offset_ms']=offset.get('actual_ms','')
            if int(offset['planned_s'])!=int(row['planned_offset_s']):
                fail('CR04 recorded offset does not match plan')
            row['client_exit_code']=ver.get('client_exit_code','')
            row['client_timeout']=ver.get('client_timeout','')
            row['client_outcome']='EXIT_OK' if row['client_exit_code']=='0' and row['client_timeout']=='false' else 'CLIENT_DISRUPTED'
        elif sc=='cr02':
            row['client_exit_code']=readstr(path/'client_exit_code.txt')
            row['client_outcome']='UNKNOWN'
        else:
            row['client_exit_code']=readstr(path/'client_exit_code.txt')
        if recovery.get('scenario','').lower()!=sc or row['ready']!='true' or row['crash_exit_code']!='137' or not row['rto_ms']:
            fail('Missing evidence of SIGKILL and SQL readiness')
        if row['integrity']!='PASS':
            fail('Crash verification not PASS')
        if sc=='cr01' and row['actual_outcome']!='ROLLED_BACK':
            fail('CR01 probe was not rolled back')
        if sc=='cr03' and row['actual_outcome']!='COMMITTED':
            fail('CR03 probe was not committed')
        if sc=='cr02' and (row['mode']!='observed' or readstr(path/'crash_window.txt')!='OBSERVED_COMMIT_NOT_EXACT_INTERNAL_POINT'):
            fail('CR02 did not confirm observed COMMIT window')
    else:
        p=read_one(path/'pitr_result.csv')
        row.update({k:p.get(k,'') for k in PITR_FIELDS})
        if p.get('scenario','').lower()!=sc or p.get('result')!='PASS':
            fail('PITR result not PASS')
        if any(row[k]!='PASS' for k in ['integrity','valid_changes','table_hashes','check_table']) or row['deleted_rows']!='1000':
            fail('PITR verification is incomplete')
        if readstr(path/'script_exit_code.txt')!='0':
            fail('PITR child exit evidence not successful')
        # PITR01 has three controlled writes, but no measured Xid count in its original CSV.
        # Do NOT manufacture a measured count or incident RTO for PITR01.
    summary=path/'workload_summary.csv'
    if summary.is_file():
        w=read_one(summary)
        for k in ['measured_requests','throughput_req_s','goodput_req_s']:
            row[k]=w.get(k,'')
    elif sc=='cr04':
        j=list((path/'benchbase').glob('*.summary.json'))
        if len(j)==1:
            d=json.loads(j[0].read_text())
            for k,src in [('measured_requests','Measured Requests'),('throughput_req_s','Throughput (requests/second)'),('goodput_req_s','Goodput (requests/second)')]:
                row[k]=d.get(src,'')
    row['note']='RPO not measured in seconds; CR02 observed window only' if sc=='cr02' else 'RPO seconds not measured'
    return row

def summarize(batch, plan, rows):
    write_csv(batch/'trials.csv', FIELDS, rows)
    counts=[]
    out=[]
    for sc in SCRIPTS:
        scheduled=sum(p['scenario']==sc for p in plan)
        if not scheduled: continue
        tried=[r for r in rows if r['scenario']==sc]
        good=[r for r in tried if r['status']=='PASS']
        counts.append({'scenario':sc,'planned':scheduled,'attempted':len(tried),'pass':len(good),
                       'fail':len(tried)-len(good),'not_run':scheduled-len(tried)})
        for k in NUMERIC:
            values=[]
            for r in good:
                try:
                    x=float(r.get(k,''))
                    if x>=0 and x<float('inf'): values.append(x)
                except (ValueError,TypeError):
                    pass
            if not values: continue
            out.append({'scenario':sc,'metric':k,'n':len(values),
                        'mean':round(statistics.mean(values),6),'median':round(statistics.median(values),6),
                        'min':round(min(values),6),'max':round(max(values),6),
                        'sample_stddev':round(statistics.stdev(values),6) if len(values)>1 else ''})
    write_csv(batch/'scenario_counts.csv',['scenario','planned','attempted','pass','fail','not_run'],counts)
    write_csv(batch/'summary_by_scenario.csv',['scenario','metric','n','mean','median','min','max','sample_stddev'],out)

def safe_cleanup_pitr(path, logfile):
    # Explicit opt-in only; validate exact trial names, IDs, mounts and stopped state.
    stamp=path.name.split('_',1)[1]
    if not re.fullmatch(r'\d{8}T\d{15}',stamp):
        fail('Unexpected trial basename; refuse cleanup')
    resources={}
    for line in (path/'resources.txt').read_text().splitlines():
        if '=' in line:
            k,v=line.split('=',1); resources[k]=v
    containers=[]; volumes=[]
    for role,kind in [('source','src'),('target','dst')]:
        name=f'mysql-pitr-{kind}-{stamp}'
        volume=name+'-data'
        if resources.get(role)!=name or resources.get(role+'_volume')!=volume:
            fail('Resource record mismatch; refuse cleanup')
        record=json.loads(run(['docker','inspect',name]))
        if len(record)!=1:
            fail('Ambiguous container identity; refuse cleanup')
        c=record[0]
        if c.get('Id')!=readstr(path/(name+'.id')) or c.get('Name')!='/'+name or c.get('State',{}).get('Running') is not False:
            fail('Container id or stopped state mismatch; refuse cleanup')
        if not any(m.get('Type')=='volume' and m.get('Name')==volume and m.get('Destination')=='/var/lib/mysql' for m in c.get('Mounts',[])):
            fail('Volume identity mismatch; refuse cleanup')
        containers.append(name); volumes.append(volume)
    required=['full_backup.sql','replay_valid.sql','hashes_expected.tsv','hashes_recovered.tsv','pitr_result.csv']
    if any(not (path/f).is_file() or (path/f).stat().st_size==0 for f in required) or not list((path/'binlogs').glob('binlog.*')):
        fail('Missing recovery evidence; refuse cleanup')
    with logfile.open('a',encoding='utf-8') as f:
        # No force and no prune. Docker rejects volumes still in use.
        for cmd in [['docker','rm',*containers],['docker','volume','rm',*volumes]]:
            f.write('$ '+' '.join(cmd)+'\n'); f.flush()
            subprocess.run(cmd,check=True,stdout=f,stderr=subprocess.STDOUT)

def launch(script, args, log, env):
    proc=None
    pathline=''
    rc=1
    with log.open('w',encoding='utf-8') as f:
        try:
            proc=subprocess.Popen(['bash',str(script),*args],cwd=repo,env=env,
                                  stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace',
                                  bufsize=1,start_new_session=True)
            for line in proc.stdout:
                f.write(line); f.flush()
                print(line,end='',flush=True)
                if line.startswith('Results: '):
                    if pathline: fail('More than one child Results path')
                    pathline=line[len('Results: '):].strip()
            rc=proc.wait()
        except BaseException:
            if proc is not None and proc.poll() is None:
                try: os.killpg(proc.pid,signal.SIGTERM)
                except ProcessLookupError: pass
                try: proc.wait(timeout=35)
                except subprocess.TimeoutExpired:
                    try: os.killpg(proc.pid,signal.SIGKILL)
                    except ProcessLookupError: pass
                    proc.wait()
            raise
    return rc,pathline

parser=argparse.ArgumentParser(description='Run independent MySQL recovery trials in sequence (WSL).')
parser.add_argument('--confirm-lab',action='store_true',help='Authorize SIGKILL and CR04 reset of disposable mysql-db benchbase; PITR deletes only in fresh labs.')
scope=parser.add_mutually_exclusive_group()
scope.add_argument('--suite',choices=['all','crash','pitr'],default='all')
scope.add_argument('--scenario',choices=list(SCRIPTS))
parser.add_argument('--trials',type=int,default=5,help='Attempts per selected scenario; default 5.')
parser.add_argument('--offsets',help='Comma-separated CR04 crash seconds, each 60..240, exactly --trials entries.')
parser.add_argument('--keep-going',action='store_true',help='After an ordinary failed trial, proceed only if main DB health/settings are verified.')
parser.add_argument('--cleanup-pitr-on-pass',action='store_true',help='Delete ONLY newly created PITR containers/volumes after verified PASS, keeping all exported evidence.')
parser.add_argument('--cooldown',type=int,default=5,help='Seconds of rest between trials (not measured).')
a=parser.parse_args()
if not a.confirm_lab:
    parser.error('Use --confirm-lab only on the disposable recovery lab. CR04 resets benchbase.')
if not 1<=a.trials<=181 or not 0<=a.cooldown<=600:
    parser.error('Use trials 1..181 and cooldown 0..600')
selected=[a.scenario] if a.scenario else {'all':list(SCRIPTS),'crash':CRASHES,'pitr':PITRS}[a.suite]
if a.offsets and 'cr04' not in selected:
    parser.error('--offsets requires CR04')
try:
    offsets=[int(x) for x in a.offsets.split(',')] if a.offsets else secrets.SystemRandom().sample(range(60,241),a.trials)
    if len(offsets)!=a.trials or any(not 60<=x<=240 for x in offsets):
        parser.error('Supply exactly --trials offsets, each in 60..240')
except ValueError:
    parser.error('Offsets must be integers')

def stop_signal(sig,frame):
    raise KeyboardInterrupt(f'signal {sig}')
signal.signal(signal.SIGTERM,stop_signal)

try:
    repo=pathlib.Path(os.environ.get('REPO_ROOT') or run(['git','rev-parse','--show-toplevel'])).resolve()
    scripts=repo/'scripts/mysql'
    for s in selected:
        if not (scripts/SCRIPTS[s]).is_file():
            fail(f'Missing child script: {scripts/SCRIPTS[s]}')
    if shutil.which('docker') is None:
        fail('Docker CLI missing. Run on WSL with Docker Desktop.')
    docker_version=run(['docker','info','--format','{{.ServerVersion}}'])
    results=repo/'results/mysql'
    results.mkdir(parents=True,exist_ok=True)
    lock=(results/'.recovery_trials.lock').open('a+')
    try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError: fail('Another recovery batch is running; do not run concurrently.')
    if 'cr04' in selected or any(s in PITRS for s in selected):
        seed=results/'baseline_trial_01/benchbase_pre_baseline.sql'
        if not seed.is_file() or not seed.stat().st_size:
            fail('Verified seed backup missing: '+str(seed))
    main_id=health() if any(s in CRASHES for s in selected) else None
    if any(s in PITRS for s in selected):
        for image in ['recovery-lab-mysql:8.4','recovery-lab-mysql-binlog:8.4.13']:
            run(['docker','image','inspect',image])
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    batch=results/('recovery_batch_'+stamp)
    batch.mkdir()
    (batch/'logs').mkdir()
    plan=[{'scenario':s,'trial':i,'planned_offset_s':offsets[i-1] if s=='cr04' else ''}
          for s in selected for i in range(1,a.trials+1)]
    write_csv(batch/'plan.csv',['scenario','trial','planned_offset_s'],plan)
    def git_or_blank(args):
        try: return run(['git','-C',str(repo),*args])
        except subprocess.CalledProcessError: return ''
    meta={'started_utc':utc(),'git_commit':git_or_blank(['rev-parse','HEAD']),
          'git_status':git_or_blank(['status','--porcelain','--untracked-files=no']),
          'docker_version':docker_version,'selected':selected,'trials':a.trials,
          'cooldown_s':a.cooldown,'continue_on_failure':a.keep_going,'cleanup_pitr_on_pass':a.cleanup_pitr_on_pass}
    (batch/'batch_metadata.json').write_text(json.dumps(meta,indent=2)+'\n')
    print('Batch:',batch,flush=True)
    print(f'Plan: {len(plan)} attempts, sequential. Results disk free: {shutil.disk_usage(repo).free/1024**3:.1f} GiB (Docker VHD space is separate).',flush=True)
    if any(s in PITRS for s in selected):
        print('PITR creates two fresh containers/volumes per attempt. '+('Cleanup on verified PASS is enabled.' if a.cleanup_pitr_on_pass else 'All volumes are retained; monitor Docker disk space.'),flush=True)
    rows=[]
    summarize(batch,plan,rows)
    env=os.environ.copy(); env['REPO_ROOT']=str(repo)
    for idx,p in enumerate(plan,1):
        sc=p['scenario']; trial=p['trial']
        print(f'\n===== {idx}/{len(plan)} {sc.upper()} trial {trial}/{a.trials} =====',flush=True)
        row={**p,'status':'FAIL','cleanup':'not_applicable' if sc in CRASHES else 'retained'}
        log=batch/'logs'/f'{sc}_trial_{trial:02d}.log'
        row['log_file']=str(log.relative_to(repo))
        try:
            if sc in CRASHES and health()!=main_id:
                fail('mysql-db container changed during suite; stop')
            args=['--confirm-crash'] if sc in CRASHES else ['--confirm-lab']
            if sc=='cr02': args+=['--mode=observed']
            if sc=='cr04': args+=['--confirm-reset',f'--offset={p["planned_offset_s"]}']
            rc,printed=launch(scripts/SCRIPTS[sc],args,log,env)
            row['child_exit_code']=rc
            if printed:
                path=pathlib.Path(printed).resolve()
                if path.parent!=results.resolve() or not path.name.startswith(sc+'_') or not path.is_dir():
                    fail('Unexpected child results directory')
                row['result_dir']=str(path.relative_to(repo))
                try:
                    metrics_from_result(row,path)
                except Exception as exc:
                    row['note']=str(exc)
                    if rc==0: raise
            else:
                fail('Child did not report a Results directory')
            if rc!=0:
                fail(f'Child exit {rc}; see evidence. '+row.get('note',''))
            row['status']='PASS'
            if sc in PITRS and a.cleanup_pitr_on_pass:
                try:
                    safe_cleanup_pitr(path,batch/'logs'/f'{sc}_trial_{trial:02d}_cleanup.log')
                    row['cleanup']='removed_current_trial_only'
                except Exception as exc:
                    row['cleanup']='FAILED_STOP'
                    row['note']+='; cleanup stopped: '+str(exc)
        except KeyboardInterrupt:
            row['status']='INTERRUPTED'
            row['note']='Interrupted; check mysql-db or trial resources before continuing'
            rows.append(row); summarize(batch,plan,rows)
            raise
        except Exception as exc:
            row['status']='FAIL'
            row['note']=str(exc)
            print('Trial failed:',row['note'],file=sys.stderr,flush=True)
        rows.append(row); summarize(batch,plan,rows)
        print(f'{sc} #{trial}: {row["status"]}; result={row.get("result_dir","unavailable")}',flush=True)
        # Do not proceed if the crash lab did not return to the initial configuration.
        if sc in CRASHES and health()!=main_id:
            fail('mysql-db configuration or identity changed after trial')
        if row['cleanup']=='FAILED_STOP':
            fail('PITR cleanup incomplete; inspect cleanup log. No further trial started.')
        if row['status']!='PASS' and not a.keep_going:
            print('Stopped on first failed attempt. No automatic retry.',file=sys.stderr)
            break
        if idx<len(plan):
            time.sleep(a.cooldown)
    meta.update({'finished_utc':utc(),'attempted':len(rows),'passed':sum(r['status']=='PASS' for r in rows)})
    (batch/'batch_metadata.json').write_text(json.dumps(meta,indent=2)+'\n')
    print('\nBatch:',batch,flush=True)
    print((batch/'scenario_counts.csv').read_text(),end='',flush=True)
    sys.exit(0 if len(rows)==len(plan) and all(r['status']=='PASS' for r in rows) else 1)
except KeyboardInterrupt:
    print('\nInterrupted. Evidence retained. Verify mysql-db is running and group commit settings are 0/0 before resuming.',file=sys.stderr)
    sys.exit(130)
except (RuntimeError, OSError, subprocess.CalledProcessError, ValueError) as e:
    print('ERROR:',e,file=sys.stderr)
    sys.exit(1)
PY
