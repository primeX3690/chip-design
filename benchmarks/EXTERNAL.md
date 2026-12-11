# Adding real benchmark suites

## Industry PPA runner

`run_industry_ppa.py` discovers EPFL arithmetic and random/control Verilog or BLIF,
ISCAS-89 Verilog, BENCH, or BLIF, full PicoRV32, SERV, and Ibex, and OpenCores UART
and SPI blocks. `--bench-dir` points to the root containing the checkouts.
Use `--fetch` to load public sources and the OpenROAD Flow Scripts Liberty and
LEF assets into the local input directories.

    python benchmarks/run_industry_ppa.py --fetch --bench-dir benchmarks/external --pdk-dir pdk --out-dir build/industry_ppa/reports
    python benchmarks/run_industry_ppa.py --only adder ctrl s27 s298 uart spi serv picorv32 ibex --timeout 1200 --openroad-image ghcr.io/librelane/librelane:3.0.17 --out-dir build/industry_ppa/reports

Use an ORFS checkout, an ORFS platform directory, or a directory containing
`sky130hd` and `asap7` for `--pdk-dir`. SKY130 HD uses TT 25 °C at 1.80 V.
ASAP7 uses the RVT TT NLDM files and 1x LEFs. The runner materializes the
Liberty and LEF files in the run directory, merges compatible Liberty groups
for ABC when a corner is split across files, and measures cell area from LEF
dimensions. The bundled SKY130 Liberty also supports a mapping and formal-only run.
[SKY130 HD platform](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/master/flow/platforms/sky130hd/config.mk) ·
[ASAP7 platform](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/blob/master/flow/platforms/asap7/config.mk)

Ibex source elaboration uses Yosys `read_slang`. Use `--slang-plugin slang` if the
plugin needs to be loaded explicitly, or put an elaborated `ibex_top.v` under
`ibex-build/` in the benchmark directory. When using the checkout, the runner
stages the unused `unused_scramble_inputs` lint sink as a net assignment for
Slang, following `prepare_ibex.sh`. The runner can also take a
`--manifest` with source paths relative to the manifest directory. For example,
`{"designs":[{"name":"my_uart","suite":"riscv","top":"uart_top","files":["uart_top.v","uart_regs.v"],"includes":["rtl"],"clocks":["wb_clk_i"]}]}`.
Clock names can be specified for generated-clock designs and other cases where
the flop clock pin is not wired directly to a top-level port. The default
timing setup uses one common period and ideal clocks.

Yosys normalizes the RTL and maps the flops and supported transparent latches
identically for both arms.
It chooses zero for explicit undefined bits in the shared reference. The
cut-point proof checks the synthesized reference against the emitted gate-level
Verilog with matching state cells. ABC is the primary proof engine, with EvoHDL's
SAT-equivalence engine as a fallback. Explicit power-up register values require
a physical initialization model. At default effort, EvoHDL balances and maps
large cut partitions in one pass. Timing and power use OpenROAD before
placement with estimated activity. Each comparison records mapping wall time
and sampled peak RSS. The Markdown uses decimal MB and the CSV includes both
MB and MiB. The runner writes the CSV and Markdown under `benchmarks/reports/`
by default. Use `--out-dir` to keep a local run alongside the published reports.
Tool logs, HDL, proof records, input hashes, and the command line go under
`build/industry_ppa/`.

Yosys supplies the shared frontend. If it is missing, each selected comparison
is skipped. If only ABC is missing, EvoHDL still maps and proves its netlist and
the selected ABC rows are skipped. These skips allow an offline run to exit
successfully when the available stages pass.

Benchmark sources follow their upstream licenses. [EPFL](https://github.com/lsils/benchmarks) ·
[ISCAS-89 Verilog mirror](https://github.com/zeroasiccorp/logikbench/tree/main/logikbench/benchmarks/iscas89) ·
[PicoRV32](https://github.com/YosysHQ/picorv32) · [SERV](https://github.com/olofk/serv) ·
[Ibex](https://github.com/lowRISC/ibex) · [UART16550](https://github.com/freecores/uart16550) ·
[Tiny SPI](https://github.com/freecores/tiny_spi)

## Flat benchmark runner

The default suite (`benchmarks/suite.json`) is small and partly synthetic. Investors/customers expect public designs.
`bash benchmarks/fetch_external.sh` fetches the public EPFL, PicoRV32 and Ibex sources into the ignored
`benchmarks/external/` directory and records their revisions in `SOURCES.txt`.

    python benchmarks/run_real_benchmarks.py --epfl-dir benchmarks/external/benchmarks --epfl-format blif
    python benchmarks/run_real_benchmarks.py --only picorv32 --yosys-frontend --design picorv32=picorv32:benchmarks/external/picorv32/picorv32.v
    bash benchmarks/prepare_ibex.sh benchmarks/external/ibex benchmarks/external/ibex-build
    python benchmarks/run_real_benchmarks.py --only ibex_comb --design ibex_comb=evohdl_comb:benchmarks/external/ibex-build/ibex_comb.blif

The EPFL GitHub checkout provides 20 arithmetic and random/control circuits. Extract the three MtM BLIF files from the
archive into one directory and pass it to `--epfl-dir`. [Official EPFL archive](https://zenodo.org/records/2572934)

Use `--fast --effort 1` for a reduced mapping search with the same equivalence checks. Pass `--checkpoint FILE` to
retain each completed row during a longer run.
Use `--rewrite-balance --cec-engine abc --cec-timeout 420` to run one rewrite and balance pass, map the result and
allow up to 420 seconds for each ABC equivalence proof.
Adding `--and-inverter-map` limits both mappings to Sky130 AND and inverter cells with two-input cuts. The `hyp` row
uses this configuration.

Ibex preparation requires Yosys with `read_slang`. It extracts the full default `ibex_top` combinational partition at
the state boundaries and saves the sequential wrapper separately. The flat benchmark checks the partition's
equivalence for every boundary input. The reported area and timing cover that partition.

Suggested sources (verify current locations yourself): ISCAS-85/89 `.bench` files, EPFL combinational benchmarks (arithmetic
and random/control), OpenCores arithmetic blocks, PicoRV32 and Ibex arithmetic/ALU modules, open-source FPGA/ASIC demo cores.

## RTL designs
Add entries to a copy of `benchmarks/suite.json`:
```json
{"name": "ibex_alu", "files": ["benchmarks/external/ibex/ibex_alu.sv"], "top": "ibex_alu", "family": "external-rtl"}
```
Designs using generate blocks, functions, packages, `$signed` etc. are outside the native subset: they still get the Yosys
baselines and are reported as "native: unsupported / pre-pass n/a" (that is the honest picture of today's coverage). Extending
the parser/elaborator to cover them is the main engineering path to wider applicability.

## AIGER / BENCH circuits
`python -m evohdl.eda bench run-dir benchmarks/external` runs the native flow on `.bench`/`.aag` files (no Yosys comparison for
these; for a Yosys comparison provide Verilog).

Run: `python -m evohdl.eda compare --suite my_suite.json --lib <real.lib>`
