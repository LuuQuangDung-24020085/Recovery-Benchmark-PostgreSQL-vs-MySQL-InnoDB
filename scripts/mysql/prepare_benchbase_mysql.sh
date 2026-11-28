#!/usr/bin/env bash
set -euo pipefail

BENCHBASE_SRC="${BENCHBASE_SRC:-$HOME/benchbase}"
DIST_ROOT="${DIST_ROOT:-$HOME/database-recovery/dist/mysql}"

if ! command -v java >/dev/null 2>&1; then
  echo "Java is missing. Install JDK 21 and retry." >&2
  exit 1
fi

JAVA_VERSION="$(java -version 2>&1 | head -n 1)"
echo "Java: $JAVA_VERSION"

if [[ ! -d "$BENCHBASE_SRC/.git" ]]; then
  git clone --depth 1 https://github.com/cmu-db/benchbase.git "$BENCHBASE_SRC"
else
  echo "Using existing BenchBase checkout: $BENCHBASE_SRC"
  echo "Do not pull a different commit unless the team agrees to pin the same commit for both DBMS."
fi

cd "$BENCHBASE_SRC"
echo "BenchBase commit: $(git rev-parse HEAD)"
./mvnw clean package -P mysql

mkdir -p "$DIST_ROOT"
tar -xzf target/benchbase-mysql.tgz -C "$DIST_ROOT"

echo
echo "MySQL BenchBase distribution created under: $DIST_ROOT"
find "$DIST_ROOT" -maxdepth 3 -name benchbase.jar -print
