"""Offline checks for the seed/config gate; no database required."""
import importlib.util
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "premeasurement_check", ROOT / "scripts/common/premeasurement_check.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class GateTests(unittest.TestCase):
    def test_missing_seed_blocks_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            result = gate.inspect(Path(directory) / "missing.sql")
        self.assertFalse(result["passed"])
        self.assertEqual(result["seed"]["status"], "missing")
        self.assertFalse(result["benchmark_ready"])

    def test_wrong_seed_is_never_executed_or_modified(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "seed.sql"
            content = b"DROP DATABASE benchbase;"
            path.write_bytes(content)
            result = gate.seed_check(path)
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(list(Path(directory).iterdir()), [path])
        self.assertFalse(result["passed"])
        self.assertEqual(result["status"], "checksum_mismatch")

    def test_transaction_order_difference_blocks_gate(self):
        source = ROOT / "benchbase/configs/postgres/smallbank_baseline.xml"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.xml"
            path.write_text(source.read_text().replace("Amalgamate", "Unexpected"))
            result = gate.config_check(path)
        self.assertFalse(result["passed"])
        self.assertIn("transaction_order", result["mismatches"])


if __name__ == "__main__":
    unittest.main()
