# Competitive synthesis benchmarks

[Competitive synthesis report](SYNOPSYS_CHALLENGER_REPORT.md) · [Public-design measurements](results.csv)

## Irregular scaling

The stress test builds one flat, combinational AIG per size. A seeded LFSR varies the wiring of XOR feedback, crossbar muxes, full-adder slices, and long-range connections. The generator checks that every unique AND node reaches a primary output. EvoHDL and Yosys + ABC read the same AIGER file and target the same five-cell SKY130 HD TT subset.

| Live AIG ANDs | EvoHDL peak RSS (MiB) | EvoHDL wall (s) | EvoHDL result | Yosys + ABC peak RSS (MiB) | Yosys + ABC wall (s) | Yosys + ABC result |
|---:|---:|---:|---|---:|---:|---|
| 1,000,000 | 354.4 | 5.976 | PASS | 2,516.4 | 36.319 | OOM (guest RAM guard) |
| 5,000,000 | 1,680.9 | 30.038 | PASS | 2,536.2 | 31.058 | OOM (guest RAM guard) |

EvoHDL completed mapping and passed a 64-vector cover check at both sizes. Yosys hit the 512 MiB guest-memory reserve in the AIGER frontend at both sizes. These are measurements through termination, below the configured 5.5 GB RSS and 120 s limits. The tools ran serially in a WSL2 guest with 3.50 GiB of usable RAM.

[Raw measurements and input hashes](irregular_scaling_results.json) · [Full methodology](SYNOPSYS_CHALLENGER_REPORT.md#irregular-scaling)

### Reproduce

From the repository root in Linux or WSL, with Python, NumPy, psutil, a C++17 compiler, Yosys and yosys-abc available, run

```sh
python3 -B benchmarks/competitive_suite/irregular_scaling.py --run irregular-recheck
```

The runner compiles the native kernel from this checkout and keeps its build, AIGER inputs, logs and JSON under `.work/irregular-recheck/`. Use a fresh `--run` name for each run. The two sizes default to 1,000,000 and 5,000,000 live AND nodes.
