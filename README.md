# EvoHDL: equivalence-checked netlist optimisation (research software)

## Results

Only verified results are published: **[VERIFIED_BENCHMARKS.md](VERIFIED_BENCHMARKS.md)**.
Sky130 OpenSTA measurements for the RL tile and PicoRV32 ALU baselines include standard-cell area,
setup WNS, setup TNS and estimated power. Both routed baselines passed equivalence checking.
The report records timing violations and the status of each optimized variant.
Current state of every component: [benchmarks/STATUS.md](benchmarks/STATUS.md). Old and invalidated runs: [archive/](archive/README.md).

### EPFL arithmetic and random/control

Each of the 20 designs passed equivalence for both mapped netlists. Area and minimum period are
pre-layout estimates using the Sky130 liberty library. The `hyp` case uses an AND/inverter cell subset.
Search settings and proof engines are recorded with each result.
[Verified benchmark details](VERIFIED_BENCHMARKS.md#2-flat-logic-equivalence)

| Circuit | ANDs input → optimized | Area baseline → optimized (µm²) | Minimum period baseline → optimized (ns) |
|---|---:|---:|---:|
| adder | 1020 → 1017 | 3982.57 → 3369.48 | 26.768 → 36.691 |
| arbiter | 11839 → 11839 | 32319.75 → 32319.75 | 7.749 → 7.749 |
| bar | 3336 → 3141 | 8630.78 → 8490.64 | 6.145 → 6.87 |
| cavlc | 693 → 653 | 1984.4 → 1875.55 | 2.289 → 2.182 |
| ctrl | 174 → 101 | 449.18 → 334.07 | 0.907 → 1.03 |
| dec | 304 → 309 | 1166.12 → 1166.12 | 1.119 → 1.191 |
| div | 57247 → 41562 | 196611.07 → 162729.82 | 621.407 → 568.559 |
| hyp | 214335 → 213952 | 2114800.76 → 2111082.2 | 4882.198 → 4882.198 |
| i2c | 1342 → 1146 | 4036.37 → 3583.44 | 1.796 → 2.115 |
| int2float | 260 → 218 | 701.92 → 625.6 | 1.721 → 1.351 |
| log2 | 32060 → 29705 | 94713.34 → 94012.67 | 60.329 → 54.258 |
| max | 2865 → 2862 | 8829.72 → 8827.22 | 55.313 → 50.071 |
| mem_ctrl | 46836 → 46766 | 138330.17 → 138265.11 | 27.138 → 24.297 |
| multiplier | 27062 → 25191 | 81272.95 → 79817.8 | 33.914 → 34.795 |
| priority | 978 → 855 | 3286.9 → 2930.31 | 25.756 → 26.947 |
| router | 257 → 178 | 877.09 → 528.01 | 5.377 → 2.639 |
| sin | 5416 → 5192 | 17733.26 → 17375.41 | 26.738 → 25.489 |
| sqrt | 24616 → 20033 | 78629.16 → 66606.38 | 831.278 → 605.337 |
| square | 18484 → 17607 | 66184.73 → 65551.62 | 28.171 → 29.017 |
| voter | 13758 → 11750 | 49839.05 → 42331.85 | 8.308 → 8.633 |

## Two kinds of measurement, never mixed

- **Hierarchical Tiled Scaling Capacity (1B nodes with deduplication)**: a memory/runtime test on a synthetic, highly
  repeated design. It is not 1B unique logic gates. Details: `report.md`.
- **Flat Real-World RTL Optimization Benchmarks**: public designs, no tiling or deduplication
  (`benchmarks/real_results.md`; its area and period columns report pre-layout estimates).

## Setup

One command on Ubuntu x86_64 (Conda/Mamba + Docker; installs the tools, then runs tests, benchmarks and Sky130 P&R/STA):

    bash scripts/setup_eda_env.sh            # --skip-ppa for a quicker first pass

Manual setup:

    python3 -m venv .venv && . .venv/bin/activate     # Windows: use WSL2, see WSL2_SETUP.md
    pip install -r config/requirements.txt pytest
    pip install -e .
    sh native/build.sh
    sudo apt install yosys verilator                  # optional engines / evolutionary loop

## Use

    python -m verification.cec_checker gold.v candidate.v --top NAME    # exit 0 PASS, 1 FAIL, 2 UNKNOWN
    python benchmarks/run_real_benchmarks.py                           # flat benchmarks
    python ppa/run_sky130_ppa.py --dry-run                             # Sky130 flow, see ppa/README.md
    python run_self_learner.py --check-tools && python run_self_learner.py
    python -m pytest -q tests

Service (see `docker-compose.yml`):

    pip install -r api/requirements.txt && uvicorn api.main:app --host 127.0.0.1 --port 8000
    REDIS_PASSWORD=... EVOHDL_API_TOKEN=... docker compose up --build --scale worker=4

The evolutionary loop and the RL loop reject any candidate shown to differ from the golden design (logged to
`logs/invalid_mutations.log`) and never save an unproven one as best.

## Limits

- The Verilog front end is a subset (no generate, packages, most SystemVerilog). `$signed` is supported only in
  comparisons and in `$signed(x) >>> n` as a whole right-hand side.
- Sequential proofs assume identical state encoding; otherwise the result is UNKNOWN, which is not a pass.
- No placement or routing of its own.

## Licence

See `LICENSE`, `LICENSING.md`, `NOTICE`. Bundled EPFL circuits: `benchmarks/epfl/LICENSE.EPFL`.
