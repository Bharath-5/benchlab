# Runs once per worker, inside the copied folder ($env:BENCH_SRC). Install into $env:BENCH_PREFIX.
Copy-Item -LiteralPath bench.ps1 -Destination $env:BENCH_PREFIX
