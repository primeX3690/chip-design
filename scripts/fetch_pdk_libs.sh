#!/usr/bin/env bash
# Fetch open-PDK Liberty files (GF180MCU 7-track 5V, ASAP7 7.5-track RVT TT) from OpenROAD-flow-scripts and build the
# "usable" libraries (fill/tap/clock/delay/scan/latch cells removed) used by scripts/h2h_direct.py and scripts/ppa_h2h.py.
set -euo pipefail
cd "$(dirname "$0")/.."
T=$(mktemp -d)
git clone -q --depth 1 --filter=blob:none --sparse https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts "$T/orfs"
(cd "$T/orfs" && git sparse-checkout set flow/platforms/gf180/lib flow/platforms/asap7/lib/NLDM)
zcat "$T/orfs/flow/platforms/gf180/lib/gf180mcu_fd_sc_mcu7t5v0__tt_025C_5v00.lib.gz" > "$T/gf180_raw.lib"
python3 scripts/make_usable_lib.py "$T/gf180_raw.lib" libs/gf180mcu_7t5v0_usable.lib
python3 - "$T/orfs/flow/platforms/asap7/lib/NLDM" "$T/asap7_raw.lib" <<'PY'
import gzip, os, re, sys
base, out = sys.argv[1], sys.argv[2]
names = ["SIMPLE_RVT_TT_nldm_211120", "INVBUF_RVT_TT_nldm_220122", "AO_RVT_TT_nldm_211120", "OA_RVT_TT_nldm_211120"]
head, bodies = None, []
for n in names:
    t = gzip.open(os.path.join(base, f"asap7sc7p5t_{n}.lib.gz"), "rt").read()
    first = re.search(r"\n[ \t]*cell\s*\(", t).start()
    head = head or t[:first]
    bodies.append(t[first:t.rstrip().rfind("}")])
open(out, "w").write(head + "".join(bodies) + "\n}\n")
PY
python3 scripts/make_usable_lib.py "$T/asap7_raw.lib" libs/asap7_rvt_tt_usable.lib "*ckinvdc*" "*tie*" "*decap*" "*fill*" "*dly*" "*bufh*"
rm -rf "$T"
echo "done: libs/gf180mcu_7t5v0_usable.lib libs/asap7_rvt_tt_usable.lib"
