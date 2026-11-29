"""Read-only seed/config gate. Passing this gate does not authorize a benchmark."""
import argparse
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[2]
SEED_SHA256 = "0329d6dbb14e3e3a6ab7a9d3fff3110770a0cb4483223f06332697be916618a8"
SEED_PATH = ROOT / "results/mysql/baseline_trial_01/benchbase_pre_baseline.sql"
EXPECTED = {
    "scalefactor": "1", "terminals": "1", "batchsize": "128",
    "isolation": "TRANSACTION_SERIALIZABLE",
    "works/work/time": "60", "works/work/rate": "100",
    "works/work/weights": "15,15,15,25,15,15",
}
TRANSACTIONS = ["Amalgamate", "Balance", "DepositChecking", "SendPayment",
                "TransactSavings", "WriteCheck"]


def seed_check(path):
    """Hash incrementally; do not execute or convert any SQL from the dump."""
    result = {"path": str(path), "expected_sha256": SEED_SHA256, "passed": False}
    if not path.is_file():
        return dict(result, status="missing")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    actual = digest.hexdigest()
    return dict(result, actual_sha256=actual, passed=actual == SEED_SHA256,
                status="verified" if actual == SEED_SHA256 else "checksum_mismatch")


def config_check(path):
    root = ET.parse(path).getroot()
    actual = {key: (root.findtext(key) or "").strip() for key in EXPECTED}
    names = [node.text for node in root.findall("transactiontypes/transactiontype/name")]
    problems = [key for key, expected in EXPECTED.items() if actual[key] != expected]
    if names != TRANSACTIONS:
        problems.append("transaction_order")
    if len(root.findall("works/work")) != 1:
        problems.append("work_phase_count")
    # Connection credentials are deliberately never included in the report.
    return {"path": str(path), "passed": not problems, "mismatches": problems,
            "parameters": actual, "transactions": names}


def inspect(seed=SEED_PATH, repo=ROOT):
    seed_result = seed_check(Path(seed))
    configs = {engine: config_check(Path(repo) / "benchbase/configs" / engine /
                                   "smallbank_baseline.xml")
               for engine in ("postgres", "mysql")}
    return {
        "gate": "seed_identity_and_baseline_xml_only",
        "passed": seed_result["passed"] and all(c["passed"] for c in configs.values()),
        "seed": seed_result, "baseline_configs": configs,
        "benchmark_ready": False,
        "remaining_gates": [
            "Convert the verified MySQL seed and verify identical PostgreSQL table data",
            "Prepare PostgreSQL reset per trial; execute resets only with authorization",
            "Match warm-up, crash windows, client handling and RTO boundaries",
            "Match PITR scenarios, resource limits and validation boundaries",
            "Verify actual Java and embedded BenchBase commits for both distributions",
        ],
        "effects": "Read-only; no database connections, workload, Git changes or result files",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, default=SEED_PATH)
    args = parser.parse_args()
    try:
        result = inspect(args.seed)
    except (OSError, ET.ParseError) as error:
        print(json.dumps({"passed": False, "error": str(error)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
