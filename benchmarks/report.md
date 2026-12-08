> **INVALIDATED -- do not cite.** The 253 -> 245 cell "improvement" below was reward hacking: the evolved design
> dropped the `zero_flag` logic and Yosys formal proves it NOT_EQUIVALENT to the seed. See `benchmarks/archive/README.md`
> and `benchmarks/STATUS.md`.

# EvoHDL Benchmark Report — `alu_basic`

| Metric | Seed (hand-written) | Evolved (best-of-run) | Change |
|---|---|---|---|
| Functionally correct | True | True | n/a |
| Cell count (area) | 253 | 245 | +3.2% |
| Logic depth (delay proxy) | 0 | 0 | n/a |
| Fitness score | 0.7474 | 0.749 | -0.2% |
