# One pass: time N loop iterations, print the result (integers: no locale decimal commas).
param([int]$n = 200000)
$sw = [Diagnostics.Stopwatch]::StartNew()
for ($i = 0; $i -lt $n; $i++) { }
$ms = [Math]::Max(1, [int]$sw.ElapsedMilliseconds)
"Score: {0}" -f [int64]($n * 1000 / $ms)
"Time ms: {0}" -f $ms
