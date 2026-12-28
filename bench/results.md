Machine: Linux 6.18.44-fc-v880, x86_64, 4 threads
Median of 3 runs (Python: 1 run). Every program printed the same answer.
'YupZ0 vs C' compares YupZ0 (checks on) with the faster C build; above 1.00x means YupZ0 was faster.

| Benchmark | Input | YupZ0 | YupZ0 --fast | C (clang -O2) | C -O3 -march=native | Python 3.13.18 | YupZ0 vs C | YupZ0 vs Python |
|---|---|---|---|---|---|---|---|---|
| fib (recursive function calls) | 40 | 0.243s | 0.244s | 0.241s | 0.264s | 10.301s | 0.99x C speed | 42x faster |
| sieve (list writes in tight loops) | 50000000 | 0.374s | 0.351s | 0.316s | 0.353s | 11.245s | 0.84x C speed | 30x faster |
| collatz (integer math and branches) | 1000000 | 0.157s | 0.166s | 0.167s | 0.177s | 15.630s | 1.06x C speed | 100x faster |
| mandel (floating point math) | 1000 | 0.132s | 0.157s | 0.147s | 0.150s | 13.994s | 1.12x C speed | 106x faster |
| lists (growing a list with push, then reading it) | 50000000 | 0.299s | 0.256s | 0.227s | 0.234s | 7.378s | 0.76x C speed | 25x faster |
