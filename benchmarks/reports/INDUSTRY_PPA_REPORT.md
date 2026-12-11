# Industry PPA comparison

The flows share the same normalized RTL and Liberty corner. Area uses LEF dimensions when present.
OpenROAD measures timing and power before placement. Positive WNS deltas indicate improved slack.
Deltas use (EvoHDL − ABC) / |ABC|, expressed as percentages. A zero baseline leaves the delta blank.
The LEC scope covers top-level outputs and all fixed state-cell inputs over shared cut points.
Runtime and peak RSS cover mapping. RSS is the sampled sum of the mapper and its child processes.
The summary uses decimal MB for peak RSS. The CSV includes both MB and MiB.
At effort 1, EvoHDL balances and maps once when a cone exceeds 10,000 ANDs or 800 inputs.
Smaller cones use the fast area profile with a single remapping chain.
Yosys resolves explicit undefined bits to zero in the shared reference.
Blank metrics indicate unavailable readings. The CSV includes diagnostics and proof status.

Tools used were Yosys 0.52 (git sha1 fee39a3284c90249e1d9684cf6944ffbbcbb8f90), UC Berkeley, ABC 1.01 (compiled May  4 2025 16:37:33), and OpenROAD `ghcr.io/librelane/librelane:3.0.17`.

| Design | PDK | Corner | ABC flow | Cells | Area µm² (Δ%) | Delay ns (Δ%) | WNS ns (Δ%) | Power µW | Peak RSS MB | Seconds | LEC | Status |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| adder | SKY130 | tt_025C_1v80 | abc_liberty | 385 / 759 | 3508.36 / 4434.25 (-20.88%) | 49.421 / 21.0611 (+134.66%) | -39.421 / -11.0611 (-256.39%) | 146.312 / 193.101 | 147.52 / 59.59 | 17.053 / 1.217 | EQUIVALENT / EQUIVALENT | PASS |
| adder | SKY130 | tt_025C_1v80 | resyn2 | 385 / 1059 | 3508.36 / 5021.07 (-30.13%) | 49.421 / 10.5188 (+369.83%) | -39.421 / -0.518809 (-7498.36%) | 146.312 / 232.203 | 147.52 / 59.41 | 17.053 / 1.693 | EQUIVALENT / EQUIVALENT | PASS |
| adder | SKY130 | tt_025C_1v80 | dc2 | 385 / 961 | 3508.36 / 4484.3 (-21.76%) | 49.421 / 11.4072 (+333.24%) | -39.421 / -1.40718 (-2701.42%) | 146.312 / 199.932 | 147.52 / 59.62 | 17.053 / 2.447 | EQUIVALENT / EQUIVALENT | PASS |
| ctrl | SKY130 | tt_025C_1v80 | abc_liberty | 72 / 71 | 345.331 / 395.379 (-12.66%) | 0.634558 / 0.657674 (-3.51%) | 9.36544 / 9.34233 (+0.25%) | 9.63834 / 9.47105 | 179.26 / 47.27 | 38.078 / 1.079 | EQUIVALENT / EQUIVALENT | PASS |
| ctrl | SKY130 | tt_025C_1v80 | resyn2 | 72 / 78 | 345.331 / 375.36 (-8.00%) | 0.634558 / 0.564463 (+12.42%) | 9.36544 / 9.43554 (-0.74%) | 9.63834 / 9.91761 | 179.26 / 47.74 | 38.078 / 0.791 | EQUIVALENT / EQUIVALENT | PASS |
| ctrl | SKY130 | tt_025C_1v80 | dc2 | 72 / 79 | 345.331 / 359.094 (-3.83%) | 0.634558 / 0.454327 (+39.67%) | 9.36544 / 9.54567 (-1.89%) | 9.63834 / 9.4889 | 179.26 / 47.4 | 38.078 / 1.202 | EQUIVALENT / EQUIVALENT | PASS |
| s27 | SKY130 | tt_025C_1v80 | abc_liberty | 10 / 11 | 90.0864 / 105.101 (-14.29%) | 0.637489 / 0.636307 (+0.19%) | 9.24496 / 9.2314 (+0.15%) | 14.1633 / 14.3415 | 178.13 / 45.18 | 21.823 / 0.944 | EQUIVALENT / EQUIVALENT | PASS |
| s27 | SKY130 | tt_025C_1v80 | resyn2 | 10 / 13 | 90.0864 / 107.603 (-16.28%) | 0.637489 / 0.622899 (+2.34%) | 9.24496 / 9.25425 (-0.10%) | 14.1633 / 14.8164 | 178.13 / 45.09 | 21.823 / 1.325 | EQUIVALENT / EQUIVALENT | PASS |
| s27 | SKY130 | tt_025C_1v80 | dc2 | 10 / 13 | 90.0864 / 107.603 (-16.28%) | 0.637489 / 0.622899 (+2.34%) | 9.24496 / 9.25425 (-0.10%) | 14.1633 / 14.8164 | 178.13 / 45.1 | 21.823 / 1.046 | EQUIVALENT / EQUIVALENT | PASS |
| s298 | SKY130 | tt_025C_1v80 | abc_liberty | 61 / 58 | 531.76 / 536.765 (-0.93%) | 1.5956 / 1.34249 (+18.85%) | 8.32566 / 8.56217 (-2.76%) | 70.0199 / 73.3191 | 178.83 / 46.27 | 37.69 / 1.092 | EQUIVALENT / EQUIVALENT | PASS |
| s298 | SKY130 | tt_025C_1v80 | resyn2 | 61 / 76 | 531.76 / 583.059 (-8.80%) | 1.5956 / 0.999459 (+59.65%) | 8.32566 / 8.87091 (-6.15%) | 70.0199 / 74.0237 | 178.83 / 46.37 | 37.69 / 0.92 | EQUIVALENT / EQUIVALENT | PASS |
| s298 | SKY130 | tt_025C_1v80 | dc2 | 61 / 73 | 531.76 / 575.552 (-7.61%) | 1.5956 / 1.30211 (+22.54%) | 8.32566 / 8.63296 (-3.56%) | 70.0199 / 70.3909 | 178.83 / 46.18 | 37.69 / 0.738 | EQUIVALENT / EQUIVALENT | PASS |
| uart | SKY130 | tt_025C_1v80 | abc_liberty | 2235 / 2377 | 25996.2 / 26704.4 (-2.65%) | 4.81038 / 0.025205 (+18985.02%) | 3.53282 / 5.96477 (-40.77%) | 3203.73 / 3290.09 | 159.79 / 69.13 | 196.075 / 4.397 | EQUIVALENT / EQUIVALENT | PASS |
| uart | SKY130 | tt_025C_1v80 | resyn2 | 2235 / 2934 | 25996.2 / 27277.4 (-4.70%) | 4.81038 / 0.025205 (+18985.02%) | 3.53282 / 5.86486 (-39.76%) | 3203.73 / 3271.2 | 159.79 / 79.16 | 196.075 / 7.974 | EQUIVALENT / EQUIVALENT | PASS |
| uart | SKY130 | tt_025C_1v80 | dc2 | 2235 / 2892 | 25996.2 / 27222.4 (-4.50%) | 4.81038 / 0.025205 (+18985.02%) | 3.53282 / 5.84981 (-39.61%) | 3203.73 / 3272.18 | 159.79 / 79.79 | 196.075 / 5.432 | EQUIVALENT / EQUIVALENT | PASS |
| spi | SKY130 | tt_025C_1v80 | abc_liberty | 185 / 150 | 1836.76 / 1864.29 (-1.48%) | 0.048276 / 0.026061 (+85.24%) | 6.16263 / 6.68313 (-7.79%) | 207.638 / 253.069 | 163.13 / 47.23 | 19.14 / 2.172 | EQUIVALENT / EQUIVALENT | PASS |
| spi | SKY130 | tt_025C_1v80 | resyn2 | 185 / 200 | 1836.76 / 1875.55 (-2.07%) | 0.048276 / 0.026061 (+85.24%) | 6.16263 / 7.75148 (-20.50%) | 207.638 / 187.428 | 163.13 / 46.92 | 19.14 / 1.611 | EQUIVALENT / EQUIVALENT | PASS |
| spi | SKY130 | tt_025C_1v80 | dc2 | 185 / 208 | 1836.76 / 1913.08 (-3.99%) | 0.048276 / 0.026061 (+85.24%) | 6.16263 / 7.66776 (-19.63%) | 207.638 / 188.41 | 163.13 / 47.07 | 19.14 / 1.079 | EQUIVALENT / EQUIVALENT | PASS |
| serv | SKY130 | tt_025C_1v80 | abc_liberty | 2962 / 3440 | 53714 / 51692.1 (+3.91%) | 15.5642 / 13.302 (+17.01%) | -5.69077 / -3.67642 (-54.79%) | 7430.01 / 7443.8 | 140.6 / 72.09 | 25.162 / 8.314 | EQUIVALENT / EQUIVALENT | PASS |
| serv | SKY130 | tt_025C_1v80 | resyn2 | 2962 / 3938 | 53714 / 52608 (+2.10%) | 15.5642 / 12.6084 (+23.44%) | -5.69077 / -2.97127 (-91.53%) | 7430.01 / 7400.73 | 140.6 / 91.18 | 25.162 / 11.926 | EQUIVALENT / EQUIVALENT | PASS |
| serv | SKY130 | tt_025C_1v80 | dc2 | 2962 / 3821 | 53714 / 52455.3 (+2.40%) | 15.5642 / 12.8526 (+21.10%) | -5.69077 / -3.21823 (-76.83%) | 7430.01 / 7451.69 | 140.6 / 88.27 | 25.162 / 8.892 | EQUIVALENT / EQUIVALENT | PASS |
| picorv32 | SKY130 | tt_025C_1v80 | abc_liberty | 6455 / 5707 | 81635.8 / 77041.4 (+5.96%) | 14.1973 / 12.2434 (+15.96%) | -4.47924 / -2.49764 (-79.34%) | 8891.94 / 8942.74 | 154.82 / 103.88 | 7.942 / 6.065 | EQUIVALENT / EQUIVALENT | PASS |
| picorv32 | SKY130 | tt_025C_1v80 | resyn2 | 6455 / 8509 | 81635.8 / 78997 (+3.34%) | 14.1973 / 19.5736 (-27.47%) | -4.47924 / -9.83008 (+54.43%) | 8891.94 / 8758.57 | 154.82 / 141.19 | 7.942 / 7.36 | EQUIVALENT / EQUIVALENT | PASS |
| picorv32 | SKY130 | tt_025C_1v80 | dc2 | 6455 / 8738 | 81635.8 / 79451.2 (+2.75%) | 14.1973 / 21.1998 (-33.03%) | -4.47924 / -11.5045 (+61.07%) | 8891.94 / 8980.45 | 154.82 / 139.93 | 7.942 / 4.281 | EQUIVALENT / EQUIVALENT | PASS |
| ibex | SKY130 | tt_025C_1v80 | abc_liberty | 16748 / 14079 | 137479 / 124916 (+10.06%) | 0 / 0 | -17.0344 / -16.8687 (-0.98%) | 4045.95 / 8917.65 | 217.92 / 199.99 | 25.027 / 72.63 | EQUIVALENT / EQUIVALENT | PASS |
| ibex | SKY130 | tt_025C_1v80 | resyn2 | 16748 / 17984 | 137479 / 131044 (+4.91%) | 0 / 0 | -17.0344 / -18.348 (+7.16%) | 4045.95 / 27282.2 | 217.92 / 421.92 | 25.027 / 124.739 | EQUIVALENT / EQUIVALENT | PASS |
| ibex | SKY130 | tt_025C_1v80 | dc2 | 16748 / 17457 | 137479 / 128672 (+6.84%) | 0 / 0 | -17.0344 / -22.0129 (+22.62%) | 4045.95 / 22445.3 | 217.92 / 390.61 | 25.027 / 58.913 | EQUIVALENT / EQUIVALENT | PASS |
| adder | ASAP7 | RVT_TT_NLDM | abc_liberty | 384 / 722 | 50.1989 / 63.8896 (-21.43%) | 3.96471 / 2.17972 (+81.89%) | 6.03529 / 7.82028 (-22.83%) | 5.72505 / 5.96848 | 416.59 / 120.35 | 53.14 / 3.825 | EQUIVALENT / EQUIVALENT | PASS |
| adder | ASAP7 | RVT_TT_NLDM | resyn2 | 384 / 867 | 50.1989 / 68.1469 (-26.34%) | 3.96471 / 2.13453 (+85.74%) | 6.03529 / 7.86547 (-23.27%) | 5.72505 / 7.29672 | 416.59 / 120.49 | 53.14 / 3.103 | EQUIVALENT / EQUIVALENT | PASS |
| adder | ASAP7 | RVT_TT_NLDM | dc2 | 384 / 913 | 50.1989 / 69.5758 (-27.85%) | 3.96471 / 2.00938 (+97.31%) | 6.03529 / 7.99062 (-24.47%) | 5.72505 / 7.19058 | 416.59 / 120.51 | 53.14 / 4.09 | EQUIVALENT / EQUIVALENT | PASS |
| ctrl | ASAP7 | RVT_TT_NLDM | abc_liberty | 65 / 64 | 4.56354 / 5.01552 (-9.01%) | 0.127347 / 0.116068 (+9.72%) | 9.87265 / 9.88393 (-0.11%) | 0.245929 / 0.250423 | 416.31 / 108.37 | 124.677 / 3.796 | EQUIVALENT / EQUIVALENT | PASS |
| ctrl | ASAP7 | RVT_TT_NLDM | resyn2 | 65 / 64 | 4.56354 / 4.86972 (-6.29%) | 0.127347 / 0.084668 (+50.41%) | 9.87265 / 9.91533 (-0.43%) | 0.245929 / 0.223354 | 416.31 / 108.13 | 124.677 / 2.056 | EQUIVALENT / EQUIVALENT | PASS |
| ctrl | ASAP7 | RVT_TT_NLDM | dc2 | 65 / 66 | 4.56354 / 4.84056 (-5.72%) | 0.127347 / 0.097668 (+30.39%) | 9.87265 / 9.90233 (-0.30%) | 0.245929 / 0.216596 | 416.31 / 108.05 | 124.677 / 2.969 | EQUIVALENT / EQUIVALENT | PASS |
| s27 | ASAP7 | RVT_TT_NLDM | abc_liberty | 10 / 12 | 1.3122 / 1.51632 (-13.46%) | 0.116533 / 0.088687 (+31.40%) | 9.86589 / 9.89204 (-0.26%) | 0.423727 / 0.438366 | 416.33 / 106.15 | 85.464 / 3.442 | EQUIVALENT / EQUIVALENT | PASS |
| s27 | ASAP7 | RVT_TT_NLDM | resyn2 | 10 / 14 | 1.3122 / 1.56006 (-15.89%) | 0.116533 / 0.09727 (+19.80%) | 9.86589 / 9.8827 (-0.17%) | 0.423727 / 0.43635 | 416.33 / 105.6 | 85.464 / 1.522 | EQUIVALENT / EQUIVALENT | PASS |
| s27 | ASAP7 | RVT_TT_NLDM | dc2 | 10 / 14 | 1.3122 / 1.56006 (-15.89%) | 0.116533 / 0.09727 (+19.80%) | 9.86589 / 9.8827 (-0.17%) | 0.423727 / 0.43635 | 416.33 / 105.89 | 85.464 / 1.385 | EQUIVALENT / EQUIVALENT | PASS |
| s298 | ASAP7 | RVT_TT_NLDM | abc_liberty | 69 / 65 | 7.88778 / 7.9461 (-0.73%) | 0.21561 / 0.196195 (+9.90%) | 9.76503 / 9.78353 (-0.19%) | 2.13791 / 2.20852 | 416.34 / 107.01 | 75.016 / 3.587 | EQUIVALENT / EQUIVALENT | PASS |
| s298 | ASAP7 | RVT_TT_NLDM | resyn2 | 69 / 75 | 7.88778 / 8.26686 (-4.59%) | 0.21561 / 0.192736 (+11.87%) | 9.76503 / 9.79881 (-0.34%) | 2.13791 / 2.15291 | 416.34 / 107.23 | 75.016 / 3.286 | EQUIVALENT / EQUIVALENT | PASS |
| s298 | ASAP7 | RVT_TT_NLDM | dc2 | 69 / 76 | 7.88778 / 8.35434 (-5.58%) | 0.21561 / 0.198869 (+8.42%) | 9.76503 / 9.79256 (-0.28%) | 2.13791 / 2.16045 | 416.34 / 106.9 | 75.016 / 2.155 | EQUIVALENT / EQUIVALENT | PASS |
| uart | ASAP7 | RVT_TT_NLDM | abc_liberty | 2829 / 3058 | 367.329 / 380.684 (-3.51%) | 4.3346 / 0.006579 (+65785.33%) | 4.3804 / 9.28526 (-52.82%) | 88.8818 / 86.802 | 417.56 / 135.27 | 288.805 / 7.508 | EQUIVALENT / EQUIVALENT | PASS |
| uart | ASAP7 | RVT_TT_NLDM | resyn2 | 2829 / 3466 | 367.329 / 393.587 (-6.67%) | 4.3346 / 0.006579 (+65785.33%) | 4.3804 / 9.33493 (-53.08%) | 88.8818 / 84.7672 | 417.56 / 135.34 | 288.805 / 11.514 | EQUIVALENT / EQUIVALENT | PASS |
| uart | ASAP7 | RVT_TT_NLDM | dc2 | 2829 / 3479 | 367.329 / 395.424 (-7.11%) | 4.3346 / 0.006579 (+65785.33%) | 4.3804 / 9.28527 (-52.82%) | 88.8818 / 84.6783 | 417.56 / 135.09 | 288.805 / 10.599 | EQUIVALENT / EQUIVALENT | PASS |
| spi | ASAP7 | RVT_TT_NLDM | abc_liberty | 213 / 207 | 24.7423 / 24.6839 (+0.24%) | 0.015227 / 0.006579 (+131.45%) | 9.42016 / 9.59271 (-1.80%) | 10.5592 / 11.4298 | 416.4 / 108.06 | 102.965 / 5.116 | EQUIVALENT / EQUIVALENT | PASS |
| spi | ASAP7 | RVT_TT_NLDM | resyn2 | 213 / 256 | 24.7423 / 27.9061 (-11.34%) | 0.015227 / 0.006579 (+131.45%) | 9.42016 / 9.5903 (-1.77%) | 10.5592 / 9.49493 | 416.4 / 107.89 | 102.965 / 8.416 | EQUIVALENT / EQUIVALENT | PASS |
| spi | ASAP7 | RVT_TT_NLDM | dc2 | 213 / 215 | 24.7423 / 24.7277 (+0.06%) | 0.015227 / 0.006579 (+131.45%) | 9.42016 / 9.56558 (-1.52%) | 10.5592 / 11.0314 | 416.4 / 108.17 | 102.965 / 10.085 | EQUIVALENT / EQUIVALENT | PASS |
| serv | ASAP7 | RVT_TT_NLDM | abc_liberty | 6857 / 6024 | 772.142 / 724.699 (+6.55%) | 4.85328 / 2.98413 (+62.64%) | 5.11663 / 6.98585 (-26.76%) | 209.03 / 207.206 | 419.36 / 148.89 | 31.131 / 3.61 | EQUIVALENT / EQUIVALENT | PASS |
| serv | ASAP7 | RVT_TT_NLDM | resyn2 | 6857 / 6380 | 772.142 / 740.197 (+4.32%) | 4.85328 / 2.79979 (+73.34%) | 5.11663 / 7.17996 (-28.74%) | 209.03 / 198.094 | 419.36 / 148.91 | 31.131 / 5.63 | EQUIVALENT / EQUIVALENT | PASS |
| serv | ASAP7 | RVT_TT_NLDM | dc2 | 6857 / 6138 | 772.142 / 743.449 (+3.86%) | 4.85328 / 3.44886 (+40.72%) | 5.11663 / 6.53531 (-21.71%) | 209.03 / 205.2 | 419.36 / 149.07 | 31.131 / 6.972 | EQUIVALENT / EQUIVALENT | PASS |
| picorv32 | ASAP7 | RVT_TT_NLDM | abc_liberty | 10989 / 9940 | 1150.38 / 1080.9 (+6.43%) | 2.43196 / 3.41235 (-28.73%) | 7.54657 / 6.55755 (+15.08%) | 621.856 / 615.495 | 421.44 / 180.34 | 15.88 / 3.728 | EQUIVALENT / EQUIVALENT | PASS |
| picorv32 | ASAP7 | RVT_TT_NLDM | resyn2 | 10989 / 10970 | 1150.38 / 1123.13 (+2.43%) | 2.43196 / 3.48789 (-30.27%) | 7.54657 / 6.49333 (+16.22%) | 621.856 / 531.05 | 421.44 / 189.03 | 15.88 / 12.867 | EQUIVALENT / EQUIVALENT | PASS |
| picorv32 | ASAP7 | RVT_TT_NLDM | dc2 | 10989 / 10799 | 1150.38 / 1111.17 (+3.53%) | 2.43196 / 3.37306 (-27.90%) | 7.54657 / 6.61224 (+14.13%) | 621.856 / 612.977 | 421.44 / 191.4 | 15.88 / 8.56 | EQUIVALENT / EQUIVALENT | PASS |
| ibex | ASAP7 | RVT_TT_NLDM | abc_liberty | 18143 / 15388 | 1954.07 / 1775.28 (+10.07%) | 0 / 0 | 4.4066 / 4.57999 (-3.79%) | 1244.13 / 3062.37 | 426.17 / 260.19 | 19.538 / 32.215 | EQUIVALENT / EQUIVALENT | PASS |
| ibex | ASAP7 | RVT_TT_NLDM | resyn2 | 18143 / 20117 | 1954.07 / 2013.26 (-2.94%) | 0 / 0 | 4.4066 / 4.3768 (+0.68%) | 1244.13 / 1955.31 | 426.17 / 413.4 | 19.538 / 26.646 | EQUIVALENT / EQUIVALENT | PASS |
| ibex | ASAP7 | RVT_TT_NLDM | dc2 | 18143 / 18036 | 1954.07 / 1872.35 (+4.36%) | 0 / 0 | 4.4066 / 4.69942 (-6.23%) | 1244.13 / 1782.29 | 426.17 / 415.95 | 19.538 / 22.594 | EQUIVALENT / EQUIVALENT | PASS |

Metric pairs are ordered EvoHDL / ABC. The `abc_liberty` baseline uses the default Yosys `abc -liberty` script.
Both resyn2 and dc2 use the same final choice and mapping passes.

## ABC recovery runs

ABC retried the rows below with `-l` on the resyn2 rewrite and refactor passes after an abort.
The metrics cover the successful run. The original and recovery logs are retained.

- SKY130 / picorv32

## Input revisions

The CSV records the exact source, PDK and netlist hashes.

- epfl `82d8cc6910419298e713a46644ed59fd3df53038`
- iscas89 `58539b81d9c622a6b55a4cabde5d6b1288b9fe1e`
- picorv32 `ef203c2b0a3fb793280f5114941416c425c5b461`
- serv `f200eb2ed7b69ac1c6b8eddd47654522aeee5ce8`
- ibex `3be5223a8d2700b443bdbb37f9f7a11b4ec65646`
- uart `2b0ad80d0968f201f95506854ad769c8a44abe2b`
- spi `562bf1fd8385410eedb91cec97bddeecee0ec0d9`
- ORFS `122fe36e0a435d654791eea9ac736360b24ab3b3`
