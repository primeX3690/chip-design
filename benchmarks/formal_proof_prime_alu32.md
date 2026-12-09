# Formal verification: `prime_alu32`

**PROVEN EQUIVALENT (unbounded: all inputs, all time)**

- seed: `seed`
- evolved: `prime_alu32_best.v`
- design type: combinational
- deciding method: `yosys_sat_miter`

| method | ran | equivalent | bounded | seconds | note |
|---|---|---|---|---|---|
| yosys_sat_miter | True | True | False | 0.615 | e \gate.. |

## What this does and does not show

- Equivalence is relative to the seed design; the seed's own correctness is not proven by this check.
- The proof is about Yosys' elaboration of both designs and relies on the SAT/SMT solver being correct.
- Only designs with identical port lists are comparable (mutation never changes the interface).
