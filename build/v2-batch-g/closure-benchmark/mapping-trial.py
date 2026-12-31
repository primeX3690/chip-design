from pathlib import Path
import sys
from time import monotonic

sys.path.insert(0, str(Path.cwd()))
from benchmarks.run_industry_ppa import CONE, read_blif
from evohdl.eda.liberty import load_liberty
from evohdl.eda.opt import balance, optimize, share_mux_decoders
from evohdl.eda.techmap import techmap

root = Path(__file__).resolve().parent
work = root / "mapping-trial"
work.mkdir(exist_ok=True)
for pdk in sys.argv[1:]:
    start = monotonic()
    original = root / pdk
    if not (original / "pico/cone.blif").exists():
        original = root.parent / "wsl-benchmark" / pdk
    aig = read_blif((original / "pico/cone.blif").read_text(encoding="utf-8"))
    lib = load_liberty(original / "corner.lib")
    decoded = share_mux_decoders(aig)
    print(pdk, 'AIG sizes', aig.num_ands(), decoded.num_ands(), flush=True)
    for tag, graph in (("original", balance(aig)), ("decoded", balance(decoded)),
                       ("optimized", optimize(decoded, effort=2, rounds=2))):
        nl = techmap(graph, lib, objective="area", name=CONE)
        print(pdk, tag, len(nl.cells), nl.area(lib), monotonic() - start, flush=True)
        if tag != "original":
            (work / f"{pdk}-{tag}.v").write_text(nl.to_verilog(lib), encoding="utf-8")
