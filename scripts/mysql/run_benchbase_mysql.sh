#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
BENCHBASE_HOME="${BENCHBASE_HOME:-$HOME/database-recovery/dist/mysql/benchbase-mysql}"
CONFIG="${1:-$REPO_ROOT/benchbase/configs/mysql/smallbank_baseline.xml}"
RUN_ID="${2:-$(date -u +%Y%m%dT%H%M%SZ)}"
RESULT_DIR="${3:-$REPO_ROOT/results/mysql/$RUN_ID}"

if [[ ! -f "$BENCHBASE_HOME/benchbase.jar" ]]; then
  echo "benchbase.jar not found at $BENCHBASE_HOME. Run prepare_benchbase_mysql.sh first." >&2
  exit 1
fi
if [[ ! -f "$CONFIG" ]]; then
  echo "Config file not found: $CONFIG" >&2
  exit 1
fi

mkdir -p "$RESULT_DIR"

CONFIG="$(realpath "$CONFIG")"
RESULT_DIR="$(realpath "$RESULT_DIR")"
BENCHBASE_HOME="$(realpath "$BENCHBASE_HOME")"

cd "$BENCHBASE_HOME"
echo "Config: $CONFIG"
echo "Results: $RESULT_DIR"
java -jar "$BENCHBASE_HOME/benchbase.jar" \
  -b smallbank \
  -c "$CONFIG" \
  --execute=true \
  -d "$RESULT_DIR"
