"""Offline import/reset safety tests; do not connect to PostgreSQL."""
import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("smallbank_seed", ROOT / "scripts/postgres/smallbank_seed.py")
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)


def tables():
    return {t: {"rows": 2, "max_custid": 1, "canonical_sha256": "a" * 64,
                **({"balance_sum": 30, "max_abs_balance": 20} if t != "accounts" else {})}
            for t in seed.TABLES}


class SmallBankSeedTests(unittest.TestCase):
    def test_csv_full_name_and_leading_zeroes_are_preserved(self):
        name = "0" * 63 + "1"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "accounts.csv"
            path.write_bytes(("0," + "0" * 64 + "\n1," + name + "\n").encode())
            actual = seed.audit_csv(path, "accounts")
        expected = hashlib.sha256(("0\t" + "0" * 64 + "\n1\t" + name + "\n").encode()).hexdigest()
        self.assertEqual(actual["canonical_sha256"], expected)
        self.assertEqual(actual["rows"], 2)

    def test_csv_changed_value_fails_against_original_seed(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "accounts.csv").write_bytes(("0," + "0" * 64 + "\n").encode())
            with patch.object(seed, "seed_check", return_value={"passed": True}), patch.object(seed.source, "scan", return_value={"accounts": {"rows": 999}}):
                with self.assertRaisesRegex(ValueError, "differs"):
                    seed.audit(base / "source.sql", base)

    def test_csv_duplicate_or_fractional_or_crlf_rejected(self):
        for content in (b"0,10\n0,20\n", b"0,10.5\n", b"0,10\r\n"):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "checking.csv"
                path.write_bytes(content)
                with self.assertRaises(ValueError):
                    seed.audit_csv(path, "checking")

    def test_package_transaction_checks_before_commit_and_no_other_table_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            for t in seed.TABLES:
                (base / f"{t}.csv").write_text("0,10\n")
            with patch.object(seed, "audit", return_value=tables()), patch.object(seed, "legacy_inventory", return_value={}):
                seed.prepare(base / "source.sql", base, base / "package")
            sql = (base / "package/postgres_seed.sql").read_text()
            self.assertLess(sql.index("LOCK TABLE"), sql.index("TRUNCATE TABLE"))
            self.assertLess(sql.index("SEED_VERIFIED|"), sql.index("COMMIT;"))
            self.assertEqual(sql.count("TRUNCATE TABLE"), 1)
            self.assertIn("TRUNCATE TABLE public.accounts, public.checking, public.savings;", sql)
            for t in seed.TABLES:
                self.assertEqual(sql.count(f"COPY public.{t} FROM STDIN"), 1)
            for forbidden in ("CASCADE", "DROP DATABASE", "DROP TABLE", "ALTER TABLE", "RESTART IDENTITY"):
                self.assertNotIn(forbidden, sql)
            with patch.object(seed, "audit", return_value=tables()):
                self.assertEqual(seed.validate_package(base / "source.sql", base, base / "package"), tables())
                with (base / "package/postgres_seed.sql").open("a") as stream:
                    stream.write("-- changed")
                with self.assertRaisesRegex(ValueError, "integrity"):
                    seed.validate_package(base / "source.sql", base, base / "package")

    def test_guard_restricts_database_schema_and_precision(self):
        sql = seed.guard_sql(tables(), True)
        self.assertIn("current_database() <> 'benchbase'", sql)
        self.assertIn("ACCESS EXCLUSIVE", sql)
        self.assertIn("16777216", sql)
        self.assertIn("pg_trigger", sql)
        self.assertIn("pg_inherits", sql)
        self.assertIn("c.contype='p'", sql)

    def test_validation_checks_fraction_before_normalization_and_all_data(self):
        sql = seed.verification_sql(tables())
        self.assertLess(sql.index("Nonintegral"), sql.index("%1$I::bigint::text"))
        for requirement in ("count(DISTINCT custid)", "IS NULL", "LEFT JOIN public.accounts",
                            "sha256", "ORDER BY custid", "balance_sum"):
            self.assertIn(requirement, sql)


if __name__ == "__main__":
    unittest.main()
