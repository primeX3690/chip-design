# Status

| item | state |
|---|---|
| Equivalence gate (`verification/cec_checker.py`) | Native, Yosys and ABC tests passed in Ubuntu/WSL. |
| Flat benchmarks | All 20 EPFL arithmetic and random/control circuits passed on December 10, 2026. Three MtM circuits hit the memory cap. See [the flat benchmark report](real_results.md). |
| Full PicoRV32 and Ibex | Neither run reached a verified result. Yosys synthesized Ibex and checked its state-boundary partition before WSL failed. See [external benchmark setup](EXTERNAL.md). |
| Sky130 place/route and OpenSTA (`ppa/`) | Both routed baselines passed CEC and matched a fresh OpenSTA replay. The optimized PicoRV32 ALU also matched its replay, with a setup failure in the original flow. See [verified measurements](../VERIFIED_BENCHMARKS.md) and [per-variant flow status](sky130_ppa_results.md). |
| FastAPI and Celery/Redis | HTTP and concurrent worker tests passed with a live Redis broker on one WSL host. |
| 1B-node capacity run (`report.md`) | deduplicated synthetic design, in-kernel LEC only |

The fresh end-to-end route was interrupted twice. The Ubuntu filesystem went read-only on the second interruption,
and WSL reported `Wsl/Service/CreateInstance/E_FAIL` on relaunch. Finished rows were recovered from checkpoints.
