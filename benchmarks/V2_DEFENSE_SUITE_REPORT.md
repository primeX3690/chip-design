# EvoHDL v2 Batch C verification

**Prompt 3 = CLOSED (Ready for Prompt 4)**

Batch C passed the pre-silicon synthesis and gate-level closure checks. Foundry characterization and post-route measurements remain part of physical-design signoff.

Batch C applies opt-in protection to mapped blocks. The functional proof compares primary outputs and state-cut inputs under the provisioned key, with scan enable held low when scan is present. Replica equality and safe-state parity are the state invariants used by the proof. The generated safety cells carry `keep`, `DONT_TOUCH`, and `NO_RETIME` attributes.

## Regression measurements

| Check | Result | Peak RSS (KiB) |
|---|---|---:|
| C++17 kernel build (`make -C native -j2`) | PASS | 769,848 |
| `bash native/selftest.sh` with Batch C primitive checks | PASS | 551,692 |
| Focused Batch A, B, and C suite with protected regions and endpoint locks | 27 passed | 159,312 |
| Full unit suite before endpoint locking | 376 passed, 1 skipped | 767,488 |
| Hierarchical CLI smoke test, four placements across two regions | EQUIVALENT | 59,556 |
| Yosys read-back of hierarchical CLI netlist | PASS, zero problems | 16,748 |
| 10B-gate hierarchical regression | EQUIVALENT | 271,024 |

The capacity regression processed 10,000,031,965 AND nodes across 30,695 tiles and 960 regions. The master and worker peaked at 264.67 MiB and 154.99 MiB. Leaf, intra-region, and inter-region equivalence all passed.

## PicoRV32 comparison

The protected arm uses the verified Batch B scan bundle, a hash-checked input netlist, TMR on 1,597 scalar registers, and eight key bits. The Yosys+ABC reference was synthesized from the same PicoRV32 RTL during the previous Batch C regression run. Both arms use the same SKY130 Liberty, a 50 ns cycle, and the same pre-layout timing and switching models. The power figures are model estimates. Positive percentages denote improvement.

| Metric | Batch C TMR + locking | Fresh Yosys+ABC | Improvement |
|---|---:|---:|---:|
| Mapped cell area (µm²) | 265,356.9984 | 77,041.3888 | −244.4343% |
| Estimated total power (mW) | 0.1983658133 | 0.2173013642 | +8.7140% |
| Estimated maximum frequency (MHz) | 66.66710928 | 81.41247573 | −18.1119% |
| Setup WNS at 50 ns (ns) | +35.00009959 | +37.71687028 | |
| Peak RSS per arm (KiB) | 355,564 | 178,292 | −99.4279% |
| Formal equivalence | EQUIVALENT, correct key and scan disabled | EQUIVALENT | |

Yosys read-back preserved the protected instance types, pin connectivity, and protection attributes. Of 4,096 sampled single-lane upsets, all preserved the functional output vector and raised `tmr_scrub_err`. The samples covered 2,756 distinct TMR lanes.

The native planner allocated four key bits to internal sites and four to the output boundary. It inserted 307 output locks and eight locks shared by uncovered register D-input groups. The output locks cover tied, register-driven, and combinational ports. Raw internal fanout remains on the original signal, and the D-input locks leave clock, reset, and scan controls on their original signals. Each inserted XOR or XNOR carries `DONT_TOUCH` and `NO_RETIME`.

| Locking criterion | Measured | Target |
|---|---:|---:|
| Functional output bits in transitive key fanout | **307/307 (100%)** | >90.0% |
| Wrong-key bitwise corruption across 4,096 samples | **50.8546%** | >45.0% |
| Correct-key LEC with scan disabled | **EQUIVALENT** | PASS |

The denominator is the same 307 functional output bits used in the previous run. The previous internal-only placement reached 58 of those bits and produced 5.9080% bitwise corruption under a shared-state cut. With endpoint locking, D-pin bitwise corruption is 9.1088%. The reported corruption rates are sampled means across wrong keys and shared-state vectors.

## Hierarchical integration

`synth-hier` maps each distinct RTL block once and streams it into the native v15 region ILM flow. A manifest gives the ordered placements and selects from the enabled `tmr`, `set`, `lock`, `sca`, `fsm`, and `lockstep` passes per block. Adjacent functional data widths must match. The generated top exposes the shared clock, evaluation phase, and key and exports per-instance diagnostic outputs separately from the chained data ports. The emitted Verilog and `.evt` store contain the protected block artifacts. Protection flags survive leaf extraction, composition, and region extraction. The native size passes skip flagged cells.

