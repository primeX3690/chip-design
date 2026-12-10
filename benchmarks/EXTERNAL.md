# Adding real benchmark suites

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
