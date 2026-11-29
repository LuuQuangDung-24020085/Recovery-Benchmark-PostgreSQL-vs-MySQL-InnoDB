"""Prepare/apply/reset the pinned SmallBank seed, only in dbms-postgres/benchbase.

No workload is run. Apply/reset replace data in precisely three public tables.
The generated PostgreSQL SQL is a reusable data seed with transactional validation.
"""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import uuid

from scripts.common.premeasurement_check import ROOT, SEED_PATH, SEED_SHA256, seed_check
from scripts.common import prepare_mysql_seed as source

CSV_DIR = ROOT / "results/raw/postgres-seed-0329d6dbb14e"
PACKAGE = ROOT / "results/raw/postgres-smallbank-common-seed"
TABLES = source.TABLES
TARGET = "dbms-postgres"


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def audit_csv(path, table):
    count, total, max_abs = 0, 0, 0
    digest = hashlib.sha256()
    pattern = re.compile(rb"(0|[1-9][0-9]*),([0-9]{64})\n" if table == "accounts"
                         else rb"(0|[1-9][0-9]*),(-?(?:0|[1-9][0-9]*))\n")
    with Path(path).open("rb") as stream:
        for line in stream:
            row = pattern.fullmatch(line)
            if not row or int(row[1]) != count:
                raise ValueError(f"Invalid CSV, duplicate/out-of-order ID in {table} at row {count}")
            value = row[2]
            if table != "accounts":
                total += int(value)
                max_abs = max(max_abs, abs(int(value)))
            digest.update(row[1] + b"\t" + value + b"\n")
            count += 1
    return {"rows": count, "min_custid": 0, "max_custid": count - 1,
            "canonical_sha256": digest.hexdigest(),
            **({"balance_sum": total, "max_abs_balance": max_abs} if table != "accounts" else {})}


def audit(seed, csv_dir):
    if not seed_check(Path(seed))["passed"]:
        raise ValueError("MySQL seed SHA256 does not match the pinned source")
    expected = source.scan(seed)
    actual = {}
    for table in TABLES:
        actual[table] = audit_csv(Path(csv_dir) / f"{table}.csv", table)
        if any(actual[table][key] != value for key, value in expected[table].items()):
            raise ValueError(f"CSV differs from original MySQL seed: {table}")
    if not seed_check(Path(seed))["passed"]:
        raise ValueError("MySQL source changed during audit")
    return actual


def guard_sql(tables, writable):
    # Balances in this particular pinned seed are integers; no floating generation.
    max_abs = max(tables[t]["max_abs_balance"] for t in ("checking", "savings"))
    return """SET LOCAL lock_timeout = '15s';
SET LOCAL statement_timeout = '15min';
SET LOCAL search_path = pg_catalog, public;
SET LOCAL synchronous_commit = on;
DO $guard$
DECLARE t text; cols text[]; types text[]; width integer; typ text;
BEGIN
 IF current_database() <> 'benchbase' OR current_setting('server_version_num')::int / 10000 <> 17
    OR pg_is_in_recovery() THEN
   RAISE EXCEPTION 'Expected writable PostgreSQL 17 database benchbase';
 END IF;
 IF EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname=current_database()
     AND pid<>pg_backend_pid() AND backend_type='client backend') THEN
   RAISE EXCEPTION 'Close other benchbase clients before seed operation';
 END IF;
END $guard$;
LOCK TABLE public.accounts, public.checking, public.savings IN """ + ("ACCESS EXCLUSIVE" if writable else "SHARE") + """ MODE;
DO $schema$
DECLARE t text; cols text[]; types text[]; width integer; typ text; rel oid;
BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','checking','savings'] LOOP
   rel := to_regclass('public.' || t);
   IF NOT EXISTS (SELECT 1 FROM pg_class WHERE oid=rel AND relkind='r' AND NOT relrowsecurity)
      OR EXISTS (SELECT 1 FROM pg_inherits WHERE inhrelid=rel OR inhparent=rel)
      OR EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid=rel AND NOT tgisinternal)
      OR EXISTS (SELECT 1 FROM pg_rewrite WHERE ev_class=rel) THEN
     RAISE EXCEPTION 'Unsupported table/partition/RLS/trigger/rule: %', t;
   END IF;
   SELECT array_agg(column_name::text ORDER BY ordinal_position),
          array_agg(udt_name::text ORDER BY ordinal_position)
     INTO cols,types FROM information_schema.columns WHERE table_schema='public' AND table_name=t;
   IF array_length(cols,1)<>2 OR cols[1]<>'custid' OR types[1] NOT IN ('int4','int8') THEN
     RAISE EXCEPTION 'Unexpected column order or custid type in %: %, %',t,cols,types;
   END IF;
   IF NOT EXISTS (SELECT 1 FROM pg_constraint c JOIN pg_attribute a
       ON a.attrelid=c.conrelid AND a.attname='custid'
       WHERE c.conrelid=rel AND c.contype='p' AND c.conkey=ARRAY[a.attnum]) THEN
     RAISE EXCEPTION 'Expected single-column custid primary key in %',t;
   END IF;
   IF t='accounts' THEN
     SELECT character_maximum_length INTO width FROM information_schema.columns
       WHERE table_schema='public' AND table_name=t AND column_name='name';
     IF cols[2]<>'name' OR types[2] NOT IN ('varchar','text') OR (width IS NOT NULL AND width<64) THEN
       RAISE EXCEPTION 'Expected text/varchar name supporting 64 digits';
     END IF;
   ELSE
     typ := types[2];
     IF cols[2] NOT IN ('bal','balance') OR typ NOT IN ('float4','float8','numeric','int4','int8') THEN
       RAISE EXCEPTION 'Unsupported balance column in %: %, %',t,cols,types;
     END IF;
     IF typ='float4' AND """ + str(max_abs) + """ > 16777216 THEN
       RAISE EXCEPTION 'Seed integer balance exceeds exact real precision';
     END IF;
   END IF;
 END LOOP;
END $schema$;
"""


