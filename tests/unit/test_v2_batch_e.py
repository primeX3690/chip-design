import ctypes as C
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

import pytest

from evohdl.eda import native
from evohdl.eda.cli import main
from evohdl.eda.liberty import LibCell, Pin, load_liberty
from evohdl.eda.multiphysics import _power_samples, signoff
from evohdl.eda.netlist import CONST0, CONST1, Netlist
from evohdl.eda.sta import Constraints
from evohdl.ip_catalog import generate

ROOT = Path(__file__).resolve().parents[2]


def test_ip_emits_configured_rtl_and_rejects_out_of_range_values(tmp_path):
    report = generate("axi4_lite_interconnect", tmp_path, ["MASTERS=3", "SLAVES=4", "DATA_WIDTH=64"], verify=False)
    assert report["lec"] == "UNRUN"
    assert report["parameters"]["MASTERS"] == 3
    assert "DATA_WIDTH = 64" in Path(report["rtl"]).read_text()
    assert "localparam M=3, S=4" in Path(report["testbench"]).read_text()
    assert not (tmp_path / "lec_certificate.json").exists()
    with pytest.raises(ValueError, match="AXI requires"):
        generate("axi4_lite_interconnect", tmp_path, ["MASTERS=0"], verify=False)


@pytest.mark.skipif(not native.available(), reason="catalog protection checks need the C++ kernel")
def test_catalog_protection_entry_points(tmp_path, capsys):
    cases = ("space_watchdog_tmr", "--rad-hard-tmr"), ("aes256_sha3_engine", "--sca-shield")
    for core, option in cases:
        report = generate(core, tmp_path / core, verify=False)
        leaf = report["protection_sources"][option]
        output = tmp_path / core / "protected.v"
        assert main(["synth", leaf["rtl"], "--top", leaf["top"], "--out", str(output), "--fast", option]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["verified_internal"] == "EQUIVALENT"
        assert result["defense"]["lec"] == "EQUIVALENT"


@pytest.mark.skipif(not native.available(), reason="multiphysics signoff needs the C++ kernel")
def test_placed_2p5d_mesh_derates_timing_and_writes_maps(tmp_path, capsys):
    lib = load_liberty(ROOT / "libs/tiny_generic.lib")
    netlist = Netlist("test", ["a", "b"], ["z"])
    netlist.add_cell("AND2", {"A": "a", "B": "b", "Y": "x"})
    netlist.add_cell("INV", {"A": "x", "Y": "z"})
    placed = tmp_path / "p.def"
    placed.write_text("""VERSION 5.8 ;
DESIGN test ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 100000 100000 ) ;
VIAS 0 ;
END VIAS
COMPONENTS 2 ;
- U1 AND2 + PLACED ( 20000 20000 ) N ;
- U2 INV + FIXED ( 80000 80000 ) N ;
END COMPONENTS
END DESIGN
""")
    config = tmp_path / "chiplets.json"
    config.write_text(json.dumps({"instance_layers": {"U2": 1}, "bump_ohms": 1000, "interface_w_m2k": 20}))
    result = signoff(netlist, lib, Constraints(), placed, grid=2, config=config, output=placed)
    assert result["grid"] == [2, 2, 2] and result["placed_instances"] == 2
    assert 0 < result["max_static_ir_drop_mV"] <= result["max_dynamic_ir_drop_mV"]
    assert result["junction_peak_C"] > 25
    assert result["thermal_ir_wns_ns"] < result["nominal_wns_ns"]
    maps = json.loads(Path(result["maps"]).read_text())
    assert len(maps["junction_C"]) == 2 and len(maps["transient_max_drop_mV"][1]) == 2
    gates = tmp_path / "test.v"
    gates.write_text(netlist.to_verilog(lib))
    assert main(["sta", str(gates), "--mapped", "--top", "test", "--def", str(placed),
                 "--multiphysics-signoff", "--physics-grid", "2", "--physics-model", str(config),
                 "--out", str(tmp_path / "signoff.json")]) == 0
    stats = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert stats[-1]["multiphysics"]["grid"] == [2, 2, 2]


def test_routed_clock_buffers_preserve_clock_gate_activity():
    lib = load_liberty(ROOT / "libs/tiny_generic.lib")
    lib.cells["MODEL_ICG"] = LibCell("MODEL_ICG", 2, pins={"CLK": Pin("CLK", "input", 0.004),
                                                         "EN": Pin("EN", "input"), "GCLK": Pin("GCLK", "output")},
                                     clock_gate=("CLK", "EN", "GCLK"))
    nl = Netlist("tree", ["clk", "d"], ["q"], clock="clk")
    gate = nl.add_cell("MODEL_ICG", {"CLK": "clk", "EN": CONST0, "GCLK": "clock_root"})
    nl.add_cell("BUF", {"A": "clock_root", "Y": "clock_leaf"})
    nl.add_cell("DFF", {"CLK": "clock_leaf", "Q": "q", "D": "d"})
    cells = {c.name: 0 for c in nl.cells}
    gated = _power_samples(nl, lib, Constraints(), cells, 1, None).mean()
    gate.pins["EN"] = CONST1
    ungated = _power_samples(nl, lib, Constraints(), cells, 1, None).mean()
    assert ungated > gated > 0


@pytest.mark.skipif(not (shutil.which("make") and shutil.which("g++") and shutil.which("cc")), reason="native HIL requires C and C++ compilers")
def test_c_harness_and_fmi_exports(tmp_path, capsys):
    rtl = tmp_path / "delay_reg.v"
    rtl.write_text("module delay_reg(input clk, d, output reg q); always @(posedge clk) q<=d; endmodule\n")
    out = tmp_path / "hil"
    assert main(["synth", str(rtl), "--top", "delay_reg", "--fast", "--out", str(tmp_path / "gate.v"),
                 "--export-hil-model", str(out)]) == 0
    model = json.loads(capsys.readouterr().out)["hil"]
    harness = tmp_path / "harness.c"
    harness.write_text('''#include "evohil.h"
#include <assert.h>
#include <math.h>
#include <string.h>
int main(void) {
    evohil *m = evohil_create();
    uint8_t q; uint64_t cycles; double power, temp;
    assert(m && evohil_abi_version()==1 && evohil_pin_count()==2);
    assert(strcmp(evohil_pin_name(0), "d")==0 && strcmp(evohil_pin_name(1), "q")==0);
    assert(evohil_set_pin(m,0,1)==0 && evohil_get_pin(m,1,&q)==0 && q==0);
    assert(evohil_step(m,1)==0 && evohil_get_pin(m,1,&q)==0 && q==1);
    assert(evohil_metrics(m,&cycles,&power,&temp)==0 && cycles==1 && power>0 && isfinite(temp));
    assert(evohil_set_pin(m,1,0)!=0 && evohil_reset(m)==0 && evohil_get_pin(m,1,&q)==0 && q==0);
    evohil_destroy(m);
    return 0;
}
''')
    target = tmp_path / "harness"
    subprocess.run(["cc", "-std=c11", "-I", str(out), str(harness), model["library"], f"-Wl,-rpath,{out}", "-o", str(target)], check=True)
    subprocess.run([str(target)], check=True)
    for major, plat in ((2, "linux64"), (3, "x86_64-linux")):
        with ZipFile(model[f"fmi{major}"]) as archive:
            root = ET.fromstring(archive.read("modelDescription.xml"))
            assert root.attrib["fmiVersion"] == f"{major}.0"
            binary = f"binaries/{plat}/evohil_model.so"
            lib = C.CDLL(str(archive.extract(binary, tmp_path / f"v{major}")))
            version = getattr(lib, f"fmi{major}GetVersion")
            version.restype = C.c_char_p
            assert version() == f"{major}.0".encode()
            _step_fmu(lib, root, major, model["cycle_s"])


def _step_fmu(lib, root, major, dt):
    vp, sz, dbl, flag = C.c_void_p, C.c_size_t, C.c_double, C.c_bool
    ref, values = (C.c_uint32 * 1)(0), (dbl * 1)(1.0)

    def f(name, argtypes, restype=C.c_int):
        fn = getattr(lib, f"fmi{major}{name}")
        fn.argtypes, fn.restype = argtypes, restype
        return fn

    if major == 2:
        model = f("Instantiate", [C.c_char_p, C.c_int, C.c_char_p, C.c_char_p, vp, C.c_int, C.c_int], vp)(
            b"tb", 1, root.attrib["guid"].encode(), None, None, 0, 0)
        assert model and f("EnterInitializationMode", [vp])(model) == 0
        setter = f("SetReal", [vp, vp, sz, vp])
        getter = f("GetReal", [vp, vp, sz, vp])
        assert setter(model, ref, 1, values) == 0 and f("ExitInitializationMode", [vp])(model) == 0
        assert f("DoStep", [vp, dbl, dbl, C.c_int])(model, 0.0, dt, 1) == 0
        ref[0] = 1
        assert getter(model, ref, 1, values) == 0 and values[0] == 1.0
    else:
        model = f("InstantiateCoSimulation", [C.c_char_p] * 3 + [flag] * 4 + [vp, sz, vp, vp, vp], vp)(
            b"tb", root.attrib["instantiationToken"].encode(), None, False, False, False, False, None, 0, None, None, None)
        assert model and f("EnterInitializationMode", [vp, flag, dbl, dbl, flag, dbl])(model, False, 0, 0, False, 0) == 0
        setter = f("SetFloat64", [vp, vp, sz, vp, sz])
        getter = f("GetFloat64", [vp, vp, sz, vp, sz])
        assert setter(model, ref, 1, values, 1) == 0 and f("ExitInitializationMode", [vp])(model) == 0
        event, term, early, last = flag(), flag(), flag(), dbl()
        assert f("DoStep", [vp, dbl, dbl, flag, vp, vp, vp, vp])(
            model, 0.0, dt, True, C.byref(event), C.byref(term), C.byref(early), C.byref(last)) == 0
        assert last.value == dt and not (event.value or term.value or early.value)
        ref[0] = 1
        assert getter(model, ref, 1, values, 1) == 0 and values[0] == 1.0
    f("FreeInstance", [vp], None)(model)
