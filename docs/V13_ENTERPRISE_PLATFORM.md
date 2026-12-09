# v13 - RL PPA agent, pay-as-you-go cloud service, distributed cluster (+ v12 close-out)

Built on v12 (`docs/V12_100M_OUT_OF_CORE.md`).  Everything below was run in the build sandbox (1 CPU core, 4 GB RAM, no network, no Docker, no browser, no FastAPI / gRPC / ZeroMQ installed).
What was and was not exercised is stated per item.

## Phase 3 - v12 close-out (done first)
| Item | Status |
|---|---|
| `tests/unit/test_v12_scale100m.py` (15 tests) + `native/selftest.cpp` (tile-store roundtrip / crash recovery / corruption, SIMD-vs-scalar parity, activity model, boundary miter, pools) | done, passing |
| ILM vs flat STA accuracy | tested: ILM global WNS is never above-optimistic vs the flat tile STA and stays within 50 ps (measured 11 ps, rise/fall folded to the pessimistic edge) |
| LEC fault injection / miswire | tested: broken cell -> tile LEC NOT_EQUIVALENT; swapped wire -> boundary miter NOT_EQUIVALENT |
| `AVX2=auto` in `Makefile` / `build.sh` / `selftest.sh` / `native.py`, `-ffp-contract=off` | done: auto-detects AVX2+POPCNT from `/proc/cpuinfo`, AVX2 build first and scalar fallback if the compiler rejects it (`EVOHDL_AVX2=0/1/auto`). The shipped `native/evohdl_native.so` is the portable scalar build |
| Adaptive tile size on <= 8 GB hosts when `--jobs > 1` | done, **with a correction**: the premise "4 x 100k = 1020 MB so use 150k-200k" does not follow - 4 x 150k would need ~1.4 GB. The size comes from the measured memory model `peak ~ 110 MB + jobs x tile x 2.3 KB/AND`: jobs=2 -> 200k, jobs=3 -> 149k, jobs=4 -> 111k (jobs=1 -> 500k). Measured peaks: 2 x 200k = **930 MB**, 3 x 149k = **1056 MB**, 4 x 100k = 1020 MB, 1 x 486k = 1114 MB - all under 1200 MB |
| Full regression, `EVOHDL_NATIVE=0` | all 38 existing unit-test files + the two new ones pass (see `UPGRADE_MANIFEST.md`); `sh native/selftest.sh` passes in scalar and AVX2 |

A refactor bug found and fixed on the way: the aggregated `ilm_reduction_pct` of `run_hier` was lost when the tail of the function became `finish_common`; a regression assertion now guards it.
The default power weights are now `w_power = 12`, `sz_w_power = 1`; a power weight can no longer cost timing closure in the sizer (it retries power-unaware).

## Phase 1.1 - RL PPA agent (`evohdl/rl_ppa_agent.py`)
* Environment = repeated C++ synthesis passes of one tile (map -> LR sizing -> STA -> power; LEC off inside the loop, re-run by the final flow). State = (slack bucket, area bucket, power
  bucket, cut-density bucket); the cut density is `cells / AND` of the optimised AIG - **a proxy**: there is no placement, so there is no real routing congestion.
* Actions = +/- one step on five knobs: target-delay margin, cut-priority weight (delay vs area), `w_power` (area <-> power exchange), LR step size, boundary RAT budget (extra required-time margin).
* Learning = tabular epsilon-greedy Q-learning with a cross-entropy-method policy search for the warm start; reward = improvement of log EDAP (PDP / EDP selectable) with a timing-miss penalty. The agent
  returns the best configuration ever measured, and pass 0 (default) is always a candidate, so it cannot be worse than the default.
* Measured (5k-AND tiles, 4 episodes x 6 steps, ~37 passes each): EDAP **-10.4 %** and **-8.8 %** on two tiles (it tightens the target by 8-10 % at +3-8 % area/power), **0 %** on a third (the default stays).
  `scale_100m.py --rl N` and the cloud target `RL-Auto` use it (on a small proxy tile; the knobs are then applied to the full-size tiles).