def verification_sql(tables):
    statements = ["CREATE TEMP TABLE seed_check_report(table_name text, evidence jsonb) ON COMMIT DROP;\n"]
    for table in TABLES:
        expected = tables[table]
        value = "name" if table == "accounts" else None
        # Require exact integral stored balances before bigint normalization.
        statements.append("DO $verify$\nDECLARE v text; r record; result jsonb;\nBEGIN\n")
        if value:
            statements.append("v := 'name';\n")
        else:
            statements.append(f"SELECT column_name INTO STRICT v FROM information_schema.columns WHERE table_schema='public' AND table_name='{table}' AND column_name IN ('bal','balance');\n")
            statements.append(f"EXECUTE format('SELECT count(*) AS n FROM public.{table} WHERE %1$I IS NULL OR %1$I <> %1$I::bigint', v) INTO r;\nIF r.n<>0 THEN RAISE EXCEPTION 'Nonintegral or NULL balance in {table}'; END IF;\n")
        expression = "%1$I::text" if value else "%1$I::bigint::text"
        query = (f"SELECT count(*) AS rows, count(DISTINCT custid) AS unique_ids, "
                 f"count(*) FILTER (WHERE custid IS NULL OR %1$I IS NULL) AS nulls, "
                 "min(custid) AS min_id, max(custid) AS max_id, "
                 "encode(sha256(convert_to(string_agg(custid::text || chr(9) || " + expression +
                 " || chr(10), '' ORDER BY custid), 'UTF8')), 'hex') AS hash" +
                 (", sum(%1$I::numeric) AS balance_sum" if not value else "") +
                 f" FROM public.{table}")
        statements.append("EXECUTE format('" + query.replace("'", "''") + "', v) INTO r;\n")
        statements.append(f"IF r.rows<>{expected['rows']} OR r.unique_ids<>{expected['rows']} OR r.nulls<>0 OR r.min_id<>0 OR r.max_id<>{expected['max_custid']} OR r.hash IS DISTINCT FROM '{expected['canonical_sha256']}' THEN RAISE EXCEPTION 'Seed count/key/NULL/hash mismatch: {table}'; END IF;\n")
        if not value:
            statements.append(f"IF r.balance_sum IS DISTINCT FROM {expected['balance_sum']}::numeric THEN RAISE EXCEPTION 'Balance sum mismatch: {table}'; END IF;\n")
            statements.append(f"IF EXISTS (SELECT 1 FROM public.{table} s LEFT JOIN public.accounts a USING(custid) WHERE a.custid IS NULL) THEN RAISE EXCEPTION 'Orphans in {table}'; END IF;\n")
        statements.append(f"INSERT INTO seed_check_report VALUES ('{table}', to_jsonb(r));\nEND $verify$;\n")
    statements.append("SELECT 'SEED_VERIFIED|' || jsonb_object_agg(table_name,evidence)::text FROM seed_check_report;\n")
    return "".join(statements)


def legacy_inventory():
    entries = []
    for base in ("experiments/baseline/postgres", "experiments/crash-recovery/postgres",
                 "experiments/pitr/postgres", "experiments/commit-phases/postgres",
                 "experiments/wal/postgres", "results/postgres"):
        root = ROOT / base
        if root.exists():
            entries.extend(str(p.relative_to(ROOT)).replace('\\', '/') for p in root.iterdir() if p.is_dir())
    return {"recorded_at": datetime.now(timezone.utc).isoformat(),
            "dataset": "legacy_postgresql_dataset_before_common_mysql_seed",
            "results_preserved": True, "runs": sorted(entries),
            "note": "Old SmallBank results are not comparable to new common-seed runs; isolated-schema commit-phase workload is separate, its SmallBank snapshots used the old dataset."}


