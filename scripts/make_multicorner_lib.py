#!/usr/bin/env python3
"""
Generate realistic synthetic multi-corner / multi-unit Liberty files from an existing library, to stress-test the multi-PDK path
when the real GF180MCU / ASAP7 `.lib` files are not available offline.

    python scripts/make_multicorner_lib.py                       # writes libs/synth/*.lib from libs/sky130_hd_usable.lib
    python scripts/make_multicorner_lib.py --src my.lib --out build/libs

Variants written (same cell set and logic functions, so results are directly comparable):
    <base>_ss.lib / _ff.lib     slow / fast corners: delays x1.45 / x0.72, transition x1.30 / x0.80, pin caps x1.06 / x0.95
    <base>_gf180like.lib        ns / pF, delays x2.6, caps x2.2, areas x6.3 (5 V-class 7-track cell scale)
    <base>_asap7like.lib        time_unit "1ps", capacitive_load_unit (1,"ff"): the SAME physics as the base lib expressed in ps / fF
                                with delays x0.22 and areas x0.0125 -> after unit normalisation the numbers must equal base x factors
`scripts/multi_pdk_check.py` (or tests/unit/test_multi_pdk_units.py) then asserts: parse OK, units normalised to ns/pF, STA of the same
netlist scales with the corner factor, and the mapped area/period ratios match the construction.
"""
import argparse, re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NUM = r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?"


def scale_block(text, key, f):
    """scale every number in every `key(...) { ... values("...") }` table's values only (index axes handled by caller)."""
    def vals(m):
        body = re.sub(NUM, lambda x: f"{float(x.group(0)) * f:.6g}", m.group(2))
        return m.group(1) + body + m.group(3)
    return re.sub(r'(values\s*\()(.*?)(\)\s*;)', vals, text, flags=re.S)


def transform(text, tfac_delay, tfac_trans, cfac, afac, to_ps_ff=False):
    out_lines = []
    cur_table = None
    # table-aware pass: delay tables (cell_rise/cell_fall) use tfac_delay, transitions use tfac_trans, constraints use 1.0
    def table_sub(m):
        kind, body = m.group(1), m.group(2)
        f = tfac_delay if kind in ("cell_rise", "cell_fall") else tfac_trans if kind.endswith("transition") else 1.0
        tf = 1000.0 if to_ps_ff else 1.0                                       # ns -> ps
        cf = 1000.0 if to_ps_ff else 1.0                                       # pF -> fF
        def vals(mm):
            return mm.group(1) + re.sub(NUM, lambda x: f"{float(x.group(0)) * f * tf:.6g}", mm.group(2)) + mm.group(3)
        def idx1(mm):
            ax = tf * (1.0 if not kind.endswith("constraint") else 1.0)
            return mm.group(1) + re.sub(NUM, lambda x: f"{float(x.group(0)) * ax:.6g}", mm.group(2)) + mm.group(3)
        def idx2(mm):
            ax = cf * cfac if not kind.endswith("constraint") else tf
            return mm.group(1) + re.sub(NUM, lambda x: f"{float(x.group(0)) * ax:.6g}", mm.group(2)) + mm.group(3)
        body = re.sub(r'(values\s*\()(.*?)(\)\s*;)', vals, body, flags=re.S)
        body = re.sub(r'(index_1\s*\()(.*?)(\)\s*;)', idx1, body, flags=re.S)
        body = re.sub(r'(index_2\s*\()(.*?)(\)\s*;)', idx2, body, flags=re.S)
        return f"{kind}{m.group(3)}{{{body}}}"
    text = re.sub(r'\b(cell_rise|cell_fall|rise_transition|fall_transition|rise_constraint|fall_constraint)(\s*\([^)]*\)\s*)\{(.*?)\}',
                  lambda m: table_sub(type("M", (), {"group": lambda self, i, m=m: {1: m.group(1), 2: m.group(3), 3: m.group(2)}[i]})()), text, flags=re.S)
    cf = (1000.0 if to_ps_ff else 1.0) * cfac
    text = re.sub(r'(\n\s*(?:rise_|fall_)?capacitance\s*:\s*)(' + NUM + r')(\s*;)', lambda m: m.group(1) + f"{float(m.group(2)) * cf:.6g}" + m.group(3), text)
    text = re.sub(r'(\n\s*area\s*:\s*)(' + NUM + r')(\s*;)', lambda m: m.group(1) + f"{float(m.group(2)) * afac:.6g}" + m.group(3), text)
    if to_ps_ff:
        text = text.replace('time_unit : "1ns";', 'time_unit : "1ps";')
        text = re.sub(r'capacitive_load_unit\([^)]*\)', 'capacitive_load_unit(1, "ff")', text)
    return text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(ROOT / "libs" / "sky130_hd_usable.lib"))
    ap.add_argument("--out", default=str(ROOT / "libs" / "synth"))
    a = ap.parse_args()
    src = Path(a.src).read_text()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    base = Path(a.src).stem
    variants = {
        "ss": dict(tfac_delay=1.45, tfac_trans=1.30, cfac=1.06, afac=1.0),
        "ff": dict(tfac_delay=0.72, tfac_trans=0.80, cfac=0.95, afac=1.0),
        "gf180like": dict(tfac_delay=2.6, tfac_trans=2.6, cfac=2.2, afac=6.3),
        "asap7like": dict(tfac_delay=0.22, tfac_trans=0.22, cfac=0.25, afac=0.0125, to_ps_ff=True),
    }
    for name, kw in variants.items():
        txt = transform(src, **kw)
        txt = re.sub(r'library\s*\(\s*"([^"]*)"\s*\)', lambda m: f'library ("{m.group(1)}_{name}")', txt, count=1)
        p = out / f"{base}_{name}.lib"
        p.write_text(txt)
        print("wrote", p, f"({len(txt) / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
