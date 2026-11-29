# Common SmallBank dataset: PostgreSQL only

Target is fixed to container `dbms-postgres`, database `benchbase`, and tables
`public.accounts`, `public.checking`, `public.savings`. No volume/database is
deleted. Schema, column names/types, primary keys and indexes are preserved.

The original MySQL dump is required on every prepare/apply/reset/verify operation.
Its pinned SHA256 is checked, all tuples are parsed, and all three CSVs are compared
against canonical digests computed directly from the dump, including every name
and balance. CSV input is never regenerated from a pseudo-random generator.
Only this seed's digit names and integer balances are supported; other syntax fails.

## Prepared files

`results/raw/postgres-smallbank-common-seed/` is Git-ignored and contains:

- `postgres_seed.sql`: PostgreSQL COPY seed with schema guards and validation.
- `manifest.json`: source, CSV and SQL hashes, row counts and balances.
- `legacy-results.json`: inventory of preserved results using the previous dataset.
- One new operation directory per apply/reset/verify, with `psql.log` and `result.json`.

Preparation refuses to overwrite an existing package. It does not access Docker.
The existing results are retained; the legacy inventory is a separate annotation,
not an edit to original measurement files. The generated package is not a backup
of the old dataset or a standalone schema dump: reset requires the compatible
existing SmallBank schema.

## Apply from PowerShell

Close BenchBase and other clients connected to `benchbase`. Docker Desktop and
`dbms-postgres` must already be running. Do not start any workloads during loading
or verification. Paste this actual command in PowerShell:

```powershell
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/scripts/postgres/smallbank_seed.py apply
```

The script revalidates source/CSV/package, discovers an accessible Docker CLI,
and runs the SQL through psql with ON_ERROR_STOP. Within one transaction it:

1. Checks database, writable PostgreSQL 17, absence of other DB clients, and locks
   exactly the three tables, with a 15-second lock timeout.
2. Checks ordinary tables, column order, PKs, name width and balance types. Rejects
   partitioning, inheritance, RLS, user triggers and rules. External FK dependencies
   cause TRUNCATE to fail; CASCADE is never used.
3. Truncates only the three tables and copies the original values from the seed.
4. Checks every table has 1,000,000 rows, distinct IDs 0..999999, no NULL/orphans,
   exact integral balances, expected sums and full canonical SHA256.
5. Analyzes the three tables and commits only after checks succeed.

For the pinned seed, checking sum is **29,991,154,863**, savings sum is
**30,002,546,638**, maximum absolute balance is **50,000**. These integers are
exactly representable in PostgreSQL real (float4), double precision, bigint or
suitable numeric columns. The script does not alter types. Numeric scale/precision
conversion errors or rounding are caught by post-COPY equality checks.

Canonical data is UTF-8 `custid TAB value LF`, no header, ordered by custid.
Accounts preserve the full 64-digit name. Balances are first checked to equal
their bigint conversion exactly, then normalized to integer text for hashing.
Thus normalization cannot silently accept a fractional stored balance.

Success requires `SEED_VERIFIED|...`, `SEED_COMMITTED`, and `"passed": true`.
SQL errors before COMMIT roll back table changes. A disconnection/timeout near
COMMIT can leave the client uncertain; run verify before retrying. If the script
rejects schema, inspect the log and schema compatibility before retrying.

## Verify independently

```powershell
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/scripts/postgres/smallbank_seed.py verify
```

This takes SHARE locks and checks current contents without changing table data.
It still refuses other connected clients. It creates temporary verification data
within the connection and a local log only.

## Reset before each individual future trial

```powershell
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/scripts/postgres/smallbank_seed.py reset
```

`reset` uses the same checked seed and transaction as `apply`; it never measures.
Wait for successful completion before starting one trial. For multi-trial launchers,
reset must be called inside the trial loop, not just once before the whole suite.
The aligned baseline launcher now resets inside its own run loop. CR01--04 reset
per case; PITR01/02 create fresh isolated sources loaded from this seed. Use
`run_matched_trials.py` as documented in `docs/methodology/matched-trials.md` for aligned runs.
Legacy auxiliary-journal experiments are separate and must not be pooled with
the matched suite.

Reset/revalidation time is preparation time, excluded from baseline and recovery
measurements. Preparation and reset do not execute a benchmark.
