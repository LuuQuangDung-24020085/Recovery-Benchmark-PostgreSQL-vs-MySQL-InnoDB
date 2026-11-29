"""Validate the pinned MySQL SmallBank dump and optionally export CSV; no DB access.

Supports only the verified seed's integer balances and digit-only names.
Never execute MySQL SQL against PostgreSQL. Generated data stays in ignored results/raw.
"""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import re
import subprocess

from scripts.common.premeasurement_check import ROOT, SEED_PATH, seed_check


TABLES = ("accounts", "checking", "savings")
ROWS = 1_000_000
SUMS = {"checking": 29991154863, "savings": 30002546638}
INSERT = re.compile(r"INSERT INTO `([a-z]+)` VALUES (.*);\s*\Z")
ACCOUNT = re.compile(r"\((\d+),'([0-9]{64})'\)")
BALANCE = re.compile(r"\((\d+),(-?\d+)\)")


def scan(source, streams=None):
    """Parse rows as data, with complete input consumption and strict ID ordering."""
    streams = streams or {}
    counts = dict.fromkeys(TABLES, 0)
    sums = dict.fromkeys(SUMS, 0)
    digests = {table: hashlib.sha256() for table in TABLES}
    with Path(source).open(encoding="utf-8", newline="") as dump:
        for line in dump:
            if not line.startswith("INSERT INTO"):
                continue
            statement = INSERT.fullmatch(line)
            if statement is None or statement[1] not in counts:
                raise ValueError("Unsupported INSERT; refusing partial seed conversion")
            table, values = statement.groups()
            pattern = ACCOUNT if table == "accounts" else BALANCE
            position = 0
            for match in pattern.finditer(values):
                if match.start() != position:
                    raise ValueError(f"Unparsed data in {table}")
                custid = int(match[1])
                if custid != counts[table]:
                    raise ValueError(f"Noncontiguous or duplicate custid in {table}: {custid}")
                value = match[2] if table == "accounts" else str(int(match[2]))
                if table == "accounts":
                    if value != f"{custid:064d}":
                        raise ValueError("Unexpected account name")
                else:
                    sums[table] += int(value)
                # UTF-8, no header, LF, ascending custid; same digest after PG export.
                canonical = f"{custid}\t{value}\n"
                digests[table].update(canonical.encode("utf-8"))
                if table in streams:
                    streams[table].write(f"{custid},{value}\n")
                counts[table] += 1
                position = match.end()
                if position < len(values):
                    if values[position] != ",":
                        raise ValueError("Unexpected row separator")
                    position += 1
                    if position == len(values):
                        raise ValueError("Trailing comma")
            if position != len(values) or not values:
                raise ValueError(f"Incomplete INSERT in {table}")
    if any(count != ROWS for count in counts.values()) or sums != SUMS:
        raise ValueError(f"Seed row counts or sums differ: {counts}, {sums}")
    return {table: {"rows": counts[table], "min_custid": 0,
                    "max_custid": counts[table] - 1,
                    "canonical_sha256": digests[table].hexdigest(),
                    **({"balance_sum": sums[table]} if table in sums else {})}
            for table in TABLES}


def prepare(seed, output=None):
    identity = seed_check(Path(seed))
    if not identity["passed"]:
        raise ValueError(f"Seed identity check failed: {identity['status']}")
    with ExitStack() as stack:
        streams = {}
        if output is not None:
            output = Path(output)
            output.mkdir(parents=True, exist_ok=False)
            streams = {table: stack.enter_context((output / f"{table}.csv").open(
                "x", encoding="utf-8", newline="\n")) for table in TABLES}
        tables = scan(seed, streams)
        # Recheck bytes after parsing to detect accidental concurrent source changes.
        if not seed_check(Path(seed))["passed"]:
            raise ValueError("Seed changed during conversion; discard incomplete output")
        report = {"complete": True, "source_sha256": identity["actual_sha256"],
                  "tables": tables,
                  "canonical_format": "UTF-8 custid TAB value LF, ascending custid, no header",
                  "csv_format": "UTF-8 custid,value LF, no header; names are 64 digits",
                  "database_loaded": False}
    if output is not None:
        # Only a completed conversion gets a manifest. Incomplete directories are retained.
        with (output / "manifest.json").open("x", encoding="utf-8") as manifest:
            json.dump(report, manifest, indent=2)
            manifest.write("\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, default=SEED_PATH)
    parser.add_argument("--output", type=Path, help="New ignored directory under results/raw; omit to audit only")
    args = parser.parse_args()
    try:
        if args.output is not None:
            output = args.output.resolve()
            output.relative_to((ROOT / "results/raw").resolve())
            if output == (ROOT / "results/raw").resolve():
                raise ValueError("Use a new subdirectory under results/raw")
            checked = subprocess.run(["git", "check-ignore", "-q", "--", str(output / "manifest.json")],
                                     cwd=ROOT, capture_output=True)
            if checked.returncode != 0:
                raise ValueError("Output must be Git-ignored")
        else:
            output = None
        print(json.dumps(prepare(args.seed, output), indent=2))
        return 0
    except (OSError, ValueError) as error:
        print(json.dumps({"complete": False, "error": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
