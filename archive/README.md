# Archive: not current claims

- `invalidated/`  shown to be WRONG. The `alu_basic` "253 -> 245 cells" result was reward hacking: the evolved design
  tied `zero_flag` to 0. `python -m verification.cec_checker designs/seed/alu_basic.v archive/invalidated/alu_basic_best.v --top alu_basic`
  reports FAIL with a counterexample.
- `unverified/`   `fsm_seqdet`: an earlier Yosys proof exists, but the current gate could not re-check it (UNKNOWN).
- `historical/`   earlier reports, logs and the old README/STATUS. Numbers there were not re-verified.
