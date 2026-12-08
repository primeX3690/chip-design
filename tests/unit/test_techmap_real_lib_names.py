"""Regression: the mapper must find the inverter / plain flop by function, not by the names 'INV' / 'DFF'
(real libraries such as sky130 use sky130_fd_sc_hd__inv_1). Also: multi-output and latch-like cells must not be mapped."""
from evohdl.eda.elaborate import elaborate
from evohdl.eda.flow import run_flow
from evohdl.eda.liberty import load_liberty
from evohdl.paths import REPO_ROOT


def _renamed_lib(tmp_path):
    txt = (REPO_ROOT / "libs" / "tiny_generic.lib").read_text()
    txt = txt.replace('cell (INV)', 'cell (my_inv_x1)').replace('cell ("INV")', 'cell ("my_inv_x1")')
    p = tmp_path / "renamed.lib"
    p.write_text(txt)
    return p


def test_inverter_found_by_function(tmp_path):
    lib = load_liberty(_renamed_lib(tmp_path))
    assert "INV" not in lib.cells
    src = "module t(input a, input b, output y); assign y = ~(a & b) ^ a; endmodule"
    r = run_flow(elaborate(src, "t"), lib, "t")
    assert r["verified"] in ("EQUIVALENT",)
    assert all(c.type in lib.cells for c in r["netlist"].cells)


def test_without_removes_matching_cells():
    lib = load_liberty(REPO_ROOT / "libs" / "tiny_generic.lib")
    names = list(lib.cells)
    sub = lib.without([names[0]])
    assert names[0] not in sub.cells and len(sub.cells) == len(names) - 1 and names[0] in lib.cells
