#!/usr/bin/env bash
# Fail if any given file exceeds 400 lines. Split the module instead of raising this.
set -euo pipefail
status=0
for f in "$@"; do
  n=$(wc -l < "$f")
  if [ "$n" -gt 400 ]; then
    echo "$f: $n lines (budget 400)"
    status=1
  fi
done
exit $status
