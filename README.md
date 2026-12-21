# EvoHDL: equivalence-checked netlist optimisation (research software)

## Results

### Verified v15 scaling

EvoHDL verified **10,000,031,965 AIG AND nodes** on a hierarchical synthetic SoC
and **102,075,980 AIG AND nodes** on an irregular synthetic SoC with zero tile
deduplication. Both runs used four local workers and passed all three cut-point
LEC tiers.

| Workload | AIG AND nodes | Unique / placed Macro-Tiles | Top-level L2 cells | Master / max worker peak RSS (MiB) | Wall time | Three-tier LEC |
|---|---:|---:|---:|---:|---:|---|
| [10B hierarchical](benchmarks/scale_v15_hier_10b.json) | 10,000,031,965 | 64 / 30,695 | 964,816 | 270.0 / 158.9 | 124.7 s | EQUIVALENT |
| [100M irregular](benchmarks/scale_v15_irregular_100m.json) | 102,075,980 | 1,419 / 1,419 | 45,262 | 111.3 / 234.2 | 4,869.9 s | EQUIVALENT |

The hierarchical count includes repeated tile instances. The irregular run gives
every tile a distinct topology and uses `--ilm-only`. The concurrent 10B rerun
reproduced the AND count, L2 cell count and proof verdict.
[Full results and rerun](VERIFIED_BENCHMARKS.md#3-distributed-soc-capacity) ·
[Reproduce the runs](#distributed-soc-capacity) ·
[Historical v14 capacity report](report.md)

### Public-design PPA results

All 54 industry comparisons passed OpenROAD linking and cut-point equivalence.
The comparisons cover nine public designs, SKY130 and ASAP7, and three Yosys/ABC
recipes. They report pre-placement PPA.
[Industry PPA report](benchmarks/reports/INDUSTRY_PPA_REPORT.md) ·
[Comparison CSV](benchmarks/reports/industry_ppa_comparison.csv)

Sky130 OpenSTA measurements for the RL tile and PicoRV32 ALU baselines include standard-cell area,
setup WNS, setup TNS and estimated power. Both routed baselines passed equivalence checking.
The benchmark index records timing violations and the status of each optimized variant.
[Verified benchmarks](VERIFIED_BENCHMARKS.md) · [Project status](benchmarks/STATUS.md) · [Archive](archive/README.md)

### Full PicoRV32 on SKY130A

The earlier OpenLane run took the full upstream PicoRV32 core to GDSII with both EvoHDL and
Yosys + ABC. Both netlists passed formal cut-point equivalence. Both layouts
passed Magic DRC, KLayout DRC, Netgen LVS, and the Magic/KLayout stream-out XOR.
At a 50 ns clock, EvoHDL and Yosys + ABC both had 0 ns routed setup WNS and
estimated power of 2.966 mW and 3.138 mW, respectively. OpenROAD flagged 13 EvoHDL
nets and 16 baseline nets for antenna violations.
[Tape-out report and GDSII files](tapeout_picorv32/TAPEOUT_REPORT.md)

In the refreshed pre-layout SKY130 HD synthesis run at 50 ns, EvoHDL mapped
PicoRV32 to 72,240.53 µm² and 1.640 mW estimated power. The matched Yosys + ABC
run measured 77,041.39 µm² and 1.798 mW. EvoHDL reduced area by 6.23% and estimated
power by 8.81%. Both arms passed formal cut-point equivalence and had 0 ns setup WNS.
[Verified EvoHDL netlist](tapeout_picorv32/netlist/picorv32_evohdl.v)

### Competitive synthesis suite

The SKY130 HD suite covers 20 EPFL circuits and the PicoRV32, SERV, and FemtoRV
cores. EvoHDL passed formal equivalence on 23 of 23 designs. In the default
comparison, 22 pairs passed in both arms and 19 also closed timing at 50 ns. EvoHDL measured
4.75% higher mean cell area across 22 pairs and 6.41% higher
mean estimated power across 22 pairs.

The repeated MAC16 sweep streamed 9,999,162 AIG AND nodes at 192.89 MB peak
RSS. At the largest point completed by both arms, the flat run used 7.18× the
peak RSS and 13.59× the wall time of the streaming run. The 100× claim remains
unverified. The Synopsys and Cadence comparison uses hypothetical scenarios.
[Competitive report](benchmarks/competitive_suite/SYNOPSYS_CHALLENGER_REPORT.md) ·
[Raw measurements](benchmarks/competitive_suite/results.csv)

### EPFL arithmetic and random/control

Each of the 20 designs passed equivalence for both mapped netlists. Area and minimum period are
pre-layout estimates using the Sky130 liberty library. The `hyp` case uses an AND/inverter cell subset.
Search settings and proof engines are recorded with each result.
[Verified benchmark details](VERIFIED_BENCHMARKS.md#2-flat-logic-equivalence) ·
[Flat benchmark report](benchmarks/real_results.md)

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

### Industry PPA benchmarking

Run EPFL, ISCAS-89, and public RISC-V and OpenCores workloads through EvoHDL and
Yosys/ABC on SKY130 and ASAP7. Both flows share a normalized design, PDK corner,
and clock period. OpenROAD reads the staged Liberty and LEF files and the emitted
structural Verilog to check physical compatibility and measure pre-placement timing
and estimated power. The comparison also checks each emitted netlist for
undriven inputs, cell and pin binding errors, hierarchy, and cut-point equivalence.

    python benchmarks/run_industry_ppa.py --bench-dir benchmarks/external --pdk-dir pdk --out-dir build/industry_ppa/reports

Use `--fetch` to obtain public inputs, `--only` to select specific designs, and
`--openroad-image` to use OpenROAD from a locally installed Docker image.
An offline run records a skipped row for each unavailable comparison. With Yosys
available and ABC missing, the rows retain EvoHDL's measurements and cut-point proof.
[Industry PPA report](benchmarks/reports/INDUSTRY_PPA_REPORT.md) ·
[Comparison CSV](benchmarks/reports/industry_ppa_comparison.csv) ·
[Input layouts and reproduction](benchmarks/EXTERNAL.md#industry-ppa-runner)

### Distributed SoC capacity

Build the native kernel from this checkout, then run either synthetic v15 workload.
The hierarchical benchmark defaults to 64 distinct Macro-Tiles and groups up to 32 Macro-Tiles per region.
The irregular benchmark gives every tile its own topology and checks that the measured deduplication rate is zero.
Both commands report the measured AIG AND count, worker and master peak RSS, L1 and L2 cell counts,
wall time, and the verdict at each proof tier.
The default `fast` profile uses Lagrangian sizing. The `balanced` and `quality` profiles also use
greedy sizing on leaves.

    sh native/build.sh
    python scripts/scale_10b.py --gates 10000000000 --workers 4 --json build/v15-hier-10b.json
    python scripts/scale_10b.py --gates 100000000 --irregular --workers 4 --ilm-only --json build/v15-irregular-100m.json
    python -m pytest -q tests/test_100m_scale.py
    python -m pytest -q tests/unit/test_v12_scale100m.py tests/unit/test_v15_regions.py

`tests/test_100m_scale.py` checks the recorded 100M acceptance gates and runs a separate worker
over loopback TCP with a mock AWS CLI. It verifies the staged mapped netlist, ILM, and certificate
records and checks that the worker clears its staging cache.

The top-level STA uses L2 region interfaces. The master maps one region's 64-bit GlobalNetId CSR at a time.
A second timing pass propagates worst-case arrival, slew,
required time, and load budgets into L1 Macro-Tiles for Lagrangian sizing. Duplicate region instances
share worst-case budgets, so regional WNS and TNS reflect those conservative budgets. The v15
capacity path groups consecutive Macro-Tiles in synthetic SoC chains. The irregular generator
varies each tile's internal topology. Combinational feed-through paths stay in the models, so L2
compression depends on the design. The 8-byte AIG figure counts the two packed fanins.
Active strashing also uses a temporary hash index, which is released before mapping.

For external workers, set the same hex `EVOHDL_CLUSTER_KEY` in every process and use the same Liberty library.
The first command runs on the master. The second runs on each worker host with a distinct worker ID.

    python scripts/scale_10b.py --gates 100000000 --irregular --ilm-only --workers 0 --master-bind 0.0.0.0:9000 --store /nvme/master.evt
    python -m distributed.worker --connect MASTER_HOST:9000 --cache-dir /nvme/evohdl --id worker-01

Use `--shared-dir /shared/evohdl` on both sides to hand off complete mmap-ready files through an existing
NFS or Lustre mount. The local-NVMe path uses authenticated binary streaming. A worker can additionally
use `--s3-sync s3://BUCKET/PREFIX` with the AWS CLI available to upload completed local tile files
asynchronously. Files are mapped through local or POSIX paths. The optional benchmark flag
`--ilm-only` retains ILMs and certificates in the master store and reduces disk consumption.
The full mapped worker artifact can be retained through S3 upload when using this flag.

The benchmark exits nonzero if the measured gate count or tile uniqueness misses its target, master RSS
reaches 500 MiB, worker RSS reaches 300 MiB, L2 reaches 20 million cells, or a proof tier fails.
External worker and S3 staging validation used local TCP loopback and a mock AWS CLI.
The 1B zero-dedup target, physical multi-host scaling and live S3 are outside the
verified results. [Verified benchmarks](VERIFIED_BENCHMARKS.md#3-distributed-soc-capacity)

Service (see `docker-compose.yml`):

    pip install -r api/requirements.txt && uvicorn api.main:app --host 127.0.0.1 --port 8000
    REDIS_PASSWORD=... EVOHDL_API_TOKEN=... docker compose up --build --scale worker=4

The evolutionary loop and the RL loop reject any candidate shown to differ from the golden design (logged to
`logs/invalid_mutations.log`) and never save an unproven one as best.

## Limits

- The native Verilog front end is a subset (no generate, packages, most SystemVerilog). `$signed` is supported only in
  comparisons and in `$signed(x) >>> n` as a whole right-hand side.
- Sequential proofs assume identical state encoding; otherwise the result is UNKNOWN, which is not a pass.
- No placement or routing of its own.

## Licence

See `LICENSE`, `LICENSING.md`, `NOTICE`. Bundled EPFL circuits: `benchmarks/epfl/LICENSE.EPFL`.
