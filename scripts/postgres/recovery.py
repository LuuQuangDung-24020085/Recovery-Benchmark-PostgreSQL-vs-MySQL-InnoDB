#!/usr/bin/env python3
"""Real PostgreSQL recovery experiments via Docker CLI; Python stdlib only."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
import uuid

ROOT = Path(__file__).resolve().parents[2]
INITIAL_BALANCE = 1_000_000_000


def utc():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def identifier(value):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value):
        raise ValueError("Unsafe SQL/resource identifier")
    return value


def writer_name(schema):
    name = "writer_" + identifier(schema)
    if len(name) > 63:
        raise ValueError("Writer application_name would be truncated")
    return name


def smallbank_valid(snapshot):
    tables = [snapshot[t] for t in ("accounts", "checking", "savings")]
    return (tables[0]["rows"] > 0 and len({t["rows"] for t in tables}) == 1
            and snapshot["orphan_checking"] == snapshot["orphan_savings"] == 0
            and all(t["null_custid"] == 0 for t in tables)
            and tables[0]["null_name"] == tables[1]["null_balance"] == tables[2]["null_balance"] == 0)


def assess(state, acknowledged):
    """Only externally recorded ACKs count as confirmed commits."""
    present = set(state["seqs"])
    ack = set(acknowledged)
    count = len(present)
    balances = {int(k): int(v) for k, v in state["balances"].items()}
    invariant = balances == {1: INITIAL_BALANCE - count, 2: count}
    return {
        "acknowledged_count": len(ack),
        "recovered_count": count,
        "missing_acknowledged": sorted(ack - present),
        "present_without_recorded_ack": sorted(present - ack),
        "atomic_transfer_invariant": invariant,
        "passed": not (ack - present) and invariant,
        "rpo_confirmed_lost_transactions": len(ack - present),
        "rpo_scope": "Only this experiment's externally acknowledged transactions; no claim for all BenchBase transactions or wall-clock RPO.",
    }


class Lab:
    def __init__(self, args, out):
        self.args, self.out = args, Path(out)
        self.docker_cli = getattr(args, 'docker_cli', 'docker')
        self.container = args.container
        self.user = self.database = self.image = self.archive_volume = None

    def docker(self, *args, input=None, timeout=60):
        try:
            result = subprocess.run([self.docker_cli, *map(str, args)], input=input,
                                    capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Docker command timed out after {timeout}s: {args[0]}") from exc
        if result.returncode:
            # Commands never contain passwords; secrets are consumed inside the container.
            raise RuntimeError(f"docker {args[0]} failed: {result.stderr.strip() or result.stdout.strip()}")
        return result.stdout.strip()

    def sql(self, sql, container=None, timeout=60):
        return self.docker("exec", "-i", container or self.container, "psql", "-X", "-qAt",
                           "-v", "ON_ERROR_STOP=1", "-U", self.user, "-d", self.database,
                           input=sql, timeout=timeout)

    def preflight(self):
        self.docker("info", "--format", "{{.ServerVersion}}")
        info = json.loads(self.docker("inspect", self.container))[0]
        if not info["State"]["Running"]:
            raise RuntimeError("Source container must already be running; run docker compose up -d --build postgres")
        env = dict(item.split("=", 1) for item in info["Config"]["Env"] if "=" in item)
        self.user = env.get("POSTGRES_USER", "postgres")
        self.database = env.get("POSTGRES_DB", self.user)
        # An immutable local image ID makes source/restore versions identical.
        self.image = info["Image"]
        mounts = {m["Destination"]: m for m in info["Mounts"]}
        archive = mounts.get("/wal-archive", {})
        if archive.get("Type") != "volume":
            raise RuntimeError("Expected named WAL archive volume mounted at /wal-archive")
        self.archive_volume = archive["Name"]
        data = mounts.get("/var/lib/postgresql/data", {})
        self.source_data_volume = data.get("Name")
        self.uid = self.docker("exec", self.container, "id", "-u", "postgres")
        self.gid = self.docker("exec", self.container, "id", "-g", "postgres")
        settings = json.loads(self.sql("""