def prepare(seed, csv_dir, package):
    tables = audit(seed, csv_dir)
    package.mkdir(parents=True, exist_ok=False)
    sql = package / "postgres_seed.sql"
    with sql.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\\set ON_ERROR_STOP on\nBEGIN;\n" + guard_sql(tables, True))
        stream.write("TRUNCATE TABLE public.accounts, public.checking, public.savings;\n")
        for table in TABLES:
            stream.write(f"COPY public.{table} FROM STDIN WITH (FORMAT csv);\n")
            with (csv_dir / f"{table}.csv").open(encoding="utf-8", newline="") as rows:
                shutil.copyfileobj(rows, stream)
            stream.write("\\.\n")
        stream.write(verification_sql(tables) + "ANALYZE public.accounts;\nANALYZE public.checking;\nANALYZE public.savings;\nCOMMIT;\n\\echo SEED_COMMITTED\n")
    manifest = {"source_sha256": SEED_SHA256, "tables": tables,
                "sql_sha256": sha(sql), "target": TARGET, "database": "benchbase",
                "schema_policy": "Preserve schema/types/indexes; two-column SmallBank tables only",
                "csv_files_sha256": {t: sha(csv_dir / f"{t}.csv") for t in TABLES},
                "created_at": datetime.now(timezone.utc).isoformat()}
    (package / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (package / "legacy-results.json").write_text(json.dumps(legacy_inventory(), indent=2) + "\n", encoding="utf-8")
    return manifest


def validate_package(seed, csv_dir, package):
    tables = audit(seed, csv_dir)
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    if (manifest["source_sha256"] != SEED_SHA256 or manifest["tables"] != tables
        or manifest["target"] != TARGET or manifest["database"] != "benchbase"
        or sha(package / "postgres_seed.sql") != manifest["sql_sha256"]
        or any(sha(csv_dir / f"{t}.csv") != manifest["csv_files_sha256"][t] for t in TABLES)):
        raise ValueError("Seed package integrity check failed")
    return tables


def docker_command():
    # No environment dump, passwords, container override, or database override.
    candidates = [shutil.which("docker"), shutil.which("docker.exe")]
    fallback = Path("/mnt/c/Users/Admin/AppData/Local/Programs/DockerDesktop/resources/bin/docker.exe")
    if fallback.is_file():
        candidates.append(str(fallback))
    failures = []
    selected = None
    for candidate in dict.fromkeys(c for c in candidates if c):
        probe = subprocess.run([candidate, "info", "--format", "{{.ServerVersion}}"],
                               capture_output=True, text=True, timeout=20)
        if probe.returncode == 0:
            selected = candidate
            break
        failures.append(probe.stderr.strip())
    if selected is None:
        raise ValueError("Cannot access Docker Engine: " + " | ".join(failures))
    return [selected, "exec", "-i", TARGET, "sh", "-c",
            'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d benchbase']


def execute(action, seed, csv_dir, package):
    tables = validate_package(seed, csv_dir, package)
    run = package / (action + "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8])
    run.mkdir()
    log = run / "psql.log"
    # Verification also holds table locks and checks schema, but never truncates.
    with log.open("wb") as output:
        if action == "verify":
            sql = "BEGIN;\n" + guard_sql(tables, False) + verification_sql(tables) + "COMMIT;\n"
            result = subprocess.run(docker_command(), input=sql.encode("utf-8"), stdout=output, stderr=subprocess.STDOUT, timeout=3600)
        else:
            with (package / "postgres_seed.sql").open("rb") as stream:
                result = subprocess.run(docker_command(), stdin=stream, stdout=output, stderr=subprocess.STDOUT, timeout=3600)
    text = log.read_text(encoding="utf-8", errors="replace")
    report = {"action": action, "exit_code": result.returncode,
              "passed": result.returncode == 0 and "SEED_VERIFIED|" in text
                        and (action == "verify" or "SEED_COMMITTED" in text),
              "target": TARGET, "database": "benchbase", "source_sha256": SEED_SHA256,
              "log": str(log), "completed_at": datetime.now(timezone.utc).isoformat(),
              "note": "On nonzero exit or timeout, inspect DB with verify before retry; connection failure after COMMIT may leave outcome uncertain."}
    (run / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(text[-12000:])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "apply", "reset", "verify"))
    parser.add_argument("--seed", type=Path, default=SEED_PATH)
    parser.add_argument("--csv-dir", type=Path, default=CSV_DIR)
    args = parser.parse_args()
    try:
        # Fixed ignored output path, deliberately no arbitrary SQL/package argument.
        ignored = subprocess.run(["git", "check-ignore", "-q", "--", str(PACKAGE / "manifest.json")],
                                 cwd=ROOT, capture_output=True)
        if ignored.returncode != 0:
            raise ValueError("Seed package output must be Git-ignored")
        if args.action == "prepare":
            result = prepare(args.seed, args.csv_dir, PACKAGE)
            print(json.dumps({"prepared": True, "database_loaded": False, "package": str(PACKAGE), **result}, indent=2))
            return 0
        result = execute(args.action, args.seed, args.csv_dir, PACKAGE)
        print(json.dumps(result, indent=2))
        return 0 if result["passed"] else 2
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"passed": False, "error": str(error), "benchmark_executed": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
