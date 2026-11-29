"""Parser tests using a tiny fixture; no DB and no real seed required."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("prepare_mysql_seed", ROOT / "scripts/common/prepare_mysql_seed.py")
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)


class SeedTests(unittest.TestCase):
    def fixture(self):
        return ("INSERT INTO `accounts` VALUES (0,'" + "0" * 64 + "'),(1,'" + "0" * 63 + "1');\n"
                "INSERT INTO `checking` VALUES (0,10),(1,20);\n"
                "INSERT INTO `savings` VALUES (0,30),(1,40);\n")

    def scan(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "seed.sql"
            path.write_text(text, encoding="utf-8")
            with patch.object(seed, "ROWS", 2), patch.object(seed, "SUMS", {"checking": 30, "savings": 70}):
                return seed.scan(path)

    def test_valid_fixture(self):
        result = self.scan(self.fixture())
        self.assertEqual(result["checking"]["balance_sum"], 30)
        self.assertEqual(result["accounts"]["rows"], 2)

    def test_duplicate_id_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.scan(self.fixture().replace("(1,20)", "(0,20)"))

    def test_partial_parse_is_rejected(self):
        with self.assertRaises(ValueError):
            self.scan(self.fixture().replace("(1,20)", "(1,20.5)"))

    def test_unexpected_table_is_rejected(self):
        with self.assertRaises(ValueError):
            self.scan(self.fixture() + "INSERT INTO `extra` VALUES (0,1);\n")

    def test_wrong_sum_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "sums"):
            self.scan(self.fixture().replace("(1,20)", "(1,21)"))

    def test_unverified_seed_cannot_create_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "wrong.sql"
            source.write_text(self.fixture())
            output = Path(directory) / "export"
            with self.assertRaisesRegex(ValueError, "identity"):
                seed.prepare(source, output)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
