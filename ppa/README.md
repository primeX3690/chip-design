# Sky130 PPA pipeline

Easiest: `bash scripts/setup_eda_env.sh`. Manual requirements: Docker, `pip install librelane==3.0.17` (LibreLane is the successor of OpenLane 2), ~20 GB disk for image + PDK.

    sh native/build.sh
    python ppa/run_sky130_ppa.py --dry-run
    python ppa/run_sky130_ppa.py

Status of this code: the dry run (RL optimisation, netlist export, equivalence proof, config generation) is tested.
The LibreLane/Docker stage has **not** been executed by the author; check `librelane.log` in
`build/sky130_ppa/<design>/<variant>/` on the first real run. Record `python -m librelane --version` with any result.
A full RISC-V core (not only the ALU) needs its own LibreLane config; sequential RTL export is not supported here.
