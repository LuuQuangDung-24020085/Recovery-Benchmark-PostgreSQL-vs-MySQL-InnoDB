#!/usr/bin/env bash
SCENARIO=cr02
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

TABLE="recovery_lab.${SCENARIO}_${STAMP,,}"
# Unique table; never drops or modifies SmallBank.
init_probe(){
  q "CREATE DATABASE IF NOT EXISTS recovery_lab; CREATE TABLE $TABLE (id INT PRIMARY KEY, bal BIGINT NOT NULL) ENGINE=InnoDB; INSERT INTO $TABLE VALUES (1,1000),(2,1000);"
  q "SELECT id,bal FROM $TABLE ORDER BY id" > "$OUT/initial.tsv"
  [[ "$(cat "$OUT/initial.tsv")" == $'1\t1000\n2\t1000' ]] || die "Initial probe data mismatch."
}
tx="START TRANSACTION; UPDATE $TABLE SET bal=bal-100 WHERE id=1; UPDATE $TABLE SET bal=bal+100 WHERE id=2;"
start_client(){
  : > "$OUT/client.tsv"
  : > "$OUT/client.err"
  sql -e "$1" >> "$OUT/client.tsv" 2>> "$OUT/client.err" &
  CLIENT_PID=$!
}
wait_marker(){
  local marker="$1" deadline=$(( $(ms) + 15000 ))
  while (( $(ms) < deadline )); do
    CID="$(sed -n 's/^CID=\([0-9]*\)$/\1/p' "$OUT/client.tsv" | head -1)"
    if grep -qx "$marker" "$OUT/client.tsv"; then return 0; fi
    kill -0 "$CLIENT_PID" 2>/dev/null || return 1
    sleep 0.025
  done
  return 1
}
finish_client(){
  local rc=0
  if [[ -n "$CLIENT_PID" ]]; then
    wait "$CLIENT_PID" || rc=$?
    CLIENT_PID=
    printf '%s\n' "$rc" > "$OUT/client_exit_code.txt"
  fi
}
verify_probe(){
  local expected="$1" actual
  # An incomplete transaction can still be rolling back as the server begins accepting connections.
  # Read normally after recovery; additional integrity check is independent of RTO.
  q "SELECT id,bal FROM $TABLE ORDER BY id" > "$OUT/after.tsv"
  actual="$(cat "$OUT/after.tsv")"
  case "$actual" in
    $'1\t1000\n2\t1000') OUTCOME=ROLLED_BACK ;;
    $'1\t900\n2\t1100') OUTCOME=COMMITTED ;;
    *) OUTCOME=INCONSISTENT ;;
  esac
  cat "$OUT/after.tsv"
  if [[ "$OUTCOME" != INCONSISTENT && ( "$expected" == EITHER || "$OUTCOME" == "$expected" ) ]]; then
    printf 'expected,actual,result\n%s,%s,PASS\n' "$expected" "$OUTCOME" > "$OUT/verification.csv"
  else
    printf 'expected,actual,result\n%s,%s,FAIL\n' "$expected" "$OUTCOME" > "$OUT/verification.csv"
    die "Unexpected transaction outcome: $OUTCOME (expected $expected)"
  fi
  cat "$OUT/verification.csv"
}

preflight
init_probe
debug="$(q "SHOW VARIABLES LIKE 'debug_sync'")"
if [[ "$MODE" == auto ]]; then
  if [[ "$debug" == *$'\tON'* ]]; then MODE=debug; else MODE=observed; fi
fi
printf '%s\n' "$MODE" > "$OUT/mode.txt"
snapshot before_crash
if [[ "$MODE" == debug ]]; then
  [[ "$debug" == *$'\tON'* ]] || die "Debug Sync unavailable or disabled. Use --mode=observed for an approximate test."
  sig="reached_${STAMP}"; release="resume_${STAMP}"
  point=bgc_after_sync_stage_before_commit_stage
  printf '%s\n' "$point" > "$OUT/debug_sync_point.txt"
  # The worker pauses after binlog sync if this exact sync point exists in this build.
  start_client "SELECT CONCAT('CID=',CONNECTION_ID()); $tx SET DEBUG_SYNC='$point SIGNAL $sig WAIT_FOR $release TIMEOUT 45'; SELECT 'COMMIT_SUBMIT'; COMMIT; SELECT 'COMMIT_ACK';"
  wait_marker COMMIT_SUBMIT || die "Worker could not submit COMMIT; no crash injected."
  q "SET DEBUG_SYNC='now WAIT_FOR $sig TIMEOUT 15'; SHOW WARNINGS;" > "$OUT/debug_observer.tsv"
  [[ ! -s "$OUT/debug_observer.tsv" ]] || die "Debug point was not confirmed (timeout or warning); no crash injected."
  grep -qx COMMIT_ACK "$OUT/client.tsv" && die "COMMIT completed before kill."
  kill -0 "$CLIENT_PID" 2>/dev/null || die "Worker no longer running."
  printf 'DEBUG_SYNC_CONFIRMED\n' > "$OUT/crash_window.txt"
  recover
  finish_client
  verify_probe COMMITTED
else
  # Release build: widen the COMMIT interval. These GLOBAL settings are temporary.
  read -r OLD_DELAY OLD_COUNT < <(q "SELECT @@global.binlog_group_commit_sync_delay,@@global.binlog_group_commit_sync_no_delay_count")
  printf '%s\t%s\n' "$OLD_DELAY" "$OLD_COUNT" > "$OUT/original_delay.tsv"
  q "SET GLOBAL binlog_group_commit_sync_delay=1000000; SET GLOBAL binlog_group_commit_sync_no_delay_count=0;"
  start_client "SELECT CONCAT('CID=',CONNECTION_ID()); $tx SELECT 'COMMIT_SUBMIT'; COMMIT; SELECT 'COMMIT_ACK';"
  wait_marker COMMIT_SUBMIT || die "COMMIT was not submitted; no crash injected."
  [[ "$CID" =~ ^[0-9]+$ ]] || die "Cannot identify worker connection."
  observed=0
  deadline=$(( $(ms) + 2000 ))
  while (( $(ms) < deadline )); do
    # Observe the worker executing COMMIT from an independent connection.
    sample="$(q "SELECT PROCESSLIST_ID,PROCESSLIST_STATE,PROCESSLIST_INFO FROM performance_schema.threads WHERE PROCESSLIST_ID=$CID AND UPPER(TRIM(PROCESSLIST_INFO))='COMMIT';")"
    if [[ -n "$sample" ]]; then
      printf '%s\t%s\n' "$(utc)" "$sample" > "$OUT/commit_observed.tsv"
      observed=1; break
    fi
    grep -qx COMMIT_ACK "$OUT/client.tsv" && break
    sleep 0.02
  done
  (( observed == 1 )) || die "MISSED_WINDOW: COMMIT not observed; no crash injected. Rerun or use debug build."
  grep -qx COMMIT_ACK "$OUT/client.tsv" && die "MISSED_WINDOW: COMMIT already acknowledged; no crash injected."
  printf 'OBSERVED_COMMIT_NOT_EXACT_INTERNAL_POINT\n' > "$OUT/crash_window.txt"
  recover
  finish_client
  if grep -qx COMMIT_ACK "$OUT/client.tsv"; then
    printf 'MISSED_WINDOW_ACK_RECEIVED\n' > "$OUT/crash_window.txt"
    verify_probe COMMITTED
    die "COMMIT ACK reached client before disconnect; not a valid CR02 trial."
  fi
  verify_probe EITHER
  echo "Client outcome UNKNOWN; atomicity checked. Exact internal boundary not proven."
fi
