# Status

| item | state |
|---|---|
| Equivalence gate (`verification/cec_checker.py`) | native engine tested; Yosys and ABC engines written, run them where those tools are installed |
| Flat benchmarks (bundled EPFL subset, PicoRV32 ALU) | run, CEC PASS (native) |
| Full PicoRV32 core, Ibex, full EPFL suite | NOT run (sources not bundled; see `benchmarks/fetch_external.sh`) |
| Sky130 place/route + OpenSTA (`ppa/`) | dry run only; NOT run |
| FastAPI HTTP layer, Celery/Redis, Docker images, real multi-host | NOT run unless you ran them; local multi-process path tested |
| 1B-node capacity run (`report.md`) | deduplicated synthetic design, in-kernel LEC only |
