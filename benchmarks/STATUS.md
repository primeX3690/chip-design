# Status

| item | state |
|---|---|
| Equivalence gate (`verification/cec_checker.py`) | Native, Yosys and ABC tests passed in Ubuntu/WSL. |
| Flat benchmarks | Published CEC results and coverage are in [the flat benchmark report](real_results.md). |
| Full PicoRV32, Ibex and EPFL sources | Fetched upstream. Ibex synthesis and the state-preserving partition were checked. See [external benchmark setup](EXTERNAL.md). |
| Sky130 place/route and OpenSTA (`ppa/`) | Routed baseline measurements passed CEC. See [verified measurements](../VERIFIED_BENCHMARKS.md) and [per-variant flow status](sky130_ppa_results.md). |
| FastAPI and Celery/Redis | HTTP and concurrent worker tests passed with a live Redis broker on one WSL host. |
| 1B-node capacity run (`report.md`) | deduplicated synthetic design, in-kernel LEC only |
