# EvoHDL as the synthesis step of OpenLane / OpenROAD flows

`python -m evohdl.eda synth rtl.v --top TOP --lib sky130_fd_sc_hd__tt_025C_1v80.lib --out TOP.nl.v [--objective delay --target-period 4.0] --lec`
writes a gate-level Verilog netlist with **real bus ports** (`a[7:0]`), cell names from the given Liberty, and a JSON report. The netlist is
verified inside the flow (SAT) and, with `--lec`, again by Yosys' own `equiv` engine. Exit status is non-zero if either proves a mismatch.

* **OpenLane 2**: `evohdl_step.py` registers `EvoHDL.Synthesis` and is substituted for `Yosys.Synthesis` through one config entry (see the file
  header). **Untested inside a live OpenLane run** -- the engine is tested, the glue is not.
* **OpenLane 1 / plain OpenROAD scripts**: run `synth` yourself and point the flow at the produced netlist (`SYNTH_...` skipping / `read_verilog`).
* Limits: one Verilog file in, flat output, combinational + simple clocked designs in the supported Verilog subset, no hierarchy preservation.
