#!/usr/bin/env bash
# One pass: time N loop iterations, print the result.
n=${1:-200000}
start=$(date +%s%N)
i=0; while [ "$i" -lt "$n" ]; do i=$((i + 1)); done
ms=$(( ($(date +%s%N) - start) / 1000000 )); [ "$ms" -lt 1 ] && ms=1
echo "Score: $(( n * 1000 / ms ))"
echo "Time ms: $ms"