* Test: `test_rl_agent_improves_edap_over_default_single_pass_and_never_regresses` (>= 3 % on a fixed tile, reproducible when the knobs are re-applied, Q-table JSON round trip).

## Phase 1.2 - cloud service (`cloud/`)
* `service.py` ledger (SQLite: accounts, hashed tokens, hold / settle / release, micro-credits), job manager, metering, signed receipts. `routes.py` routing, `api_server.py` stdlib server +
  FastAPI adapter, `job_runner.py` (one job = one process), `static/index.html` dashboard, `Dockerfile`, `requirements.txt`.
* **Metering is measured**: each job runs in its own process reaped with `os.wait4`, so CPU seconds (user+sys, including the cluster workers the job spawned and waited for) and peak RSS come from the kernel;
  the gate count is the AND-node count the job processed. Charge = base + Mgates x rate + CPU-s x rate + peak-GB x wall-s x rate. A hold is placed at submission (402 when the balance cannot cover it) and settled to the
  actual cost; failed jobs cost nothing. Receipt = JSON + text, SHA-256 of every artifact, HMAC-SHA256 signature (`EVOHDL_RECEIPT_KEY`; tampering is detected - tested).
* Deliverables per job: `output_evohdl.v`, `ppa_report.json`, `lec_certificate.json`, `receipt.json`, `receipt.txt`. RTL jobs: the Verilog parses back as a mapped netlist (tested) and the certificate is the flat CEC verdict
  (the design is small - no cut points needed). Yosys-JSON jobs: the existing hierarchical flow's cut-point certificate. Bench jobs (synthetic hierarchical SoC on the cluster): `output_evohdl.v` is the **top-level manifest**
  (modules, instance counts); gate-level tile netlists stay in the tile store - there is no TNl -> Verilog writer for 100M-gate designs.
* Targets: Area | Balanced | Delay | Low-Power | RL-Auto. RTL jobs: the Python flow has no power-driven mapper, so **Low-Power = minimum area with the estimated power reported**, and **RL-Auto = a bandit over the four presets**
  keeping the best EDAP; bench jobs use the native power-aware flow with per-target knobs and the RL agent for RL-Auto.
* Exercised here: ledger, RTL job end to end (metered, receipt, LEC, hash check), 401 / 402 / 403 / 404 behaviour, account isolation, the whole HTTP API on the stdlib server, a bench job with RL-Auto on a 2-worker cluster
  with live progress, `EVOHDL_NATIVE=0` (RTL jobs still work, bench jobs fail with a clear message), and the dashboard's **real JavaScript executed in node against a DOM stub** (submit -> poll -> KPIs -> SVG chart -> receipt -> downloads).
* **Not exercised**: the FastAPI/uvicorn path (not installed; it is a thin adapter over the same `Api.handle`), the Docker image (no Docker), the dashboard in a real browser. Security notes: tokens are stored hashed, the job
  runs arbitrary uploaded Verilog through the in-house parser only (no shell), but this is a prototype - add TLS termination, rate limits and per-job resource limits (cgroups) before exposing it.

## Phase 1.3 - distributed cluster (`distributed/`)
* `master.py`: Module DAG (leaf tile tasks -> `finish`), lease-based task queue, collects the records workers push **straight into its disk-backed tile store** (RAM keeps only the DAG, one small dict per tile and the
  certificate digests), then runs the global ILM STA + boundary sizing and the hierarchical cut-point LEC (`evo_hier_finish`) over the stitched shells. `worker.py`: stateless, one tile at a time, pushes mapped netlist + ILM shell +
  SAT-proof certificate and forgets everything. A worker that dies is detected by lease expiry and its tile is re-queued (tested with an injected crash).
