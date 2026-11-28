# ROLE 1 — MySQL 8.4 / InnoDB execution guide

## Scope and repository
- Repository: `Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB`
- Branch: `MySQL/InnoDB`
- DBMS: MySQL 8.4, InnoDB
- Workload: CMU BenchBase SmallBank
- The root `docker-compose.yml` is shared by the team. Merge the MySQL service fragment; do not replace the shared Compose file.

## Stage 0 — Apply this patch
1. Extract the ZIP outside the repository.
2. Open PowerShell and run `APPLY_ROLE1.ps1`.
3. The script checks the exact repository root and branch. It does not commit or push.
4. Review `git status --short` and inspect every changed file.
5. Append `docs/mysql.gitignore.fragment` to the repository-root `.gitignore` if those exclusions are not already present.

## Stage 1 — Docker/MySQL
1. Add the four values from `docs/mysql.env.example` to the local root `.env`. These simple credentials are for a disposable localhost-only lab; do not expose this service to a network or reuse the credentials elsewhere.
2. Merge `docs/mysql-compose-service.yml` into the team's root `docker-compose.yml`:
   - Add the `mysql` service under `services`.
   - Add `mysql-data` under the root `volumes` only if absent.
   - Reuse the existing `recovery-network`; do not define a duplicate.
3. From repository root:
   ```powershell
   docker compose config
   docker compose up -d mysql
   docker compose ps
   docker logs --tail 100 mysql-db
   .\scripts\mysql\check_mysql.ps1
   ```
4. Pass conditions:
   - MySQL 8.4 responds to `mysqladmin ping`.
   - `log_bin=ON`, `binlog_format=ROW`, `binlog_row_image=FULL`.
   - `innodb_flush_log_at_trx_commit=1`, `sync_binlog=1`, `innodb_doublewrite=ON`.
   - InnoDB is available as the default engine.
5. Do not run `docker compose down -v`. It deletes named database volumes.

## Stage 2 — Build BenchBase MySQL profile
In WSL Ubuntu, from the repository root:
```bash
chmod +x scripts/mysql/*.sh
./scripts/mysql/prepare_benchbase_mysql.sh
```
Record the BenchBase commit SHA printed by the script. The PostgreSQL member must use the same BenchBase commit.

The BenchBase README documents the MySQL profile as `./mvnw clean package -P mysql` and creates `target/benchbase-mysql.tgz`. Run BenchBase from the extracted distribution directory or use the absolute path to `benchbase.jar`.

## Stage 3 — Create/load SmallBank
Use the MySQL profile config. The included XML uses the lab password `password`, matching `MYSQL_PASSWORD=password` in the provided local example. If you change that environment value, update the `<password>` element in both MySQL XML files too:
```bash
BENCHBASE_HOME="$HOME/database-recovery/dist/mysql/benchbase-mysql"
java -jar "$BENCHBASE_HOME/benchbase.jar" \
  -b smallbank \
  -c "$PWD/benchbase/configs/mysql/smallbank_baseline.xml" \
  --create=true --load=true
```
Then run this from WSL Ubuntu (Bash), at the repository root:
```bash
docker exec -i mysql-db sh -c 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" benchbase' \
  < scripts/mysql/verify_smallbank.sql
```
Check that all SmallBank tables use InnoDB and the two orphan counts are zero. Do not assume table-name casing; the verification SQL discovers it.
After validation, create a seed snapshot once:
```powershell
.\scripts\mysql\backup_full.ps1 -OutputDirectory .\backups\mysql\seed
```
Keep the resulting SQL dump and metadata outside Git; `.gitignore` excludes the backup directory.

The included XML keeps the starter-kit workload values (scale factor 1, one terminal, 60 seconds, rate 100, transaction weights 15/15/15/25/15/15). Before collecting final comparative results, compare every XML field with the official sample from the pinned BenchBase checkout and align the PostgreSQL config exactly. Do not compare mismatched transaction weights or run settings.