SELECT json_build_object('version',version(),'version_num',current_setting('server_version_num'),
 'wal_level',current_setting('wal_level'),'archive_mode',current_setting('archive_mode'),
 'archive_command',current_setting('archive_command'),'archive_timeout',current_setting('archive_timeout'),
 'fsync',current_setting('fsync'),'synchronous_commit',current_setting('synchronous_commit'),
 'full_page_writes',current_setting('full_page_writes'),
 'track_activities',current_setting('track_activities'),
 'checkpoint_timeout',current_setting('checkpoint_timeout'),'max_wal_size',current_setting('max_wal_size'),
 'data_checksums',current_setting('data_checksums'),'in_recovery',pg_is_in_recovery(),
 'lsn',pg_current_wal_lsn(), 'archiver',(SELECT row_to_json(a) FROM pg_stat_archiver a),
 'checkpointer',(SELECT row_to_json(c) FROM pg_stat_checkpointer c));
"""))
        for key in ("archive_mode", "fsync", "synchronous_commit", "full_page_writes", "track_activities"):
            if settings[key] != "on":
                raise RuntimeError(f"Required setting {key}=on, got {settings[key]}")
        if int(settings["version_num"]) // 10000 != 17 or settings["in_recovery"]:
            raise RuntimeError("Expected writable PostgreSQL 17 source")
        if settings["wal_level"] not in ("replica", "logical"):
            raise RuntimeError("wal_level must support archive recovery")
        if self.sql("SELECT count(*) FROM pg_tablespace WHERE spcname NOT IN ('pg_default','pg_global');") != "0":
            raise RuntimeError("Custom tablespaces need explicit mappings; this runner handles default tablespaces only")
        if self.sql("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND backend_type='client backend';") != "0":
            raise RuntimeError("Close BenchBase and other database clients first for reproducible snapshots")
        dataset = self.smallbank()
        save(self.out / "smallbank-preflight.json", dataset)
        if not smallbank_valid(dataset):
            raise RuntimeError("SmallBank initial row-count, NULL or orphan checks failed; see smallbank-preflight.json")
        save(self.out / "preflight.json", {
            "observed_at": utc(), "container": self.container, "image_id": self.image,
            "wal_volume": self.archive_volume, "source_data_volume": self.source_data_volume,
            "settings": settings,
        })
        return settings

    def setup(self, schema):
        identifier(schema)
        self.sql(f"""BEGIN;
CREATE SCHEMA {schema};
CREATE TABLE {schema}.accounts(id integer PRIMARY KEY, balance bigint NOT NULL);
INSERT INTO {schema}.accounts VALUES(1,{INITIAL_BALANCE}),(2,0);
CREATE TABLE {schema}.journal(seq integer PRIMARY KEY, tag text NOT NULL);
COMMIT;""")

    def transfer(self, schema, seq, delay=0):
        identifier(schema)
        self.sql(f"""SET application_name='{writer_name(schema)}';
BEGIN;
UPDATE {schema}.accounts SET balance=balance-1 WHERE id=1;
SELECT pg_sleep({float(delay)});
UPDATE {schema}.accounts SET balance=balance+1 WHERE id=2;
INSERT INTO {schema}.journal VALUES({int(seq)},'transfer_{int(seq)}');
COMMIT;""", timeout=30)

    def observe_writer(self, schema):
        # stdin psql submits separate statements. Identify the connection, not a
        # later INSERT that cannot be the active query while pg_sleep is running.
        answer = self.sql(f"""SELECT row_to_json(w) FROM (
SELECT pid,application_name,state,wait_event_type,wait_event,xact_start,query
FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid()
AND application_name='{writer_name(schema)}' AND state='active'
AND wait_event_type='Timeout' AND wait_event='PgSleep'
ORDER BY pid LIMIT 1) w;""")
        return json.loads(answer) if answer else None

    def state(self, schema, container=None):
        identifier(schema)
        return json.loads(self.sql(f"""BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT json_build_object('seqs',COALESCE((SELECT json_agg(seq ORDER BY seq) FROM {schema}.journal),'[]'::json),
 'balances',(SELECT json_object_agg(id,balance ORDER BY id) FROM {schema}.accounts));
COMMIT;""", container))

    def smallbank(self, container=None):
        columns = json.loads(self.sql("""SELECT COALESCE(json_object_agg(table_name, names), '{}'::json)
