# Sky130 PPA: baseline vs RL-optimized (LibreLane P&R + OpenSTA)

A row is a result only with status OK AND post-route CEC PASS. `-` means not measured.

| design | variant | status | post-route CEC | cell area um2 | WNS ns | TNS ns | power W |
|---|---|---|---|---|---|---|---|
| rl_tile | baseline | OK | UNKNOWN | 70632.7 | -4.35074 | -252.38 | 0.0861648 |
| rl_tile | rl_optimized | FLOW_ERROR | PASS | 84025.6 | -5.62358 | -669.883 | 0.0942274 |
| picorv32_alu | baseline | OK | PASS | 11577.4 | -1.76404 | -30.2881 | 0.000806139 |
| picorv32_alu | rl_optimized | FLOW_ERROR | PASS | 10059.6 | -7.50088 | -117.041 | 0.000664435 |
