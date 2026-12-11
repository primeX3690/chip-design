# Status

| item | state |
|---|---|
| Equivalence gate (`verification/cec_checker.py`) | Native, Yosys and ABC tests passed in Ubuntu/WSL. |
| Flat benchmarks | All 20 EPFL arithmetic and random/control circuits passed on December 10, 2026. Three MtM circuits hit the memory cap. See [the flat benchmark report](real_results.md). |
| Industry PPA | 54 comparisons passed on SKY130 and ASAP7, including full PicoRV32, SERV and Ibex. The run reports pre-placement timing and power, OpenROAD link status and cut-point LEC. See [the industry PPA report](reports/INDUSTRY_PPA_REPORT.md). |
| Sky130 place/route and OpenSTA (`ppa/`) | Both routed baselines passed CEC and matched a fresh OpenSTA replay. The optimized PicoRV32 ALU also matched its replay, with a setup failure in the original flow. See [verified measurements](../VERIFIED_BENCHMARKS.md) and [per-variant flow status](sky130_ppa_results.md). |
| FastAPI and Celery/Redis | HTTP and concurrent worker tests passed with a live Redis broker on one WSL host. |
| v15 hierarchical capacity | 10,000,031,965 AIG AND nodes across 30,695 placements and 64 unique Macro-Tiles. Peak master / worker RSS was 270.0 / 158.9 MiB. All three cut-point LEC tiers passed. See [the measured run](scale_v15_hier_10b.json). |
| v15 irregular capacity | 102,075,980 AIG AND nodes across 1,419 unique tiles with `--ilm-only`. Peak master / worker RSS was 111.3 / 234.2 MiB. All three cut-point LEC tiers passed. See [the measured run](scale_v15_irregular_100m.json). |
| Distributed validation | Capacity runs used four local workers. A separate test passed over TCP loopback with mock S3 staging and worker cache cleanup. The 1B irregular target, physical multi-host scaling and live S3 remain unverified. See [the scale tests](../tests/test_100m_scale.py). |

The earlier Sky130 place-and-route replay was interrupted twice. The Ubuntu filesystem went read-only on the second
interruption, and WSL reported `Wsl/Service/CreateInstance/E_FAIL` on relaunch. Finished rows were recovered from checkpoints.
