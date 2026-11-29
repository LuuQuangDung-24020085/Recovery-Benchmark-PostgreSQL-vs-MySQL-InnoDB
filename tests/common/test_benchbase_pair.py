"""Offline build/runtime gate tests; synthetic JARs, no Java or DB required."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_benchbase_pair", ROOT / "scripts/common/check_benchbase_pair.py")
pair = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pair)


def entry():
    return {"java": {"major": 23, "java.runtime.version": "23.0.2+7",
                     "java.vendor": "Eclipse Adoptium", "java.vm.name": "OpenJDK 64-Bit Server VM",
                     "os.arch": "amd64"},
            "build": {"embedded_commit": "a" * 40, "max_base_class_major": 65}}


class PairTests(unittest.TestCase):
    def test_same_commit_and_runtime_pass(self):
        result = pair.compare(entry(), entry())
        self.assertTrue(result["passed"])
        self.assertFalse(result["benchmark_ready"])

    def test_commit_mismatch_blocks(self):
        mysql = entry()
        mysql["build"]["embedded_commit"] = "b" * 40
        self.assertIn("benchbase_commit_mismatch", pair.compare(entry(), mysql)["problems"])

    def test_same_major_different_runtime_blocks(self):
        mysql = entry()
        mysql["java"]["java.runtime.version"] = "23.0.1+11"
        self.assertIn("java_runtime_mismatch", pair.compare(entry(), mysql)["problems"])

    def test_newer_bytecode_blocks(self):
        postgres = entry()
        postgres["build"]["max_base_class_major"] = 68
        self.assertIn("postgres_java_too_old", pair.compare(postgres, entry())["problems"])

    def distribution(self, directory, properties):
        base = Path(directory)
        (base / "config/postgres").mkdir(parents=True)
        (base / "config/plugin.xml").write_text("<plugins/>")
        (base / "config/postgres/sample_smallbank_config.xml").write_text("<parameters/>")
        with zipfile.ZipFile(base / "benchbase.jar", "w") as jar:
            jar.writestr("git.properties", properties)
            jar.writestr("Sample.class", bytes.fromhex("cafebabe00000041"))
            jar.writestr("META-INF/versions/25/Sample.class", bytes.fromhex("cafebabe00000045"))
        return base

    def test_embedded_commit_and_base_bytecode(self):
        with tempfile.TemporaryDirectory() as directory:
            base = self.distribution(directory, "git.commit.id.full=" + "a" * 40)
            before = (base / "benchbase.jar").read_bytes()
            result = pair.jar_info(base, "postgres")
            self.assertEqual((base / "benchbase.jar").read_bytes(), before)
        self.assertEqual(result["embedded_commit"], "a" * 40)
        self.assertEqual(result["max_base_class_major"], 65)

    def test_missing_commit_and_dirty_build_block(self):
        for properties in ("git.commit.id.abbrev=aaaaaaa", "git.commit.id.full=" + "a" * 40 + "\ngit.dirty=true"):
            with self.subTest(properties=properties), tempfile.TemporaryDirectory() as directory:
                base = self.distribution(directory, properties)
                with self.assertRaises(ValueError):
                    pair.jar_info(base, "postgres")

    def test_java_probe_runs_version_only(self):
        properties = "\n".join(f" {key} = {value}" for key, value in entry()["java"].items() if key != "major")
        properties += "\n java.specification.version = 23\n"
        response = subprocess.CompletedProcess([], 0, stdout="", stderr=properties)
        with patch.object(pair.shutil, "which", return_value="/jdk/bin/java"), patch.object(pair.subprocess, "run", return_value=response) as run:
            result = pair.java_info("java")
        self.assertEqual(result["major"], 23)
        self.assertEqual(run.call_args.args[0][1:], ["-XshowSettings:properties", "-version"])


if __name__ == "__main__":
    unittest.main()
