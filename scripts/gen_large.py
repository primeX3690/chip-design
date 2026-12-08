#!/usr/bin/env python3
"""Generate the 50k+ gate scale benchmarks into benchmarks/large/ (plain behavioural Verilog, same subset as benchmarks/rtl)."""
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "benchmarks" / "large"
OUT.mkdir(parents=True, exist_ok=True)


def w(name, text):
    (OUT / f"{name}.v").write_text(text.strip() + "\n")


w("lg_mul96", "module lg_mul96(input [95:0] a, input [95:0] b, output [191:0] p); assign p = a * b; endmodule")
w("lg_mac96", "module lg_mac96(input [95:0] a, input [95:0] b, input [191:0] c, output [191:0] p); assign p = a * b + c; endmodule")
w("lg_add4096", "module lg_add4096(input [4095:0] a, input [4095:0] b, output [4096:0] s); assign s = a + b; endmodule")
terms = "+".join(f"x[{i}]" for i in range(1024))
w("lg_popcnt1024", f"module lg_popcnt1024(input [1023:0] x, output [10:0] c);\n  assign c = {terms};\nendmodule")
w("lg_shift1024", "module lg_shift1024(input [1023:0] x, input [9:0] s, output [1023:0] y); assign y = x << s; endmodule")
w("lg_mulsum64", """
module lg_mulsum64(input [63:0] a, input [63:0] b, input [63:0] c, input [63:0] d, output [128:0] p);
  assign p = a * b + c * d;
endmodule""")
print("wrote", sorted(f.name for f in OUT.glob("*.v")))
