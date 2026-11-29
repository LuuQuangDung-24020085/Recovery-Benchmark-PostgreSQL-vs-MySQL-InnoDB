#!/usr/bin/env bash
# PITR02: recover all logged BenchBase workload changes before accidental DELETE.
# Fresh source and recovery containers only; NEVER operates on mysql-db.
set -Eeuo pipefail

[[ $# == 1 && "$1" == "--confirm-lab" ]] || {
    echo "Usage: bash scripts/mysql/pitr/pitr02_workload_delete.sh --confirm-lab" >&2
    echo "Runs BenchBase for 300 s, deletes 1000 rows ONLY in a new source, then recovers into a new target." >&2
    exit 2
}
die(){ echo "ERROR: $*" >&2; exit 1; }
for cmd in docker python3 sha256sum awk realpath timeout cmp stat; do
    command -v "$cmd" >/dev/null || die "Missing command: $cmd"
done
ROOT="${REPO_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
ROOT="$(realpath "$ROOT")"
SEED="$ROOT/results/mysql/baseline_trial_01/benchbase_pre_baseline.sql"
SEED_HASH=0329d6dbb14e3e3a6ab7a9d3fff3110770a0cb4483223f06332697be916618a8
CONFIG="$ROOT/benchbase/configs/mysql/smallbank_crash.xml"
BB_HOME="${BENCHBASE_HOME:-$HOME/database-recovery/dist/mysql/benchbase-mysql}"
JAVA="${JAVA_BIN:-$HOME/.local/jdks/temurin-23/bin/java}"
[[ -x "$JAVA" ]] || JAVA="$(command -v java || true)"
[[ -n "$JAVA" && -x "$JAVA" ]] || die "Java not found; set JAVA_BIN."
JAVA="$(realpath "$JAVA")"
[[ -f "$BB_HOME/benchbase.jar" && -f "$BB_HOME/config/plugin.xml" ]] || die "BenchBase distribution/config/plugin.xml missing; set BENCHBASE_HOME."
[[ -f "$CONFIG" ]] || die "Missing workload XML: $CONFIG"
BB_HOME="$(realpath "$BB_HOME")"
IMAGE=recovery-lab-mysql:8.4
TOOLS_IMAGE=recovery-lab-mysql-binlog:8.4.13
[[ -s "$SEED" ]] || die "Verified seed file missing: $SEED"
docker image inspect "$IMAGE" >/dev/null || die "MySQL lab image is missing: $IMAGE"
docker image inspect "$TOOLS_IMAGE" >/dev/null || die "Build the separate binlog tools image first (README)."
STAMP="$(date -u +%Y%m%dT%H%M%S%N)"
SRC="mysql-pitr-src-$STAMP"
DST="mysql-pitr-dst-$STAMP"
SRC_VOL="mysql-pitr-src-$STAMP-data"
DST_VOL="mysql-pitr-dst-$STAMP-data"
OUT="$ROOT/results/mysql/pitr02_$STAMP"
mkdir -p "$OUT/binlogs" "$OUT/benchbase"
echo "Results: $OUT"
printf '%s  %s\n' "$SEED_HASH" "$SEED" | sha256sum -c - | tee "$OUT/seed_sha256.txt"
docker run --rm --network none "$TOOLS_IMAGE" --version > "$OUT/mysqlbinlog_version.txt"
grep -q '8\.4\.13' "$OUT/mysqlbinlog_version.txt" || die "Unexpected mysqlbinlog version."
for name in "$SRC" "$DST"; do
    if docker container inspect "$name" >/dev/null 2>&1; then die "Container collision: $name"; fi
done
for name in "$SRC_VOL" "$DST_VOL"; do
    if docker volume inspect "$name" >/dev/null 2>&1; then die "Volume collision: $name"; fi
done
printf 'source=%s\ntarget=%s\nsource_volume=%s\ntarget_volume=%s\n' "$SRC" "$DST" "$SRC_VOL" "$DST_VOL" > "$OUT/resources.txt"

# Use monotonic clock for the timing metrics, UTC timestamps for audit only.
ms(){ python3 -c 'import time; print(time.monotonic_ns()//1000000)'; }
utc(){ date -u +%Y-%m-%dT%H:%M:%S.%NZ; }
event(){ printf '%s\t%s\n' "$(utc)" "$1" | tee -a "$OUT/events.tsv"; }
sql(){
    local container="$1"; shift
    # Strict guard: only the containers created for this trial are legal targets.
    [[ "$container" == "$SRC" || "$container" == "$DST" ]] || die "Invalid MySQL target."
    docker exec -i "$container" sh -c 'exec env MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot --skip-reconnect -N -B --raw --connect-timeout=2 "$@"' mysql "$@"
}
q(){ sql "$1" -e "$2"; }
probe(){
    timeout 4s docker exec "$1" sh -c '
        [ "$(cat /proc/1/comm)" = mysqld ] || exit 1
        exec env MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -N -B --connect-timeout=2 -e "SELECT 1"
    ' 2>/dev/null
}
wait_ready(){
    local container="$1" deadline=$(( $(ms)+180000 ))
    while (( $(ms) < deadline )); do
        if [[ "$(probe "$container" || true)" == 1 ]]; then return 0; fi
        [[ "$(docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null)" == true ]] || die "$container exited during startup."
        sleep 0.5
    done
    die "Startup timeout: $container"
}
SRC_CREATED=0
DST_CREATED=0
PRIVATE_DIR=
SRC_PORT=
# New dedicated account; the original admin user and mysql-db remain untouched.
BB_SECRET="$(tr -d '-' < /proc/sys/kernel/random/uuid)"
redact_outputs(){
    # BenchBase may copy the config or print its password. Remove this per-trial
    # secret from textual evidence, including on failure.
    PITR_REDACT_SECRET="$BB_SECRET" python3 - "$OUT" <<'PYREDACT'
import os,sys,pathlib
secret=os.environ['PITR_REDACT_SECRET'].encode()
if not secret:
    raise SystemExit("Empty redaction secret")
out=pathlib.Path(sys.argv[1])
for path in [out/'run.log', *list((out/'benchbase').rglob('*'))]:
    if path.is_file():
        data=path.read_bytes()
        if secret in data:
            path.write_bytes(data.replace(secret,b'[REDACTED]'))
PYREDACT
}

cleanup(){
    local rc=$?
    set +e
    if ! redact_outputs; then
        echo "WARNING: failed to redact trial BenchBase credentials in $OUT; do not publish run.log/config artifacts." >&2
        (( rc != 0 )) || rc=1
    fi
    if [[ -n "$PRIVATE_DIR" ]]; then rm -rf -- "$PRIVATE_DIR"; fi
    # Preserve every volume, backup and binlog; only stop containers owned by this trial.
    if (( SRC_CREATED )); then
        docker logs "$SRC" > "$OUT/source.log" 2>&1
        docker stop "$SRC" > "$OUT/source_stop.log" 2>&1
    fi
    if (( DST_CREATED )); then
        docker logs "$DST" > "$OUT/target.log" 2>&1
        docker stop "$DST" > "$OUT/target_stop.log" 2>&1
    fi
    printf '%s\n' "$rc" > "$OUT/script_exit_code.txt"
    if (( rc != 0 )); then echo "PITR failed or interrupted. Preserved evidence: $OUT" >&2; fi
    echo "Trial containers/volumes retained (stopped). See $OUT/resources.txt"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
start_lab(){
    local container="$1" volume="$2"
    # Only the workload source publishes a dynamically allocated localhost port.
    # The restore target stays entirely offline.
    local -a network_args=(--network none)
    local -a user_args=()
    if [[ "$container" == "$SRC" ]]; then
        network_args=(--network bridge -p 127.0.0.1::3306)
        export MYSQL_PASSWORD="$BB_SECRET"
        user_args=(-e MYSQL_USER=pitrbench -e MYSQL_PASSWORD)
    fi
    export MYSQL_ROOT_PASSWORD
    MYSQL_ROOT_PASSWORD="$(tr -d '-' < /proc/sys/kernel/random/uuid)"
    docker run -d --name "$container" "${network_args[@]}" \
       -e MYSQL_ROOT_PASSWORD -e MYSQL_DATABASE=benchbase "${user_args[@]}" \
       -v "$volume:/var/lib/mysql" "$IMAGE" > "$OUT/$container.id"
    unset MYSQL_ROOT_PASSWORD MYSQL_PASSWORD
    if [[ "$container" == "$SRC" ]]; then SRC_CREATED=1; else DST_CREATED=1; fi
    wait_ready "$container"
    q "$container" "SELECT VERSION(); SELECT @@global.log_bin,@@global.binlog_format,@@global.binlog_row_image,@@global.sync_binlog,@@global.innodb_flush_log_at_trx_commit;" > "$OUT/$container.settings.tsv"
    grep -qx '8.4.13' "$OUT/$container.settings.tsv" || die "Unexpected server version in $container"
    grep -qx $'1\tROW\tFULL\t1\t1' "$OUT/$container.settings.tsv" || die "Unexpected durability settings in $container"
}
integrity(){
    q "$1" "USE benchbase;
SELECT 'accounts',COUNT(*) FROM accounts
UNION ALL SELECT 'checking',COUNT(*) FROM checking
UNION ALL SELECT 'savings',COUNT(*) FROM savings
UNION ALL SELECT 'missing_checking',COUNT(*) FROM accounts a LEFT JOIN checking c ON a.custid=c.custid WHERE c.custid IS NULL
UNION ALL SELECT 'missing_savings',COUNT(*) FROM accounts a LEFT JOIN savings s ON a.custid=s.custid WHERE s.custid IS NULL;"
}
EXPECTED=$'accounts\t1000000\nchecking\t1000000\nsavings\t1000000\nmissing_checking\t0\nmissing_savings\t0'
BAD_EXPECTED=$'accounts\t1000000\nchecking\t999000\nsavings\t1000000\nmissing_checking\t1000\nmissing_savings\t0'
hash_tables(){
    local c="$1" dest="$2" table query digest
    : > "$dest"
    for table in accounts checking savings; do
        if [[ "$table" == accounts ]]; then
            query="SELECT custid,HEX(name) FROM benchbase.accounts ORDER BY custid"
        else
            # Promote stored FLOAT to DOUBLE to render its value deterministically, rather than round to two decimals.
            query="SELECT custid,CAST(bal AS DOUBLE) FROM benchbase.$table ORDER BY custid"
        fi
        digest="$(q "$c" "$query" | sha256sum | awk '{print $1}')"
        printf '%s\t%s\n' "$table" "$digest" >> "$dest"
    done
}
position(){
    q "$1" "SHOW BINARY LOG STATUS;" | awk 'NR==1 {print $1 "\t" $2}'
}
validate_pos(){
    [[ "$1" =~ ^binlog\.[0-9]+$ && "$2" =~ ^[0-9]+$ && "$2" -ge 4 ]] || die "Invalid binary log coordinate: $1:$2"
}

# Validate workload profile before creating containers (never use localhost:3307 here).
python3 - "$CONFIG" > "$OUT/workload_config.tsv" <<'PYXML'
import sys,xml.etree.ElementTree as ET
r=ET.parse(sys.argv[1]).getroot()
works=r.findall('works/work')
if len(works)!=1: raise SystemExit("Expected one measured workload phase")
w=works[0]
for k,v in {'type':'MYSQL','terminals':'1','isolation':'TRANSACTION_SERIALIZABLE','scalefactor':'1'}.items():
    if (r.findtext(k) or '').strip()!=v: raise SystemExit(f"Expected {k}={v}")
for k,v in {'time':'300','rate':'100'}.items():
    if (w.findtext(k) or '').strip()!=v: raise SystemExit(f"Expected {k}={v}")
if [int(x) for x in (w.findtext('weights') or '').split(',')]!=[15,15,15,25,15,15]:
    raise SystemExit("Unexpected workload weights")
if [x.findtext('name') for x in r.findall('transactiontypes/transactiontype')]!=['Amalgamate','Balance','DepositChecking','SendPayment','TransactSavings','WriteCheck']:
    raise SystemExit("Unexpected SmallBank transaction order")
url=(r.findtext('url') or '').strip()
if not (url=='jdbc:mysql://localhost:3307/benchbase' or url.startswith('jdbc:mysql://localhost:3307/benchbase?')):
    raise SystemExit("Unexpected original JDBC URL")
if r.find('username') is None or r.find('password') is None:
    raise SystemExit("Missing username/password tags")
print("duration_s\trate\tterminals\tisolation")
print("300\t100\t1\tTRANSACTION_SERIALIZABLE")
PYXML
# 1. Dedicated source, identical verified dataset.
event "source_provision_start"
start_lab "$SRC" "$SRC_VOL"
endpoint="$(docker port "$SRC" 3306/tcp)"
[[ "$endpoint" =~ ^127\.0\.0\.1:([0-9]+)$ ]] || die "Unexpected source port binding: $endpoint"
SRC_PORT="${BASH_REMATCH[1]}"
[[ "$SRC_PORT" != 3307 && "$SRC_PORT" -ge 1 && "$SRC_PORT" -le 65535 ]] || die "Unsafe or invalid workload source port."
printf 'source_endpoint=%s\n' "$endpoint" >> "$OUT/resources.txt"
# Read-only global monitoring privileges for BenchBase's MySQL metrics.
# Account setup is strictly before the backup/log replay boundary.
q "$SRC" "GRANT PROCESS ON *.* TO 'pitrbench'@'%'; GRANT SELECT ON performance_schema.* TO 'pitrbench'@'%'; SHOW GRANTS FOR 'pitrbench'@'%';" > "$OUT/workload_account_grants.tsv"
sql "$SRC" < "$SEED" > "$OUT/source_seed_restore.log" 2>&1
integrity "$SRC" > "$OUT/seed_integrity.tsv"
[[ "$(cat "$OUT/seed_integrity.tsv")" == "$EXPECTED" ]] || die "Seed integrity check failed."
q "$SRC" "SELECT SUM(bal) FROM benchbase.checking; SELECT SUM(bal) FROM benchbase.savings;" > "$OUT/seed_sums.tsv"
[[ "$(cat "$OUT/seed_sums.tsv")" == $'29991154863\n30002546638' ]] || die "Unexpected seed balance sums."
hash_tables "$SRC" "$OUT/hashes_backup.tsv"
# Keep replay log files small: rotate prior seed/import events away.
q "$SRC" 'FLUSH BINARY LOGS;'

# 2. Consistent full backup + embedded recovery coordinate.
event "full_backup_start"
b0="$(ms)"
docker exec "$SRC" sh -c '
  exec env MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysqldump -uroot \
    --single-transaction --source-data=2 --no-tablespaces \
    --set-gtid-purged=OFF --databases benchbase
' > "$OUT/full_backup.sql" 2> "$OUT/backup.err"
backup_ms=$(( $(ms)-b0 ))
[[ -s "$OUT/full_backup.sql" ]] || die "Empty backup."
sha256sum "$OUT/full_backup.sql" > "$OUT/full_backup.sha256"
python3 - "$OUT/full_backup.sql" > "$OUT/backup_position.tsv" <<'PY'
import re,sys
match=None
with open(sys.argv[1],encoding='utf-8',errors='replace') as f:
    for i,line in enumerate(f):
        if i>250: break
        m=re.search(r"(?:SOURCE|MASTER)_LOG_FILE\s*=\s*'([^']+)'\s*,\s*(?:SOURCE|MASTER)_LOG_POS\s*=\s*(\d+)",line)
        if m:
            match=m
            break
if match is None: raise SystemExit("Missing backup binlog coordinate")
print(match.group(1),match.group(2),sep='\t')
PY
read -r START_FILE START_POS < "$OUT/backup_position.tsv"
validate_pos "$START_FILE" "$START_POS"
[[ "$(position "$SRC")" == "$START_FILE"$'\t'"$START_POS" ]] || die "Source modified between backup snapshot and coordinate check."
event "full_backup_done"

# 3. BenchBase workload after backup. A private config changes ONLY endpoint and
#    credentials; original CR04 workload XML is not modified.
PRIVATE_DIR="$(mktemp -d)"
chmod 700 "$PRIVATE_DIR"
PRIVATE_CONFIG="$PRIVATE_DIR/smallbank_pitr02.xml"
PITR_BB_SECRET="$BB_SECRET" python3 - "$CONFIG" "$PRIVATE_CONFIG" "$SRC_PORT" "$OUT/workload_config_redacted.xml" <<'PYCFG'
import os,sys,xml.etree.ElementTree as ET
from pathlib import Path
src,dst,port,redacted=sys.argv[1:]
tree=ET.parse(src)
r=tree.getroot()
url=r.find('url')
url.text=url.text.strip().replace('jdbc:mysql://localhost:3307/benchbase', f'jdbc:mysql://127.0.0.1:{port}/benchbase',1)
r.find('username').text='pitrbench'
r.find('password').text=os.environ['PITR_BB_SECRET']
tree.write(dst,encoding='utf-8',xml_declaration=True)
Path(dst).chmod(0o600)
r.find('password').text='[REDACTED]'
tree.write(redacted,encoding='utf-8',xml_declaration=True)
PYCFG
event "valid_workload_start"
w0="$(ms)"
echo "BenchBase: 300 s, 100 req/s, one client. Source: $endpoint"
client_rc=0
(
    cd "$BB_HOME"
    exec timeout --signal=TERM --kill-after=15s 1200s "$JAVA" -jar benchbase.jar \
        -b smallbank -c "$PRIVATE_CONFIG" --execute=true -d "$OUT/benchbase"
) > "$OUT/run.log" 2>&1 || client_rc=$?
workload_ms=$(( $(ms)-w0 ))
printf '%s\n' "$client_rc" > "$OUT/benchbase_exit_code.txt"
redact_outputs
rm -f -- "$PRIVATE_CONFIG"
[[ "$client_rc" == 0 ]] || die "BenchBase exit $client_rc. Inspect run.log; no DELETE executed."
# One phase should finish with a complete summary. EXIT alone does not prove
# zero transaction errors or zero aborts: retain their histogram/run log.
python3 - "$OUT" <<'PYSUM'
import json,pathlib,sys,csv
out=pathlib.Path(sys.argv[1])
files=list((out/'benchbase').glob('*.summary.json'))
if len(files)!=1: raise SystemExit("Expected exactly one BenchBase summary; do not inject DELETE.")
d=json.loads(files[0].read_text())
state=str(d.get('Final State',''))
if state!='EXIT': raise SystemExit(f"BenchBase did not finish normally: {state}")
try:
    requests=int(d['Measured Requests'])
    elapsed_s=float(d['Elapsed Time (nanoseconds)'])/1e9
except (KeyError, ValueError, TypeError) as e:
    raise SystemExit(f"Missing/invalid summary fields: {e}")
if requests<=0 or not 295<=elapsed_s<=330:
    raise SystemExit(f"Unexpected measured workload interval: {requests} requests / {elapsed_s} seconds")
with (out/'workload_summary.csv').open('w',newline='') as f:
    w=csv.writer(f)
    w.writerow(['final_state','measured_requests','elapsed_s','throughput_req_s','goodput_req_s'])
    w.writerow([state,requests,elapsed_s,d.get('Throughput (requests/second)',''),d.get('Goodput (requests/second)','')])
print(f"Workload finished: {requests} measured requests; {elapsed_s:.3f} s.")
PYSUM
# Source has a fresh random password, one workload client, loopback binding,
# and no other writers. Check quiescence rather than take a fuzzy snapshot.
[[ "$(q "$SRC" "SELECT COUNT(*) FROM performance_schema.threads WHERE PROCESSLIST_USER='pitrbench';")" == 0 ]] || die "A BenchBase session remains connected."
[[ "$(q "$SRC" "SELECT COUNT(*) FROM information_schema.innodb_trx;")" == 0 ]] || die "An InnoDB transaction remains active."
position "$SRC" > "$OUT/pitr_target_position.tsv"
read -r STOP_FILE STOP_POS < "$OUT/pitr_target_position.tsv"
validate_pos "$STOP_FILE" "$STOP_POS"
[[ "$STOP_FILE" != "$START_FILE" || "$STOP_POS" -gt "$START_POS" ]] || die "No logged workload changes."
event "valid_workload_done"
integrity "$SRC" > "$OUT/integrity_expected.tsv"
[[ "$(cat "$OUT/integrity_expected.tsv")" == "$EXPECTED" ]] || die "Integrity changed before fault."
hash_tables "$SRC" "$OUT/hashes_expected.tsv"
# Accounts should not change in SmallBank; at least one balance table must change.
[[ "$(awk '$1=="accounts"{print $2}' "$OUT/hashes_backup.tsv")" == "$(awk '$1=="accounts"{print $2}' "$OUT/hashes_expected.tsv")" ]] || die "Unexpected change to accounts."
if cmp -s "$OUT/hashes_backup.tsv" "$OUT/hashes_expected.tsv"; then die "Workload did not change logical data."; fi
[[ "$(position "$SRC")" == "$STOP_FILE"$'\t'"$STOP_POS" ]] || die "Source changed while capturing expected data."
event "recovery_point_captured"

# 4. Accidental deletion, isolated source ONLY. Save original good position first.
event "accidental_delete_start"
q "$SRC" "USE benchbase; START TRANSACTION;
DELETE FROM checking ORDER BY custid LIMIT 1000;
SELECT ROW_COUNT();
COMMIT;" > "$OUT/deleted_rows.tsv"
[[ "$(cat "$OUT/deleted_rows.tsv")" == 1000 ]] || die "DELETE did not affect exactly 1000 rows."
position "$SRC" > "$OUT/post_delete_position.tsv"
read -r BAD_FILE BAD_POS < "$OUT/post_delete_position.tsv"
validate_pos "$BAD_FILE" "$BAD_POS"
[[ "$STOP_FILE" != "$BAD_FILE" || "$BAD_POS" -gt "$STOP_POS" ]] || die "No logged mistaken transaction."
integrity "$SRC" > "$OUT/integrity_after_delete.tsv"
[[ "$(cat "$OUT/integrity_after_delete.tsv")" == "$BAD_EXPECTED" ]] || die "Unexpected damage pattern."
event "accidental_delete_committed"
# Inclusive operational elapsed time starts after the damage is verified,
# and includes collecting/exporting binlogs and preparing the restore target.
incident0="$(ms)"
q "$SRC" 'FLUSH BINARY LOGS;'
q "$SRC" 'SHOW BINARY LOGS;' > "$OUT/binlog_inventory.tsv"

# 5. Export the original binary logs. File range includes the mistaken transaction for audit,
#    but the replay payload is bounded strictly before that transaction.
event "binlog_collection_start"
collect0="$(ms)"
files_between(){
    awk -v a="$1" -v b="$2" '$1==a{on=1} on{print $1} $1==b && on{exit}' "$OUT/binlog_inventory.tsv"
}
mapfile -t ALL_FILES < <(files_between "$START_FILE" "$BAD_FILE")
(( ${#ALL_FILES[@]} > 0 )) || die "Binlog range not found."
[[ "${ALL_FILES[0]}" == "$START_FILE" && "${ALL_FILES[-1]}" == "$BAD_FILE" ]] || die "Incomplete binlog range."
for file in "${ALL_FILES[@]}"; do
    [[ "$file" =~ ^binlog\.[0-9]+$ ]] || die "Unexpected log name."
    docker cp "$SRC:/var/lib/mysql/$file" "$OUT/binlogs/$file"
done
(cd "$OUT/binlogs" && sha256sum binlog.*) > "$OUT/binlogs.sha256"
collection_ms=$(( $(ms)-collect0 ))
event "binlog_collection_done"
mapfile -t GOOD_FILES < <(files_between "$START_FILE" "$STOP_FILE")
mapfile -t BAD_FILES < <(files_between "$STOP_FILE" "$BAD_FILE")
[[ "${GOOD_FILES[0]:-}" == "$START_FILE" && "${GOOD_FILES[-1]:-}" == "$STOP_FILE" ]] || die "Invalid good range."
[[ "${BAD_FILES[0]:-}" == "$STOP_FILE" && "${BAD_FILES[-1]:-}" == "$BAD_FILE" ]] || die "Invalid bad range."
for i in "${!GOOD_FILES[@]}"; do GOOD_FILES[i]="/logs/${GOOD_FILES[i]}"; done
for i in "${!BAD_FILES[@]}"; do BAD_FILES[i]="/logs/${BAD_FILES[i]}"; done
binlog(){
    docker run --rm --network none -v "$OUT/binlogs:/logs:ro" "$TOOLS_IMAGE" "$@"
}
# Readable forensic copies are NEVER replayed.
binlog --verify-binlog-checksum --base64-output=DECODE-ROWS -v \
    --start-position="$START_POS" --stop-position="$STOP_POS" "${GOOD_FILES[@]}" \
    > "$OUT/binlog_valid_decoded.txt" 2> "$OUT/binlog_valid_decode.err"
binlog --verify-binlog-checksum --base64-output=DECODE-ROWS -v \
    --start-position="$STOP_POS" --stop-position="$BAD_POS" "${BAD_FILES[@]}" \
    > "$OUT/binlog_bad_decoded.txt" 2> "$OUT/binlog_bad_decode.err"
grep -Fq '### UPDATE `benchbase`.`checking`' "$OUT/binlog_valid_decoded.txt" || die "No expected valid row events."
if grep -Eq '^### (DELETE FROM|INSERT INTO)' "$OUT/binlog_valid_decoded.txt"; then die "Good range contains unexpected row inserts/deletes. Refuse replay."; fi
grep -Fq '### DELETE FROM `benchbase`.`checking`' "$OUT/binlog_bad_decoded.txt" || die "Bad DELETE not found."
# Actual persisted write transactions, not total BenchBase requests.
# mysqlbinlog emits "COMMIT/*!*/;" at the end of Xid events.
write_commits="$(awk '/^#.*[[:space:]]Xid[[:space:]]*=[[:space:]]*[0-9]+/{n++} END {print n+0}' "$OUT/binlog_valid_decoded.txt")"
bad_commits="$(awk '/^#.*[[:space:]]Xid[[:space:]]*=[[:space:]]*[0-9]+/{n++} END {print n+0}' "$OUT/binlog_bad_decoded.txt")"
bad_deletes="$(awk '/^### DELETE FROM `benchbase`\.`checking`/{n++} END {print n+0}' "$OUT/binlog_bad_decoded.txt")"
[[ "$write_commits" -gt 0 ]] || die "No complete logged write transactions in good range."
[[ "$bad_deletes" == 1000 && "$bad_commits" == 1 ]] || die "Bad range must have exactly 1000 deleted rows in one committed transaction."
printf 'logged_write_commits,decoded_bad_delete_rows,bad_write_commits\n%s,%s,%s\n' "$write_commits" "$bad_deletes" "$bad_commits" > "$OUT/binlog_transaction_counts.csv"
# Executable output must keep BINLOG statements (default base64 mode).
event "binlog_export_start"
e0="$(ms)"
binlog --verify-binlog-checksum --disable-log-bin \
    --start-position="$START_POS" --stop-position="$STOP_POS" "${GOOD_FILES[@]}" \
    > "$OUT/replay_valid.sql" 2> "$OUT/replay_export.err"
export_ms=$(( $(ms)-e0 ))
[[ -s "$OUT/replay_valid.sql" ]] || die "Replay payload empty."
sha256sum "$OUT/replay_valid.sql" > "$OUT/replay_valid.sha256"
event "binlog_export_done"

# 6. Recovery into a separate fresh target. Do not start BenchBase or access mysql-db.
event "target_provision_start"
p0="$(ms)"
start_lab "$DST" "$DST_VOL"
provision_ms=$(( $(ms)-p0 ))
event "restore_full_start"
recovery0="$(ms)"
r0="$(ms)"
sha256sum -c "$OUT/full_backup.sha256" > "$OUT/backup_checksum_verification.txt"
sql "$DST" < "$OUT/full_backup.sql" > "$OUT/restore_full.log" 2>&1
restore_ms=$(( $(ms)-r0 ))
bo0="$(ms)"
hash_tables "$DST" "$OUT/hashes_backup_only.tsv"
cmp -s "$OUT/hashes_backup.tsv" "$OUT/hashes_backup_only.tsv" || die "Backup restore not equivalent to original data."
if cmp -s "$OUT/hashes_expected.tsv" "$OUT/hashes_backup_only.tsv"; then die "Backup-only unexpectedly matches workload state."; fi
backup_only_verify_ms=$(( $(ms)-bo0 ))
event "replay_start"
l0="$(ms)"
sha256sum -c "$OUT/replay_valid.sha256" > "$OUT/replay_checksum_verification.txt"
sql "$DST" < "$OUT/replay_valid.sql" > "$OUT/replay_apply.log" 2>&1
replay_ms=$(( $(ms)-l0 ))
restore_replay_ms=$(( $(ms)-recovery0 ))
event "verification_start"
v0="$(ms)"
integrity "$DST" > "$OUT/integrity_recovered.tsv"
hash_tables "$DST" "$OUT/hashes_recovered.tsv"
q "$DST" 'CHECK TABLE benchbase.accounts, benchbase.checking, benchbase.savings;' > "$OUT/check_table.tsv"
integrity_result=FAIL
valid_result=FAIL
hash_result=FAIL
table_result=FAIL
[[ "$(cat "$OUT/integrity_recovered.tsv")" == "$EXPECTED" ]] && integrity_result=PASS
# Full-data comparison plus a demonstrably different backup-only state.
if cmp -s "$OUT/hashes_expected.tsv" "$OUT/hashes_recovered.tsv" && ! cmp -s "$OUT/hashes_backup_only.tsv" "$OUT/hashes_recovered.tsv"; then valid_result=PASS; fi
cmp -s "$OUT/hashes_expected.tsv" "$OUT/hashes_recovered.tsv" && hash_result=PASS
if [[ "$(awk -F'\t' '$3=="status" && $4=="OK" {n++} END {print n+0}' "$OUT/check_table.tsv")" == 3 ]]; then table_result=PASS; fi
verify_ms=$(( $(ms)-v0 ))
pitr_recovery_ms=$(( $(ms)-recovery0 ))
incident_to_verified_ms=$(( $(ms)-incident0 ))
replay_bytes="$(stat -c %s "$OUT/replay_valid.sql")"
binlog_bytes="$(python3 - "$OUT/binlogs" <<'PYBYTES'
import pathlib,sys
print(sum(p.stat().st_size for p in pathlib.Path(sys.argv[1]).glob('binlog.*')))
PYBYTES
)"
verdict=FAIL
if [[ "$integrity_result $valid_result $hash_result $table_result" == 'PASS PASS PASS PASS' ]]; then verdict=PASS; fi
printf 'scenario,backup_ms,binlog_collection_ms,replay_payload_ms,target_provision_ms,restore_ms,replay_ms,restore_replay_elapsed_ms,verification_ms,pitr_recovery_ms,deleted_rows,integrity,valid_changes,table_hashes,check_table,result,workload_ms,backup_only_verification_ms,incident_to_verified_ms,logged_write_commits,replay_bytes,collected_binlog_bytes\n' > "$OUT/pitr_result.csv"
printf 'PITR02,%s,%s,%s,%s,%s,%s,%s,%s,%s,1000,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s\n' "$backup_ms" "$collection_ms" "$export_ms" "$provision_ms" "$restore_ms" "$replay_ms" "$restore_replay_ms" "$verify_ms" "$pitr_recovery_ms" "$integrity_result" "$valid_result" "$hash_result" "$table_result" "$verdict" "$workload_ms" "$backup_only_verify_ms" "$incident_to_verified_ms" "$write_commits" "$replay_bytes" "$binlog_bytes" >> "$OUT/pitr_result.csv"
if [[ "$verdict" == PASS ]]; then event "recovery_verified"; else event "verification_failed"; fi
echo "Backup coordinate: $START_FILE:$START_POS"
echo "Recovery target:   $STOP_FILE:$STOP_POS"
echo "After bad DELETE:  $BAD_FILE:$BAD_POS"
cat "$OUT/pitr_result.csv"
[[ "$verdict" == PASS ]] || die "PITR verification failed; see integrity and hashes."
echo "PASS: all three tables match their post-workload, pre-DELETE state; bad DELETE excluded."
