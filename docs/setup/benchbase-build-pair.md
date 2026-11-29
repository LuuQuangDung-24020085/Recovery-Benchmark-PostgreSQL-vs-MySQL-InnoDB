# Build both BenchBase profiles from one pinned commit and JDK

Run in PowerShell:

```powershell
wsl -d Ubuntu -- python3 /mnt/d/DBMS/recovery-lab/Recovery-Benchmark-PostgreSQL-vs-MySQL-InnoDB/scripts/common/build_benchbase_pair.py
```

The command first inspects the existing PostgreSQL distribution and derives its
full embedded commit. Local source must already have that exact HEAD and no
tracked changes. It stops otherwise, without pulling, checking out, or resetting.
Defaults are `$HOME/database-recovery/tools/benchbase` and
`$HOME/database-recovery/dist/postgres/benchbase-postgres`.

Both new profiles are built with the same selected JDK (`JAVA_BIN`, or PATH Java),
using a fresh local clone under `$HOME/database-recovery/builds`. It checks javac
belongs to that same JDK and records the full runtime properties. Maven may need
internet access to download dependencies. Existing source, target outputs and
distributions are preserved. No Docker, SQL, create/load/execute, commit, push,
pull or merge command is run.

PostgreSQL is packaged first and copied out before Maven clean runs for MySQL.
The new distributions are installed only in a new versioned release:

```text
$HOME/database-recovery/dist/paired/<commit-prefix>-<unique-id>/postgres/benchbase-postgres
$HOME/database-recovery/dist/paired/<commit-prefix>-<unique-id>/mysql/benchbase-mysql
```

The generated JSON returns `postgres_distribution`, `mysql_distribution`, the
selected Java executable, commit, JAR hashes and build log. A `pair.json` marker
exists in the release only after both profiles pass commit/runtime/bytecode
validation. Partial builds are retained for diagnosis and have no complete-pair
marker. Build log and metadata are under ignored
`results/raw/postgres-aligned/benchbase-pair-build/`.

Use `--check-only` for dependency/source inspection without cloning/building.
`--java-bin /absolute/path/to/java` selects an explicit JDK. This does not install
Java or Maven, fetch a different BenchBase commit, or discard local modifications.

Both distributions initially contain upstream sample configs. The paired build
check does not validate database credentials/JDBC connectivity; configure runtime
connections privately before measuring. In particular the main PostgreSQL
endpoint must be localhost:5434/benchbase and MySQL localhost:3307/benchbase.
Pass the actual new distribution paths and same Java executable to the comparison
runner instead of assuming its old default paths point to this versioned release.
