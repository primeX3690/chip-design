# Sky130 PPA pipeline

Easiest: `bash scripts/setup_eda_env.sh`. Manual requirements: Docker, `pip install librelane==3.0.17` (LibreLane is the successor of OpenLane 2), ~20 GB disk for image + PDK.

    sh native/build.sh
    python ppa/run_sky130_ppa.py --defer-cec
    python ppa/verify_post_route_cec.py

The flow places and routes the RL tile and PicoRV32 ALU with Sky130 HD and the same 10 ns timing target for both variants.
It records standard-cell area and aggregated post-route OpenSTA setup WNS, setup TNS and estimated total power.
The flow collects timing metrics even when setup or hold fails. See each run's `final/metrics.json` for per-corner values.

The verifier binds CEC to the reported run tag and a SHA-256 digest of its routed netlist. It checks routed flop clock
connectivity and uses ABC sequential equivalence from the modeled initial state when synthesis changes register matching.
Pass the same `--work` directory to both commands if overriding it, and pass the runner's `--out` path as the verifier's
`--results` path. The default verifier command also refreshes `VERIFIED_BENCHMARKS.md`.
Use a persistent `--work` directory and `--checkpoint FILE` to retain completed rows across an interruption.

Full RISC-V cores are handled by the flat benchmark entry point. The physical flow here covers the RL tile and PicoRV32 ALU.
