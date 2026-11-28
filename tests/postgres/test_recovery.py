"""Offline safety/orchestration tests. These do NOT prove PostgreSQL recovery."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest

MODULE = Path(__file__).resolve().parents[2] / "scripts/postgres/recovery.py"
spec = importlib.util.spec_from_file_location("recovery", MODULE)
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


def state(seqs, balance_count=None):
    seqs = list(seqs)
    count = len(seqs) if balance_count is None else balance_count
    return {"seqs": seqs, "balances": {"1": recovery.INITIAL_BALANCE - count, "2": count}}


def smallbank_snapshot():
    return {"accounts": {"rows": 1000000, "null_custid": 0, "null_name": 0, "md5_ordered_chunks": "unchanged"},
            "checking": {"rows": 1000000, "null_custid": 0, "null_balance": 0, "md5_ordered_chunks": "unchanged"},
            "savings": {"rows": 1000000, "null_custid": 0, "null_balance": 0, "md5_ordered_chunks": "unchanged"},
            "orphan_checking": 0, "orphan_savings": 0}


class FakePitrLab:
    def __init__(self, out, corrupt_restore=False):
        self.out = Path(out)
        self.args = SimpleNamespace(transactions=3, backup_timeout=30)
        self.container, self.image = "source", "sha256:immutable-image"
        self.archive_volume, self.source_data_volume = "source-wal", "source-data"
        self.uid = self.gid = "999"
        self.current = state([])
        self.commands = []
        self.target = None
        self.corrupt_restore = corrupt_restore

    def setup(self, schema):
        recovery.identifier(schema)

    def backup(self, path):
        self.backup_state = copy.deepcopy(self.current)
        return {"path": str(Path(path).resolve())}

    def transfer(self, schema, seq):
        self.current["seqs"].append(seq)
        self.current["balances"]["1"] -= 1
        self.current["balances"]["2"] += 1

    def state(self, schema, container=None):
        if container:
            if self.corrupt_restore:
                return state([1, 2])
            return copy.deepcopy(self.target)
        return copy.deepcopy(self.current)

    def smallbank(self, container=None):
        return smallbank_snapshot()

    def archive_marker(self, name):
        if self.target is None:
            self.target = copy.deepcopy(self.current)
        return {"lsn": "0/123", "wal": "000000010000000000000001"}

    def sql(self, sql):
        if "DELETE FROM" not in sql:
            raise AssertionError("Unexpected statement")
        deleted = len([n for n in self.current["seqs"] if n <= self.args.transactions])
        self.current["seqs"] = [n for n in self.current["seqs"] if n > self.args.transactions]
        return str(deleted)

    def docker(self, *args, **kwargs):
        self.commands.append(args)
        return ""

    def wait_query(self, container, schema):
        return {"answer": {"in_recovery": False, "count": 3}}

    def logs(self, container=None):
        pass


class RecoveryTests(unittest.TestCase):
    def test_crash_thread_ack_capture_restart_and_atomicity(self):
        class FakeCrashLab(FakePitrLab):
            def __init__(self, out):
                super().__init__(out)
                self.args = SimpleNamespace(transactions=2, timeout=10)
                self.pending = threading.Event()
                self.killed = threading.Event()

            def transfer(self, schema, seq, delay=0):
                if seq <= 2:
                    return super().transfer(schema, seq)
                self.pending.set()
                if not self.killed.wait(5):
                    raise RuntimeError("Test failed to inject crash")
                raise RuntimeError("connection lost during transaction")

            def observe_writer(self, schema):
                return {"pid": 123, "application_name": recovery.writer_name(schema),
                        "query": "SELECT pg_sleep(0.5);", "wait_event": "PgSleep"} if self.pending.is_set() else None

            def docker(self, *args, **kwargs):
                self.commands.append(args)
                if args[0] == "kill":
                    self.killed.set()
                return ""

        with tempfile.TemporaryDirectory() as directory:
            lab = FakeCrashLab(directory)
            result = recovery.crash(lab, "recovery_test")
            self.assertTrue(result["passed"])
            self.assertEqual(result["acknowledged_count"], 2)
            self.assertEqual(result["recovered_count"], 2)
            self.assertEqual(result["rpo_confirmed_lost_transactions"], 0)
            self.assertIn(("kill", "--signal=KILL", "source"), lab.commands)
            self.assertIn(("start", "source"), lab.commands)
            self.assertTrue((Path(directory) / "commit-acks.jsonl").is_file())
            self.assertTrue(result["workload_errors_at_fault"])

    def test_confirmed_commit_loss_is_detected(self):
        result = recovery.assess(state([1, 2]), [1, 2, 3])
        self.assertFalse(result["passed"])
        self.assertEqual(result["missing_acknowledged"], [3])
        self.assertEqual(result["rpo_confirmed_lost_transactions"], 1)

    def test_uncertain_commit_is_not_misclassified_as_loss(self):
        result = recovery.assess(state([1, 2, 3]), [1, 2])
        self.assertTrue(result["passed"])
        self.assertEqual(result["present_without_recorded_ack"], [3])

    def test_partial_transfer_is_detected_even_when_all_rows_survive(self):
        self.assertFalse(recovery.assess(state([1, 2], balance_count=3), [1, 2])["passed"])

    def test_identifiers_reject_sql_and_paths(self):
        for value in ("a; DROP SCHEMA public", "../data", "UPPER", "a-b", "a" * 64):
            with self.assertRaises(ValueError):
                recovery.identifier(value)

    def test_pitr_orchestration_target_and_resource_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            lab = FakePitrLab(directory)
            result = recovery.pitr(lab, "recovery_test", "test-123")
            self.assertTrue(result["passed"])
            self.assertEqual(lab.backup_state["seqs"], [])
            self.assertEqual(lab.target["seqs"], [1, 2, 3])
            self.assertEqual(lab.current["seqs"], [4])
            commands = "\n".join(" ".join(c) for c in lab.commands)
            self.assertIn("source=pg-recovery-test-123,target=/target", commands)
            self.assertIn("source=source-wal,target=/wal-archive,readonly", commands)
            self.assertIn("recovery_target_timeline=current", commands)
            self.assertIn("recovery_target_action=promote", commands)
            self.assertIn("--network none", commands)
            self.assertNotIn("source=source-data", commands)
            self.assertNotIn("volume rm", commands)
            self.assertNotIn("--publish", commands)

    def test_pitr_mismatch_never_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            lab = FakePitrLab(directory, corrupt_restore=True)
            result = recovery.pitr(lab, "recovery_test", "test-456")
            self.assertFalse(result["passed"])
            self.assertFalse(result["target_state_matches"])

    def test_pitr_rejects_source_volume_collision(self):
        with tempfile.TemporaryDirectory() as directory:
            lab = FakePitrLab(directory)
            lab.source_data_volume = "pg-recovery-collision"
            with self.assertRaisesRegex(RuntimeError, "distinct"):
                recovery.pitr(lab, "recovery_test", "collision")
            self.assertEqual(lab.commands, [])

    def test_failed_sql_returns_error_not_false_ack(self):
        from unittest.mock import patch
        import subprocess
        lab = recovery.Lab(SimpleNamespace(container="source"), ".")
        lab.user, lab.database = "admin", "benchbase"
        with patch.object(recovery.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "COMMIT failed")):
            with self.assertRaisesRegex(RuntimeError, "COMMIT failed"):
                lab.transfer("recovery_test", 1)

    def test_writer_detection_uses_identity_not_future_statement(self):
        from unittest.mock import patch
        lab = recovery.Lab(SimpleNamespace(container="source"), ".")
        lab.user, lab.database = "admin", "benchbase"
        # Record actual SQL generated by the real methods, rather than replacing
        # observe_writer with a fabricated success as the original test did.
        with patch.object(lab, "docker", return_value="") as docker:
            lab.transfer("recovery_test", 1, 0.5)
            transfer_sql = docker.call_args.kwargs["input"]
        row = {"pid": 123, "application_name": "writer_recovery_test",
               "query": "SELECT pg_sleep(0.5);", "wait_event": "PgSleep"}
        with patch.object(lab, "docker", return_value=json.dumps(row)) as docker:
            self.assertEqual(lab.observe_writer("recovery_test"), row)
            observer_sql = docker.call_args.kwargs["input"]
        self.assertIn("SET application_name='writer_recovery_test'", transfer_sql)
        self.assertIn("application_name='writer_recovery_test'", observer_sql)
        self.assertIn("wait_event='PgSleep'", observer_sql)
        self.assertNotIn("INSERT INTO", observer_sql)

    def test_no_matching_writer_is_not_a_success(self):
        from unittest.mock import patch
        lab = recovery.Lab(SimpleNamespace(container="source"), ".")
        with patch.object(lab, "sql", return_value=""):
            self.assertIsNone(lab.observe_writer("recovery_test"))

    def test_smallbank_snapshot_is_one_repeatable_read_transaction(self):
        from unittest.mock import patch
        lab = recovery.Lab(SimpleNamespace(container="source"), ".")
        for balance_column in ("bal", "balance"):
            with self.subTest(balance_column=balance_column):
                columns = {"accounts": ["custid", "name"],
                           "checking": ["custid", balance_column], "savings": ["custid", balance_column]}
                with patch.object(lab, "sql", side_effect=[json.dumps(columns), json.dumps(smallbank_snapshot())]) as sql:
                    self.assertTrue(recovery.smallbank_valid(lab.smallbank()))
                    query = sql.call_args_list[-1].args[0]
                self.assertTrue(query.startswith("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;"))
                self.assertTrue(query.endswith("COMMIT;"))
                for table in ("accounts", "checking", "savings"):
                    self.assertIn(f"FROM public.{table}", query)
                self.assertIn(f"WHERE {balance_column} IS NULL", query)
                self.assertIn("'null_balance'", query)
                self.assertIn("WHERE name IS NULL", query)

    def test_smallbank_unknown_balance_column_is_rejected(self):
        from unittest.mock import patch
        lab = recovery.Lab(SimpleNamespace(container="source"), ".")
        columns = {"accounts": ["custid", "name"], "checking": ["custid", "amount"],
                   "savings": ["custid", "bal"]}
        with patch.object(lab, "sql", return_value=json.dumps(columns)):
            with self.assertRaisesRegex(RuntimeError, "Expected one balance column"):
                lab.smallbank()

    def test_smallbank_null_or_orphan_never_passes(self):
        for table, field in (("accounts", "null_name"), ("checking", "null_balance"), ("savings", "null_custid")):
            snapshot = smallbank_snapshot()
            snapshot[table][field] = 1
            self.assertFalse(recovery.smallbank_valid(snapshot))
        snapshot = smallbank_snapshot()
        snapshot["orphan_savings"] = 1
        self.assertFalse(recovery.smallbank_valid(snapshot))
        snapshot = smallbank_snapshot()
        snapshot["checking"]["rows"] -= 1
        self.assertFalse(recovery.smallbank_valid(snapshot))

    def test_copied_backup_is_verified_not_just_manifest_hashed(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            lab = recovery.Lab(SimpleNamespace(container="source", backup_timeout=30), directory)
            lab.image = "sha256:immutable"
            destination = Path(directory) / "base"

            def docker(*args, **kwargs):
                if args[0] == "cp":
                    destination.mkdir()
                    (destination / "backup_manifest").write_text("{}", encoding="utf-8")
                    (destination / "backup_label").write_text("label", encoding="utf-8")
                if args[0] == "run" and "pg_verifybackup" in args:
                    raise RuntimeError("host copy checksum mismatch")
                return "verified original"

            with patch.object(lab, "docker", side_effect=docker):
                with self.assertRaisesRegex(RuntimeError, "host copy checksum mismatch"):
                    lab.backup(destination)
            self.assertFalse((Path(directory) / "backup.json").exists())

    def test_restore_copy_is_verified_before_recovery_signal(self):
        with tempfile.TemporaryDirectory() as directory:
            lab = FakePitrLab(directory)
            self.assertTrue(recovery.pitr(lab, "recovery_test", "test-copy")["passed"])
            copy_command = next(c for c in lab.commands if "restore-copy" in c)
            shell = copy_command[copy_command.index("-c") + 1]
            self.assertLess(shell.index("cp -a"), shell.index("pg_verifybackup /target"))
            self.assertLess(shell.index("pg_verifybackup /target"), shell.index("touch /target/recovery.signal"))

    @unittest.skipUnless(os.environ.get("RECOVERY_DOCKER_TESTS") == "1",
                         "Set RECOVERY_DOCKER_TESTS=1 to exercise real SQL/pg_stat_activity (no crash)")
    def test_real_writer_is_visible_while_sleep_statement_is_active(self):
        # Executes real runner SQL against Docker, persists run/evidence, no mocks.
        self.assertEqual(recovery.main(["writer-check", "--timeout", "30"]), 0)


if __name__ == "__main__":
    unittest.main()
