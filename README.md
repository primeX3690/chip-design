# EvoHDL: equivalence-checked netlist optimisation (research software)

## Results

Only verified results are published: **[VERIFIED_BENCHMARKS.md](VERIFIED_BENCHMARKS.md)**.
Sky130 OpenSTA measurements for the RL tile and PicoRV32 ALU baselines include standard-cell area,
setup WNS, setup TNS and estimated power. Both routed baselines passed equivalence checking.
The report records timing violations and the status of each optimized variant.
Current state of every component: [benchmarks/STATUS.md](benchmarks/STATUS.md). Old and invalidated runs: [archive/](archive/README.md).

## Two kinds of measurement, never mixed

- **Hierarchical Tiled Scaling Capacity (1B nodes with deduplication)**: a memory/runtime test on a synthetic, highly
  repeated design. It is not 1B unique logic gates. Details: `report.md`.
- **Flat Real-World RTL Optimization Benchmarks**: public designs, no tiling or deduplication
  (`benchmarks/real_results.md`; its area/period columns are pre-layout estimates, not verified results).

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
