#!/usr/bin/env bash
set -euo pipefail

tar -x -C /work
export PYTHONPATH=/work PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONMALLOC=malloc
export CODSPEED_ENV=runner CODSPEED_RUNNER_MODE=simulation

valgrind -q --tool=callgrind \
  --cache-sim=yes --I1=32768,8,64 --D1=32768,8,64 --LL=8388608,16,64 \
  --instr-atstart=no --combine-dumps=yes --compress-strings=no --dump-line=no \
  --callgrind-out-file=/tmp/callgrind.out --log-file=/tmp/callgrind.log \
  /venv/bin/python -m pytest "$@" -m "perf and not walltime" --codspeed \
  -p no:randomly -p no:cacheprovider --no-cov --override-ini=addopts= -q >&2

/venv/bin/python /costs.py < /tmp/callgrind.out