FROM (SELECT table_name,json_agg(column_name ORDER BY ordinal_position) AS names
FROM information_schema.columns WHERE table_schema='public'
AND table_name IN ('accounts','checking','savings') GROUP BY table_name) c;""", container))
        values = {"accounts": "name"}
        for table in ("accounts", "checking", "savings"):
            required = {"custid", "name"} if table == "accounts" else {"custid"}
            if not required.issubset(columns.get(table, [])):
                raise RuntimeError(f"Missing required SmallBank columns in public.{table}")
            if table != "accounts":
                matches = [name for name in ("bal", "balance") if name in columns[table]]
                if len(matches) != 1:
                    raise RuntimeError(f"Expected one balance column (bal or balance) in public.{table}")
                values[table] = matches[0]
        # All three tables, NULL counts and orphan checks use one MVCC snapshot.
        chunks, fields = [], []
        for table in ("accounts", "checking", "savings"):
            value = values[table]
            # Stable evidence field names regardless of physical column spelling.
            null_label = "name" if table == "accounts" else "balance"
            chunks.append(f"""{table}_chunks AS (
 SELECT custid/10000 AS bucket,count(*) AS n,
 count(*) FILTER (WHERE custid IS NULL) AS null_custid,
 count(*) FILTER (WHERE {value} IS NULL) AS null_value,
 md5(string_agg(row_to_json(t)::text,E'\\n' ORDER BY custid)) AS digest
 FROM public.{table} t GROUP BY custid/10000
)""")
            fields.append(f"""'{table}',(SELECT json_build_object('rows',COALESCE(sum(n),0),
 'null_custid',COALESCE(sum(null_custid),0),'null_{null_label}',COALESCE(sum(null_value),0),
 'md5_ordered_chunks',md5(COALESCE(string_agg(digest,'' ORDER BY bucket),''))) FROM {table}_chunks)""")
        fields.extend([
            "'orphan_checking',(SELECT count(*) FROM public.checking c LEFT JOIN public.accounts a USING(custid) WHERE a.custid IS NULL)",
            "'orphan_savings',(SELECT count(*) FROM public.savings s LEFT JOIN public.accounts a USING(custid) WHERE a.custid IS NULL)",
        ])
        query = ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\nWITH " + ",\n".join(chunks)
                 + "\nSELECT json_build_object(" + ",\n".join(fields) + ");\nCOMMIT;")
        return json.loads(self.sql(query, container, timeout=300))

    def archive_marker(self, label):
        marker = json.loads(self.sql(f"SELECT json_build_object('lsn',lsn,'wal',pg_walfile_name(lsn),'created_at_observed',clock_timestamp()) FROM (SELECT pg_create_restore_point('{identifier(label)}') AS lsn) p;"))
        self.sql("SELECT pg_switch_wal();")
        end = time.monotonic() + self.args.timeout
        while time.monotonic() < end:
            try:
                self.docker("exec", self.container, "test", "-s", "/wal-archive/" + marker["wal"])
                # Compare bytes as well as file existence, through the configured archive_command.
                self.docker("exec", self.container, "sh", "-c",
                            'cmp -s "$PGDATA/pg_wal/$1" "/wal-archive/$1"', "archive-check", marker["wal"])
                marker["archive_verified_at"] = utc()
                marker["archiver"] = json.loads(self.sql("SELECT row_to_json(a) FROM pg_stat_archiver a;"))
                return marker
            except RuntimeError:
                time.sleep(0.5)
        raise RuntimeError("Timed out waiting for the restore-point WAL segment to archive and match")

    def logs(self, container=None):
        name = container or self.container
        try:
            p = subprocess.run([self.docker_cli, "logs", "--timestamps", "--tail", "10000", name],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            if p.returncode:
                raise RuntimeError(p.stderr.strip() or "docker logs failed")
            (self.out / ("restore-server.log" if container else "source-server.log")).write_text(p.stdout + p.stderr, encoding="utf-8")
        except Exception as exc:
            filename = "restore-log-capture-error.txt" if container else "source-log-capture-error.txt"
            (self.out / filename).write_text(str(exc), encoding="utf-8")

    def wait_query(self, container, schema):
        end = time.monotonic() + self.args.timeout
        while time.monotonic() < end:
            try:
                # A real table query, and promotion completed (not merely pg_isready).
                answer = json.loads(self.sql(f"SELECT json_build_object('in_recovery',pg_is_in_recovery(),'count',(SELECT count(*) FROM {identifier(schema)}.journal));", container, timeout=10))
                if not answer["in_recovery"]:
                    return {"completed_at": utc(), "answer": answer}
            except (RuntimeError, json.JSONDecodeError):
                pass
            time.sleep(0.25)
        raise RuntimeError(f"No successful promoted table-query probe in {self.args.timeout}s")

    def backup(self, backup_dir):
        remote = "/tmp/recovery_base_" + uuid.uuid4().hex
        started = utc()
        phase_clock = time.monotonic()
        output = self.docker("exec", "-u", "postgres", self.container, "sh", "-c",
            'export PGPASSWORD="$POSTGRES_PASSWORD"; exec pg_basebackup -h 127.0.0.1 -U "$POSTGRES_USER" -D "$1" -Fp -Xs --checkpoint=fast',
            "basebackup", remote, timeout=self.args.backup_timeout)
        backup_seconds = time.monotonic() - phase_clock
        phase_clock = time.monotonic()
        verified = self.docker("exec", "-u", "postgres", self.container, "pg_verifybackup", remote,
                               timeout=self.args.backup_timeout)
        source_verify_seconds = time.monotonic() - phase_clock
        backup_dir = Path(backup_dir).resolve()
        if backup_dir.exists():
            raise RuntimeError("Backup destination already exists; refusing overwrite")
        backup_dir.parent.mkdir(parents=True, exist_ok=True)
        phase_clock = time.monotonic()
        self.docker("cp", f"{self.container}:{remote}", str(backup_dir), timeout=self.args.backup_timeout)
        host_copy_seconds = time.monotonic() - phase_clock
        manifest = backup_dir / "backup_manifest"
        if not manifest.is_file() or not (backup_dir / "backup_label").is_file():
            raise RuntimeError("Copied backup is missing manifest or label")
        phase_clock = time.monotonic()
        host_verified = self.docker("run", "--rm", "--network", "none", "--user", "0:0",
                                   "--mount", f"type=bind,source={backup_dir},target=/base,readonly",
                                   self.image, "pg_verifybackup", "/base", timeout=self.args.backup_timeout)
        host_verify_seconds = time.monotonic() - phase_clock
        (self.out / "backup_manifest.json").write_bytes(manifest.read_bytes())
        metadata = {"started_at": started, "completed_at": utc(), "path": str(backup_dir),
                    "basebackup_seconds": backup_seconds, "source_verify_seconds": source_verify_seconds,
                    "host_copy_seconds": host_copy_seconds, "host_verify_seconds": host_verify_seconds,
                    "backup_size_bytes": sum(p.stat().st_size for p in backup_dir.rglob('*') if p.is_file()),
                    "container_backup_path": remote, "pg_basebackup_output": output,
                    "pg_verifybackup_output": verified,
                    "host_copy_pg_verifybackup_output": host_verified,
                    "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                    "checkpoint_policy": "fast, before PITR workload; do not compare this with untuned baseline"}
        save(self.out / "backup.json", metadata)
        return metadata


def append_ack(file, seq):
    file.write(json.dumps({"seq": seq, "ack_recorded_at": utc()}) + "\n")
    file.flush()
    os.fsync(file.fileno())


def writer_check(lab, schema):
    """Integration probe: real SQL and pg_stat_activity, no crash or deletes."""
    lab.setup(schema)
    errors = []

    def writer():
        try:
            lab.transfer(schema, 1, 3)
        except Exception as exc:
            errors.append(str(exc))

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    observed = None
    try:
        deadline = time.monotonic() + lab.args.timeout
        while time.monotonic() < deadline and thread.is_alive():
            observed = lab.observe_writer(schema)
            if observed:
                break
            time.sleep(0.05)
    finally:
        thread.join(timeout=35)
    if thread.is_alive() or errors:
        raise RuntimeError("Writer integration probe failed: " + str(errors))
    if not observed:
        raise RuntimeError("Real writer was never observed in PgSleep")
    save(lab.out / "inflight-observation.json", {"observed_at": utc(), "writer": observed})
    state = lab.state(schema)
    save(lab.out / "recovered-state.json", state)
    return {"scenario": "writer-check", "schema": schema, "writer": observed,
            "note": "Real transaction visibility check only; no fault injection or recovery measured", **assess(state, [1])}


def crash(lab, schema):
    lab.setup(schema)
    before = lab.smallbank()
    save(lab.out / "smallbank-before.json", before)
    save(lab.out / "initial-state.json", lab.state(schema))
    stop = threading.Event()
    acknowledged, errors = [], []

    def writer():
        with (lab.out / "commit-acks.jsonl").open("x", encoding="utf-8") as journal:
            seq = 1
            while not stop.is_set():
                try:
                    lab.transfer(schema, seq, 0.5)
                    append_ack(journal, seq)
                    acknowledged.append(seq)
                    seq += 1
                except Exception as exc:
                    errors.append(str(exc))
                    break

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    fault_started = False
    try:
        deadline = time.monotonic() + lab.args.timeout
        while len(acknowledged) < lab.args.transactions:
            if errors or not thread.is_alive():
                raise RuntimeError("Workload stopped before crash: " + str(errors))
            if time.monotonic() >= deadline:
                raise RuntimeError("Timed out waiting for acknowledged workload")
            time.sleep(0.05)
        # Observe an in-flight transaction instead of killing an idle instance.
        observation = lab.observe_writer(schema)
        while not observation:
            if errors or time.monotonic() >= deadline:
                raise RuntimeError("No in-flight transfer observed before fault")
            time.sleep(0.02)
            observation = lab.observe_writer(schema)
        save(lab.out / "inflight-observation.json", {
            "observed_at": utc(), "schema": schema,
            "writer": observation,
            "condition": "active transfer observed sleeping between debit and credit; Docker invocation adds delay before actual kill",
        })
        fault_time, clock = utc(), time.monotonic()
        save(lab.out / "fault.json", {"requested_at": fault_time, "type": "docker kill --signal=KILL", "schema": schema})
        fault_started = True
        lab.docker("kill", "--signal=KILL", lab.container)
        stop.set()
        thread.join(timeout=35)
        if thread.is_alive():
            raise RuntimeError("Workload process did not stop after crash")
        lab.docker("start", lab.container)
        probe = lab.wait_query(lab.container, schema)
        elapsed = time.monotonic() - clock
        state = lab.state(schema)
        after = lab.smallbank()
        save(lab.out / "recovered-state.json", state)
        save(lab.out / "smallbank-after.json", after)
        assessment = assess(state, acknowledged)
        assessment["smallbank_unchanged"] = before == after
        assessment["passed"] &= before == after and smallbank_valid(before) and smallbank_valid(after)
        return {"scenario": "crash", "schema": schema, "fault_requested_at": fault_time,
                "probe": probe, "rto_seconds": elapsed,
                "rto_definition": "Before docker kill invocation to successful promoted table query, including restart and writer termination wait",
                "workload": "Instrumented atomic transfers in isolated schema, NOT a BenchBase load benchmark",
                "workload_errors_at_fault": errors, **assessment}
    finally:
        stop.set()
        thread.join(timeout=35)
        if fault_started:
            # Leave the original source running even if a post-crash check failed.
            try:
                lab.docker("start", lab.container)
            except RuntimeError:
                pass
        lab.logs()


def pitr(lab, schema, run_id, smallbank_workload=None):
    lab.setup(schema)
    base = lab.backup(ROOT / "backups" / "postgres" / run_id / "base")
    save(lab.out / "base-state.json", lab.state(schema))
    with (lab.out / "commit-acks.jsonl").open("x", encoding="utf-8") as ack_file:
        for seq in range(1, lab.args.transactions + 1):
            lab.transfer(schema, seq)
            append_ack(ack_file, seq)
        if smallbank_workload is not None:
            smallbank_workload(lab)
        target_state = lab.state(schema)
        smallbank_target = lab.smallbank()
        target_name = identifier("before_delete_" + uuid.uuid4().hex[:12])
        target = lab.archive_marker(target_name)
        target["name"] = target_name
        save(lab.out / "target.json", target)
        save(lab.out / "target-state.json", target_state)
        save(lab.out / "smallbank-target.json", smallbank_target)
        # A legitimate post-target commit must also be absent after PITR.
        lab.transfer(schema, lab.args.transactions + 1)
        append_ack(ack_file, lab.args.transactions + 1)
        if smallbank_workload is None:
            fault_table = schema + ".journal"
            expected_deleted = lab.args.transactions
            deleted = lab.sql(f"WITH deleted AS (DELETE FROM {schema}.journal WHERE seq<={lab.args.transactions} RETURNING seq) SELECT count(*) FROM deleted;")
        else:
            fault_table = "public.checking"
            expected_deleted = 100
            original_rows = lab.sql("SELECT COALESCE(json_agg(c), '[]'::json) FROM (SELECT * FROM public.checking WHERE custid BETWEEN 1 AND 100 ORDER BY custid) c;")
            if len(json.loads(original_rows)) != expected_deleted:
                raise RuntimeError("Expected exactly 100 checking rows before DELETE")
            # Save before fault so the wrapper can repair the source after validation or failure.
            (lab.out / "checking-before-delete.json").write_text(original_rows, encoding="utf-8")
            deleted = lab.sql("WITH deleted AS (DELETE FROM public.checking WHERE custid BETWEEN 1 AND 100 RETURNING custid) SELECT count(*) FROM deleted;")
        if int(deleted) != expected_deleted:
            raise RuntimeError("Fault injection did not delete the expected experiment rows")
    save(lab.out / "fault.json", {"delete_committed_at": utc(), "deleted_rows": int(deleted),
                                  "table": fault_table, "scope": "Dedicated experiment table" if smallbank_workload is None else "Committed DELETE of 100 SmallBank checking rows"})
    if smallbank_workload is not None:
        damaged = lab.smallbank()
        save(lab.out / "smallbank-damaged.json", damaged)
        if damaged["checking"]["rows"] != smallbank_target["checking"]["rows"] - expected_deleted:
            raise RuntimeError("SmallBank source does not show expected deletion")
    save(lab.out / "damaged-source-state.json", lab.state(schema))
    # Archive after the destructive commit too, so available WAL extends past target.
    after_fault = lab.archive_marker(identifier("after_delete_" + uuid.uuid4().hex[:12]))
    save(lab.out / "after-fault-archive.json", after_fault)
    volume = "pg-recovery-" + run_id
    restore_container = "pg-restore-" + run_id
    lab.restore_container = restore_container
    if volume == lab.source_data_volume or volume == lab.archive_volume:
        raise RuntimeError("Restore volume must be distinct from all source volumes")
    save(lab.out / "restore-resources.json", {"container": restore_container, "volume": volume,
        "wal_volume": lab.archive_volume, "backup": base["path"], "network": "none", "ports": "none"})
    clock, restore_start = time.monotonic(), utc()
    # Resource names contain a UUID; still refuse unexpected existing resources.
    existing = lab.docker("volume", "ls", "--format", "{{.Name}}").splitlines()
    containers = lab.docker("ps", "-a", "--format", "{{.Names}}").splitlines()
    if volume in existing or restore_container in containers:
        raise RuntimeError("Restore resource already exists; refusing reuse")
    lab.docker("volume", "create", volume)
    copy_clock = time.monotonic()
    verified_copy = lab.docker("run", "--rm", "--network", "none", "--user", "0:0",
               "--mount", f"type=bind,source={base['path']},target=/base,readonly",
               "--mount", f"type=volume,source={volume},target=/target", lab.image,
               "sh", "-c", 'test -z "$(ls -A /target)" && cp -a /base/. /target/ && pg_verifybackup /target && touch /target/recovery.signal && chown -R "$1:$2" /target && chmod 700 /target',
               "restore-copy", lab.uid, lab.gid, timeout=lab.args.backup_timeout)
    restore_copy_seconds = time.monotonic() - copy_clock
    save(lab.out / "restore-copy-verification.json", {"verified_at": utc(), "output": verified_copy,
         "scope": "pg_verifybackup on copied restore volume before recovery.signal and server startup"})
    try:
        replay_clock = time.monotonic()
        lab.docker("run", "-d", "--name", restore_container, "--network", "none", "--restart", "no",
                   "--mount", f"type=volume,source={volume},target=/var/lib/postgresql/data",
                   "--mount", f"type=volume,source={lab.archive_volume},target=/wal-archive,readonly",
                   lab.image, "postgres", "-c", "archive_mode=off", "-c", "hot_standby=off",
                   "-c", "restore_command=cp /wal-archive/%f %p", "-c", f"recovery_target_name={target_name}",
                   "-c", "recovery_target_timeline=current", "-c", "recovery_target_action=promote")
        probe = lab.wait_query(restore_container, schema)
        startup_replay_probe_seconds = time.monotonic() - replay_clock
        elapsed = time.monotonic() - clock
        recovered = lab.state(schema, restore_container)
        smallbank_restored = lab.smallbank(restore_container)
        save(lab.out / "recovered-state.json", recovered)
        save(lab.out / "smallbank-restored.json", smallbank_restored)
        assessment = assess(recovered, range(1, lab.args.transactions + 1))
        assessment["target_state_matches"] = recovered == target_state
        assessment["smallbank_target_matches"] = smallbank_restored == smallbank_target
        assessment["post_target_commit_absent"] = lab.args.transactions + 1 not in recovered["seqs"]
        assessment["passed"] &= (assessment["target_state_matches"] and assessment["smallbank_target_matches"]
                                 and assessment["post_target_commit_absent"] and smallbank_valid(smallbank_target)
                                 and smallbank_valid(smallbank_restored))
        return {"scenario": "pitr" if smallbank_workload is None else "smallbank-pitr", "schema": schema, "restore_started_at": restore_start,
                "target": target, "probe": probe, "rto_seconds": elapsed,
                "restore_copy_and_verify_seconds": restore_copy_seconds,
                "startup_replay_probe_seconds": startup_replay_probe_seconds,
                "rto_definition": "Restore start before volume creation and base copy to successful promoted table query; backup creation excluded",
                "intentional_post_target_acknowledged_transactions_excluded": 1,
                "rpo_note": "Target-relative validation; excluding post-target commits is intended PITR behavior, not unexplained data loss",
                **assessment}
    finally:
        lab.logs(restore_container)
        lab.logs()


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("scenario", choices=["preflight", "writer-check", "backup", "crash", "pitr", "all"])
    p.add_argument("--container", default="dbms-postgres")
    p.add_argument("--transactions", type=int, default=20, help="Minimum externally acknowledged transfers before fault")
    p.add_argument("--timeout", type=int, default=180, help="Seconds per readiness/archive/workload wait")
    p.add_argument("--backup-timeout", type=int, default=1800)
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    if not 1 <= args.transactions <= 10000 or args.timeout < 10 or args.backup_timeout < 10:
        raise SystemExit("transactions must be 1..10000; timeouts must be >=10 seconds")
    scenarios = ["crash", "pitr"] if args.scenario == "all" else [args.scenario]
    for scenario in scenarios:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:10]
        category = {"crash": "crash-recovery", "pitr": "pitr"}.get(scenario, "setup")
        out = ROOT / "experiments" / category / "postgres" / run_id
        out.mkdir(parents=True, exist_ok=False)
        schema = "recovery_" + uuid.uuid4().hex[:16]
        lab = Lab(args, out)
        runner_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        save(out / "run.json", {"started_at": utc(), "scenario": scenario, "schema": schema,
                                "transactions": args.transactions, "container": args.container,
                                "runner_sha256": runner_sha})
        try:
            print(f"[{scenario}] Preflight; evidence: {out}", flush=True)
            lab.preflight()
            if scenario == "writer-check":
                result = writer_check(lab, schema)
            elif scenario == "crash":
                result = crash(lab, schema)
            elif scenario == "pitr":
                result = pitr(lab, schema, run_id)
            elif scenario == "backup":
                result = {"scenario": scenario, "passed": True, "backup": lab.backup(ROOT / "backups" / "postgres" / run_id / "base")}
            else:
                result = {"scenario": scenario, "passed": True}
            result["completed_at"] = utc()
            result["runner_sha256"] = runner_sha
            save(out / "result.json", result)
            print(json.dumps(result, indent=2, ensure_ascii=False), flush=True)
            if not result["passed"]:
                return 1
        except Exception as exc:
            if lab.user:
                lab.logs()
                if getattr(lab, "restore_container", None):
                    lab.logs(lab.restore_container)
            save(out / "result.json", {"scenario": scenario, "passed": False, "status": "failed_or_blocked",
                                       "error": str(exc), "observed_at": utc(), "runner_sha256": runner_sha})
            print(f"FAILED/BLOCKED: {exc}\nEvidence: {out}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