## Stage 4 — Baseline
Run at least five independent runs. Before each run, restore the exact seed snapshot created after the initial load:
```powershell
.\scripts\mysql\restore_seed.ps1 `
  -SeedBackupFile .\backups\mysql\seed\smallbank-full-YYYYMMDD_HHMMSS.sql `
  -ConfirmReset
```
Replace the filename with the actual seed dump. Verify row counts and orphan checks again. Then, in WSL Ubuntu:
```bash
./scripts/mysql/run_benchbase_mysql.sh \
  "$PWD/benchbase/configs/mysql/smallbank_baseline.xml" \
  baseline-01
```
Repeat reset + run for `baseline-02` ... `baseline-05`. Do not run PostgreSQL and MySQL benchmarks simultaneously on the same host. Save the XML, BenchBase commit, logs, results, CPU/RAM observations and binary-log size.

## Stage 5 — Crash Recovery
Run a separate BenchBase workload in Terminal A using `smallbank_crash.xml`:
```bash
BENCHBASE_HOME="$HOME/database-recovery/dist/mysql/benchbase-mysql"
java -jar "$BENCHBASE_HOME/benchbase.jar" \
  -b smallbank \
  -c "$PWD/benchbase/configs/mysql/smallbank_crash.xml" \
  --execute=true -d "$PWD/results/mysql/crash-workload-01"
```
While it is running, use Terminal B:
```powershell
.\scripts\mysql\crash_recovery.ps1 -ConfirmCrash
```
Run only on the disposable lab database. The script records fault time, restart, successful `SELECT 1`, RTO and Docker logs. It does not measure exact RPO. A client timeout at crash can mean the transaction outcome is UNKNOWN unless the client records transaction IDs and commit acknowledgements.

## Stage 6 — MySQL PITR
1. Create a full backup:
   ```powershell
   .\scripts\mysql\backup_full.ps1
   ```
   The dump uses `--single-transaction --flush-logs --source-data=2`; inspect its header and metadata file for the backup binlog file and position.
2. Run a short, controlled workload after the backup; stop it and wait for in-flight transactions to finish.
3. Immediately before the intentional DELETE, capture:
   ```powershell
   .\scripts\mysql\capture_binlog_status.ps1
   ```
   Record `File` and `Position` as the target. This position must be taken before the DELETE transaction begins.
4. On the disposable source only, execute the controlled DELETE and COMMIT.
5. Run `SHOW BINARY LOGS` and copy every required log file from the backup coordinate through the target file:
   ```powershell
   .\scripts\mysql\export_binlogs.ps1 -FileName @("binlog.000001","binlog.000002")
   ```
   Replace names with the actual names returned by MySQL. Never invent a file number.
6. Restore the dump to a separate MySQL 8.4 container/volume, then replay the copied binlogs in one `mysql` client connection. Example inside the restore container:
   ```bash
   mysqlbinlog --start-position=BACKUP_POS \
     /tmp/binlogs/binlog.FIRST /tmp/binlogs/binlog.NEXT \
     --stop-position=TARGET_POS \
     | mysql -uroot -p"$MYSQL_ROOT_PASSWORD" --binary-mode
   ```
   Apply `--start-position` to the first file and `--stop-position` to the last file. Use the actual backup coordinate and target coordinate. Do not replay logs in separate mysql connections.
7. Verify the restored row counts and confirm the rows removed by the DELETE are present again. Keep the original source volume unchanged until verification is complete.

## Stage 7 — Commit
Before commit:
```powershell
git status --short
git diff --check
git diff
```
Commit only reviewed source/config/scripts and experiment metadata. Do not commit `.env`, passwords, database data files, SQL backup dumps or binary logs.
```powershell
git add docker/mysql benchbase/configs/mysql scripts/mysql docs/mysql-compose-service.yml docs/mysql.env.example docs/mysql.gitignore.fragment docs/ROLE1_MYSQL_EXECUTION.md experiments/crash-recovery/mysql experiments/pitr/mysql
git commit -m "feat(mysql): configure InnoDB recovery"
git push origin "MySQL/InnoDB"
```

## Important technical boundaries
- MySQL is the DBMS; InnoDB is its storage engine.
- `docker kill --signal=KILL` models abrupt termination of the DBMS process in a container; it does not model physical disk failure or host power loss.
- Crash Recovery and PITR are different experiments.
- Report RTO from fault/restore start to a successful probe query, not merely container status.
- Report RPO only if commit acknowledgements/transaction IDs are independently recorded. Otherwise state that exact RPO is not measured.
- This MySQL guide uses `mysqldump` logical backup plus binary logs. PostgreSQL's physical base-backup PITR is a different backup type; disclose that difference in the comparison.