The data-boundary proof composes the block LEC results with the existing native region miter. Keyed blocks enter the timing analysis in the provisioned-key mode. WDDL blocks require stable inputs during evaluation. The hierarchical RTL fixture exercised all five requested passes across two regions and passed local and inter-region LEC. The 10B-gate generator run measures capacity on the existing generator path. Protection across regions was verified on the RTL fixture.

## Control and crypto fixtures

| Design | Formal LEC | Single-bit TMR cases | Output survival | Alarm detection |
|---|---|---:|---:|---:|
| Controller with safe-state encoding and lockstep | EQUIVALENT | 4,096 | 100% | 100% |
| Registered Keccak χ | EQUIVALENT | 4,096 | 100% | 100% |
| Combinational Keccak χ with WDDL | EQUIVALENT | n/a | n/a | n/a |

| Locked design | Correct-key LEC | Wrong-key output bits changed | Wrong-key D-pin bits changed |
|---|---|---:|---:|
| Controller, 1 key bit | EQUIVALENT | 100.0000% | 25.0000% |
| Combinational Keccak χ, 5 key bits | EQUIVALENT | 51.2354% | n/a |

The controller's four output locks sit after the state cut, so all four ports respond to its single wrong key. For the combinational χ fixture, the variance of estimated capacitive charge energy across 1,024 settled cycles fell from 0.0003403132 pJ² to 0.00003731203 pJ², a reduction of 89.0360%. The calculation uses Liberty pin capacitance and the precharge/evaluate sequence. Peak RSS for the small benchmark run was 160,316 KiB.

## Scope of the physical checks

- SET insertion requires the supplied Liberty to contain a characterized non-inverting delay buffer and a two-input Muller C-element. The aperture estimate uses minimum rise and fall delay over the characterized grid and deducts the specified upper bound for the raw path. Native STA measures steady-state setup timing. The timed test injects 99 ps rising and falling transients into a synthetic 200 ps delay model. Foundry characterization and routed PVT data are needed for silicon-level pulse rejection.
- The dual-rail transform operates on a combinational block synthesized as the selected top. `sca_eval` supplies the precharge/evaluate phase. Together with its complementary rail, every paired net settles to `00` in precharge and a one-hot value in evaluation. Physical power variance depends on paired placement, routing, and extracted parasitics.
- Safe-state encoding assumes named scalar state registers on one clock and uses the all-zero codeword as the recovery state. The test suite exercises every one-bit upset in a three-bit state machine and verifies minimum Hamming distance three. State encoding runs before scan insertion so scan can skip the protected state and parity registers. The combined CLI test verified one scan lane and six protected state and parity registers. Lockstep exposes a mismatch signal for supervisory recovery.
- TMR fault simulation flips one stored replica bit per case. This measures digital masking and alarm behavior under the sampled model. Estimating a silicon SEU survival rate also requires a radiation upset model and layout separation data.
- Correct-key equivalence checks function. Wrong-key corruption measures output differences under sampled inputs, state cuts, and keys. Reverse-engineering resistance remains unverified.

## Reproduce

Run the checks sequentially with `EVOHDL_MAX_THREADS=2`, `OMP_NUM_THREADS=2`, and `/usr/bin/time -v`. Compare the PicoRV32 protected arm with `python benchmarks/run_v2_batch_c.py picorv32 --out <dir>` and the fresh Yosys+ABC arm with `python benchmarks/run_v2_batch_c.py yosys --out <dir>`. Run `python benchmarks/run_v2_batch_c.py small --out <dir>` for control and Keccak χ fixtures.

Use the individual protection flags on `synth` or `flow`. `--defense-grade` selects TMR, safe-state encoding, and lockstep for a sequential block. Add `--fsm-state` when state bits use names other than `state`. Select individual registers with `--rad-hard-regs`. Add `--logic-lock BITS --logic-key-file key.hex` to provide a provisioning key. `BITS` sets the key width. A key bit can drive multiple protected gates. SET filtering uses `--set-filter --set-delay-cell CELL --set-guard-cell CELL`. For WDDL, synthesize the combinational block as the top with `--sca-shield --sca-modules TOP` and connect `sca_eval` to the two-phase controller.

For a two-block hierarchy, put the RTL paths and pass selections in a manifest. The paths are relative to the manifest. The `top` entry per block identifies its RTL module. Each name in `placements` selects one instance. A placement such as `{"module": "alu", "count": 4}` repeats a block.

```json
{
  "top": "chip",
  "modules": {
    "control": {"rtl": "control.v", "passes": ["tmr", "fsm"]},
    "alu": {"rtl": "alu.v", "passes": ["lock"]}
  },
  "placements": ["control", "alu"]
}
```

```sh
evohdl synth-hier chain.json --out chip.v --report chip.json --region-tiles 1 \
  --rad-hard-tmr --safe-fsm --logic-lock 8 --logic-key-file key.hex
```
