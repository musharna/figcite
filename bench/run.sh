#!/usr/bin/env bash
# Reproduce the head-to-head benchmark: bash bench/run.sh
#
# 1. bench/.venv (Python 3.14) with the competitors from bench/requirements.txt
#    and figcite installed from this checkout, its dependencies held to the
#    versions in uv.lock (exported read-only; the lockfile is not written).
# 2. bench/run_bench.py inside an EMPTY network namespace when the kernel
#    allows one, after proving the namespace is offline. Every registry
#    answer comes from bench/mocknet.py; nothing can reach the internet.
#    Where unshare is unavailable it runs with the Python-level guard only,
#    and the summary says which one was used.
#
# Output: bench/results/summary.md and bench/results/results.json.
# Exit status: non-zero if setup fails or a harness self-check fails.
set -euo pipefail
cd "$(dirname "$0")/.."

venv=bench/.venv
py="$venv/bin/python"
if [ ! -x "$py" ]; then
  uv venv -q "$venv" --python 3.14
fi

constraints="$(mktemp)"
trap 'rm -f "$constraints"' EXIT
uv export --locked --all-extras --no-dev --no-hashes --no-emit-project -q >"$constraints"
uv pip install -q --python "$py" -c "$constraints" -r bench/requirements.txt -e '.[match]'

if unshare -rn true 2>/dev/null; then
  # Negative control: if this namespace can resolve a host, it is not offline
  # and the run would prove nothing about the mock.
  if unshare -rn "$py" -c 'import socket; socket.getaddrinfo("pypi.org", 443)' 2>/dev/null; then
    echo "run.sh: the network namespace is NOT offline; refusing to run" >&2
    exit 1
  fi
  BENCH_NETWORK="empty network namespace (unshare -rn) + Python-level guard" \
    exec unshare -rn "$py" bench/run_bench.py
fi
echo "run.sh: unshare unavailable; running with the Python-level network guard only" >&2
BENCH_NETWORK="Python-level guard only (unshare unavailable)" exec "$py" bench/run_bench.py