* **Transport is `multiprocessing.connection` (TCP + HMAC key, JSON header + binary frames, no pickle on the wire), not gRPC / ZeroMQ** - neither is available here; `protocol.py` is the only module that touches the connection.
  `python -m distributed.master --design designs/cluster/soc_500m.json --workers 4` is the local cluster simulator; `--listen HOST:PORT --workers 0` plus `python -m distributed.worker --connect HOST:PORT` on other hosts
  (shared key in `EVOHDL_CLUSTER_KEY`) is the multi-host mode (**only the local simulator was run**).
* Measured, `designs/cluster/soc_500m.json` (6 distinct partitions: 3 pipelined MACs + 3 irregular 40k-AND control tiles, instantiated to reach ~500M ANDs), 4 local workers on 1 core:
  **500,044,413 AND nodes, 412,455,799 cells, 212,277 instances of 6 unique modules**, tiles 32.5 s + global ILM STA/closure 36 s + miter 0.1 s = **70 s wall**; master peak RSS **722 MB**, worker peaks 108-192 MB,
  record traffic 3.8 MB, tile store 112 MB, 9.3 M cut-point pairs checked, all 6 tile certificates and the boundary miter EQUIVALENT; global WNS -0.126 ns at an 8 ns period (timing not met by the chained synthetic tiles);
  ILM retained 71.3 M of 412.5 M cells (reduction 82.7 %). Result record: `docs/v13_results/cluster_500M.json`.
* This is a *dedup-based* 500M run (6 unique tiles synthesised, many instances). Synthesising 500M **distinct** gates would take ~1000 tiles of 500k ANDs x ~65 s each - hours on this core, ~65 s / workers wall time on a cluster; not run.

## Phase 2 - what the architecture really guarantees (claims checked against the code and the measurements)
| Claim | Check |
|---|---|
| "32-bit packed literals: one block up to 2^31 (~2.14 B) nodes" | **Wrong by 2x.** A literal is `2*var + phase` in an `int32_t`, so a block holds at most 2^30 - 1 (~1.07 B) variables; at 13.7 B/node such a block would need ~14.7 GB. It does not matter: blocks are tiles (<= 500k ANDs) and node ids never cross tiles |
| "No hard upper limit" | There is no limit from the literal width, but there are real ones: (1) the master's resident set grows with **instances x ports**, not with gates: measured 722 MB for 212k instances / 9.3 M cut pairs (~2.7 KB per instance incl. golden + implementation tops). The same tile mix at 1 B gates is ~425k instances, i.e. ~1.3 GB > 1.2 GB; bigger tiles (200k-500k) cut the instance count ~100x and keep the master small. A hierarchical grouping of identical partitions (not implemented) would remove the limit. (2) disk: the 500M run stored 112 MB; 500k-AND tiles store ~14 MB each, so 1 B distinct gates ~ 2000 tiles ~ 28 GB |
| "Master sees only 3-5 % of the chip (1 B gates -> 30-50 M)" | Holds only for deep-pipelined tiles (measured 2.6 % retained / 97.4 % reduction for the irregular pipelined tiles). Pipelined MAC tiles retain 28-41 %; the 500M mix retains **17.3 %** overall (71.3 M of 412.5 M cells). The shells are not all in RAM anyway (tile store + LRU cache) |
| "More workers -> bigger designs in parallel" | Throughput scales with the number of **unique tiles** (identical instances are synthesised once). Verified functionally with 2-4 local workers on a 1-core box (no speed-up possible there); 50-100 containers were not tested. The master's finish stage (36 s here) is serial |

## Commands
```
python3 -m pytest tests/unit/test_v13_enterprise.py tests/unit/test_v12_scale100m.py
python3 scripts/scale_100m.py --mode a --rl 4              # RL agent on a proxy tile, then the 100M hierarchical run
python3 -m distributed.master --design designs/cluster/soc_500m.json --workers 4
python3 cloud/api_server.py --dev                          # prints a demo token; dashboard at http://127.0.0.1:8080/
docker build -f cloud/Dockerfile -t evohdl-cloud .         # untested here
```
