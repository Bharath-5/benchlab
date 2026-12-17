#!/bin/sh
# Runs once per worker, inside the copied folder ($BENCH_SRC). Install into $BENCH_PREFIX.
set -e
cp bench.sh "$BENCH_PREFIX/"
chmod +x "$BENCH_PREFIX/bench.sh"
