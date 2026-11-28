#!/usr/bin/env bash
SCENARIO=cr04
# MySQL/InnoDB recovery benchmark — WSL Bash, Docker Desktop.
set -Eeuo pipefail
C=mysql-db
REPO="${REPO_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
REPO="$(realpath "$REPO")"
CONFIRM=0
RESET=0
MODE=auto
OFFSET=
for arg in "$@"; do
  case "$arg" in
    --confirm-crash) CONFIRM=1 ;;
    --confirm-reset) RESET=1 ;;
    --mode=auto|--mode=debug|--mode=observed) MODE="${arg#*=}" ;;
    --offset=*) OFFSET="${arg#*=}" ;;
    *) echo "Unknown argument: $arg" >&2; exit 2 ;;
  esac
done
die(){ echo "ERROR: $*" >&2; exit 1; }
(( CONFIRM == 1 )) || die "Lab-only SIGKILL. Re-run with --confirm-crash."
[[ -d "$REPO/benchbase/configs/mysql" ]] || die "Run from the project directory."
for cmd in docker timeout date realpath; do command -v "$cmd" >/dev/null || die "Missing $cmd"; done
STAMP="$(date -u +%Y%m%dT%H%M%S%N)"
OUT="$REPO/results/mysql/${SCENARIO}_${STAMP}"
mkdir -p "$OUT"
echo "Results: $OUT"
sql(){
  docker exec -i "$C" sh -c 'exec env MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot --skip-reconnect --connect-timeout=2 -N -B --unbuffered "$@"' mysql "$@"
}
q(){ sql -e "$1"; }
ms(){
  local upt sec frac
  read -r upt _ < /proc/uptime
  sec="${upt%%.*}"; frac="${upt#*.}000"; frac="${frac:0:3}"
  printf '%s\n' "$((10#$sec * 1000 + 10#$frac))"
}
utc(){ date -u +%Y-%m-%dT%H:%M:%S.%NZ; }
probe(){ timeout 3s docker exec "$C" sh -c 'exec env MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot --skip-reconnect --connect-timeout=2 -N -B -e "SELECT 1"' 2>/dev/null; }
preflight(){
  [[ "$(docker inspect -f '{{.State.Running}}' "$C")" == true ]] || die "$C is not running."
  [[ "$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/lib/mysql"}}{{.Type}}{{end}}{{end}}' "$C")" == volume ]] || die "Expected persistent Docker volume at /var/lib/mysql."
  [[ "$(probe)" == 1 ]] || die "Authenticated query failed. Check MySQL and MYSQL_ROOT_PASSWORD."
  # Do not proceed with weakened baseline durability settings.
  [[ "$(q 'SELECT @@global.log_bin,@@global.sync_binlog,@@global.innodb_flush_log_at_trx_commit')" == $'1\t1\t1' ]] || die "Expected log_bin=ON, sync_binlog=1, innodb_flush_log_at_trx_commit=1."
  q "SELECT VERSION(); SHOW GLOBAL VARIABLES WHERE Variable_name IN ('log_bin','binlog_format','binlog_row_image','sync_binlog','innodb_flush_log_at_trx_commit','innodb_doublewrite','innodb_redo_log_capacity','innodb_buffer_pool_size','binlog_group_commit_sync_delay');" > "$OUT/settings.tsv"
}
snapshot(){
  q "SHOW GLOBAL STATUS WHERE Variable_name IN ('Innodb_redo_log_current_lsn','Innodb_redo_log_flushed_to_disk_lsn','Innodb_redo_log_checkpoint_lsn','Innodb_buffer_pool_pages_dirty'); SHOW BINARY LOG STATUS;" > "$OUT/$1.tsv"
}
CRASHED=0
recover(){
  local t0 t1 ready=false code=unknown fault
  # Timestamp immediately before issuing fault; metrics include Docker restart and probe overhead.
  fault="$(utc)"; t0="$(ms)"
  printf '%s\n' "$fault" > "$OUT/fault_utc.txt"
  if ! docker kill --signal=KILL "$C" > "$OUT/kill.log" 2>&1; then
    docker logs --since "$fault" "$C" > "$OUT/recovery.log" 2>&1 || true
    die "SIGKILL failed"
  fi
  CRASHED=1
  code="$(docker inspect -f '{{.State.ExitCode}}' "$C")"
  printf '%s\n' "$code" > "$OUT/exit_code.txt"
  if ! docker start "$C" > "$OUT/start.log" 2>&1; then
    docker logs --since "$fault" "$C" > "$OUT/recovery.log" 2>&1 || true
    die "docker start failed"
  fi
  while (( $(ms) - t0 < 180000 )); do
    if [[ "$(probe || true)" == 1 ]]; then ready=true; break; fi
    sleep 0.25
  done
  t1="$(ms)"
  printf 'scenario,fault_utc,exit_code,ready,rto_ms,observed_ms\n' > "$OUT/recovery.csv"
  if [[ "$ready" == true ]]; then
    printf '%s,%s,%s,true,%s,%s\n' "$SCENARIO" "$fault" "$code" "$((t1-t0))" "$((t1-t0))" >> "$OUT/recovery.csv"
  else
    printf '%s,%s,%s,false,,%s\n' "$SCENARIO" "$fault" "$code" "$((t1-t0))" >> "$OUT/recovery.csv"
  fi
  docker logs --since "$fault" "$C" > "$OUT/recovery.log" 2>&1 || true
  cat "$OUT/recovery.csv"
  [[ "$ready" == true ]] || die "SQL did not recover within timeout; inspect logs."
  [[ "$code" == 137 ]] || die "Unexpected exit code $code; process-crash evidence not verified."
  snapshot after_crash
}
CLIENT_PID=
CID=
OLD_DELAY=
OLD_COUNT=
cleanup(){
  local rc=$?
  set +e
  if [[ -n "$CLIENT_PID" ]]; then
    if (( CRASHED == 0 )) && [[ "$CID" =~ ^[0-9]+$ ]]; then
      q "KILL CONNECTION $CID" >/dev/null 2>&1
    fi
    kill "$CLIENT_PID" 2>/dev/null
    wait "$CLIENT_PID" 2>/dev/null
  fi
  if [[ -n "$OLD_DELAY" && -n "$OLD_COUNT" ]]; then
    if ! q "SET GLOBAL binlog_group_commit_sync_delay=$OLD_DELAY; SET GLOBAL binlog_group_commit_sync_no_delay_count=$OLD_COUNT; SELECT @@global.binlog_group_commit_sync_delay,@@global.binlog_group_commit_sync_no_delay_count;" > "$OUT/restore_delay.log" 2>&1; then
      echo "WARNING: verify and reset group commit delay/count manually ($OLD_DELAY/$OLD_COUNT)." >&2
      (( rc != 0 )) || rc=1
    fi
  fi
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

(( RESET == 1 )) || die "This script restores the disposable benchbase DB. Add --confirm-reset."
preflight
SEED="$REPO/results/mysql/baseline_trial_01/benchbase_pre_baseline.sql"
HASH=0329d6dbb14e3e3a6ab7a9d3fff3110770a0cb4483223f06332697be916618a8
CONFIG="$REPO/benchbase/configs/mysql/smallbank_crash.xml"
BB_HOME="${BENCHBASE_HOME:-$HOME/database-recovery/dist/mysql/benchbase-mysql}"
JAVA="${JAVA_BIN:-$HOME/.local/jdks/temurin-23/bin/java}"
[[ -x "$JAVA" ]] || JAVA="$(command -v java || true)"
[[ -n "$JAVA" && -x "$JAVA" ]] || die "Java not found; set JAVA_BIN."
[[ -f "$BB_HOME/benchbase.jar" && -f "$BB_HOME/config/plugin.xml" ]] || die "BenchBase distribution/config/plugin.xml missing."
[[ -f "$CONFIG" && -f "$SEED" ]] || die "Crash XML or seed backup missing."
printf '%s  %s\n' "$HASH" "$SEED" | sha256sum -c - | tee "$OUT/seed_sha256.txt"
# Validate the intended workload rather than infer its duration from wall-clock time.
python3 - "$CONFIG" > "$OUT/workload_config.tsv" <<'PYXML'
import sys,xml.etree.ElementTree as ET
r=ET.parse(sys.argv[1]).getroot()
w=r.find('works/work')
expected={'time':'300','rate':'100'}
assert len(r.findall('works/work'))==1, 'Expected one measured phase'
for k,v in expected.items(): assert w.findtext(k).strip()==v, f'Expected {k}={v}'
assert r.findtext('terminals').strip()=='1'
assert r.findtext('isolation').strip()=='TRANSACTION_SERIALIZABLE'
assert r.findtext('scalefactor').strip()=='1'
assert [int(x) for x in w.findtext('weights').split(',')]==[15,15,15,25,15,15]
assert [x.findtext('name') for x in r.findall('transactiontypes/transactiontype')]==['Amalgamate','Balance','DepositChecking','SendPayment','TransactSavings','WriteCheck']
assert r.findtext('type').strip()=='MYSQL'
assert r.findtext('url').startswith('jdbc:mysql://localhost:3307/benchbase')
print('duration_s\trate\tterminals\tisolation')
print('300\t100\t1\tTRANSACTION_SERIALIZABLE')
PYXML
if [[ -z "$OFFSET" ]]; then OFFSET="$(shuf -i 60-240 -n 1)"; fi
[[ "$OFFSET" =~ ^[0-9]{2,3}$ ]] || die "Offset must be an integer in [60,240]."
OFFSET=$((10#$OFFSET))
(( OFFSET >= 60 && OFFSET <= 240 )) || die "Offset must be an integer in [60,240]."
printf '%s\n' "$OFFSET" > "$OUT/planned_offset_s.txt"
# Check no other BenchBase client connections are active; this is a dedicated lab.
[[ "$(q "SELECT COUNT(*) FROM performance_schema.threads WHERE PROCESSLIST_DB='benchbase' AND PROCESSLIST_ID <> CONNECTION_ID()")" == 0 ]] || die "Other sessions in benchbase; stop BenchBase before resetting."
# Explicitly authorized reset of the disposable dataset only.
q 'DROP DATABASE IF EXISTS benchbase;' > "$OUT/restore.log" 2>&1
sql < "$SEED" >> "$OUT/restore.log" 2>&1
integrity(){
  q "USE benchbase;
SELECT 'accounts',COUNT(*) FROM accounts
UNION ALL SELECT 'checking',COUNT(*) FROM checking
UNION ALL SELECT 'savings',COUNT(*) FROM savings
UNION ALL SELECT 'missing_checking',COUNT(*) FROM accounts a LEFT JOIN checking c ON a.custid=c.custid WHERE c.custid IS NULL
UNION ALL SELECT 'missing_savings',COUNT(*) FROM accounts a LEFT JOIN savings s ON a.custid=s.custid WHERE s.custid IS NULL;"
}
expected=$'accounts\t1000000\nchecking\t1000000\nsavings\t1000000\nmissing_checking\t0\nmissing_savings\t0'
integrity > "$OUT/integrity_before.tsv"
[[ "$(cat "$OUT/integrity_before.tsv")" == "$expected" ]] || die "Seed integrity failed."
q "USE benchbase; SELECT SUM(bal) FROM checking; SELECT SUM(bal) FROM savings;" > "$OUT/seed_sums.tsv"
[[ "$(cat "$OUT/seed_sums.tsv")" == $'29991154863\n30002546638' ]] || die "Seed sums do not match the verified original."
# Start from the distribution, because BenchBase looks for config/plugin.xml relative to cwd.
mkdir -p "$OUT/benchbase"
old_updates="$(q "SHOW GLOBAL STATUS LIKE 'Com_update'" | cut -f2)"
launch_utc="$(utc)"
printf '%s\n' "$launch_utc" > "$OUT/client_launch_utc.txt"
(
  cd "$BB_HOME"
  exec "$JAVA" -jar benchbase.jar -b smallbank -c "$CONFIG" --execute=true -d "$OUT/benchbase"
) > "$OUT/run.log" 2>&1 &
CLIENT_PID=$!
# First observed UPDATE is a reproducible proxy for active workload onset, not the exact BenchBase measurement timestamp.
deadline=$(( $(ms) + 60000 ))
started=0
while (( $(ms) < deadline )); do
  kill -0 "$CLIENT_PID" 2>/dev/null || die "BenchBase exited before active workload; inspect run.log."
  updates="$(q "SHOW GLOBAL STATUS LIKE 'Com_update'" | cut -f2)"
  if (( updates > old_updates )); then
    started=1; break
  fi
  sleep 0.25
done
(( started == 1 )) || die "No UPDATE observed within 60 s; no crash injected."
anchor="$(ms)"
printf '%s\n' "$(utc)" > "$OUT/first_observed_update_utc.txt"
echo "Workload active. Planned crash in $OFFSET s (from first observed UPDATE)."
target=$((anchor+OFFSET*1000))
# Collect evidence slightly before the planned offset; the snapshot is not atomic with the kill.
while (( $(ms) < target-500 )); do
  kill -0 "$CLIENT_PID" 2>/dev/null || die "BenchBase exited before crash; no crash injected."
  sleep 0.25
done
snapshot before_crash
while (( $(ms) < target )); do sleep 0.05; done
kill -0 "$CLIENT_PID" 2>/dev/null || die "BenchBase exited before injection."
printf 'planned_s,actual_ms,anchor\n%s,%s,first_observed_update\n' "$OFFSET" "$(( $(ms)-anchor ))" > "$OUT/crash_offset.csv"
recover
# BenchBase may stop on disconnect even if DB recovers; keep that a separate outcome.
deadline=$(( $(ms) + 360000 ))
while kill -0 "$CLIENT_PID" 2>/dev/null && (( $(ms) < deadline )); do sleep 1; done
client_timed_out=false
if kill -0 "$CLIENT_PID" 2>/dev/null; then
  client_timed_out=true; kill "$CLIENT_PID" 2>/dev/null || true
fi
rc=0; wait "$CLIENT_PID" || rc=$?
CLIENT_PID=
printf 'exit_code,timed_out\n%s,%s\n' "$rc" "$client_timed_out" > "$OUT/benchbase_exit.csv"
integrity > "$OUT/integrity_after.tsv"
if [[ "$(cat "$OUT/integrity_after.tsv")" == "$expected" ]]; then verdict=PASS; else verdict=FAIL; fi
printf 'data_structure,client_exit_code,client_timeout\n%s,%s,%s\n' "$verdict" "$rc" "$client_timed_out" > "$OUT/verification.csv"
cat "$OUT/verification.csv"
echo "Database RTO and BenchBase process outcome are separate. No exact RPO claim."
[[ "$verdict" == PASS ]] || die "Post-recovery dataset integrity failed."
