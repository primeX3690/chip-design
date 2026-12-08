#!/usr/bin/env python3
"""Write a Liberty file without 'don't use' cells (fill/tap/antenna/clock-tree/delay/scan/latch/ICG/hold...), so Yosys/ABC and
the native mapper see exactly the same cell set. usage: make_usable_lib.py in.lib out.lib [fnmatch patterns...]"""
import fnmatch, re, sys
DEFAULT = ["*clk*", "*dly*", "*hold*", "*antenna*", "*fill*", "*endcap*", "*tap*", "*icg*", "*sdff*", "*lat*", "*probe*",
           "*tie*", "*bufz*", "*invz*", "*ebuf*", "*einv*", "*lpflow*", "*decap*", "*diode*", "*macro*"]
src, dst = sys.argv[1], sys.argv[2]
like = None
if len(sys.argv) > 4 and sys.argv[3] == "--like":      # keep exactly the cells present in another Liberty (other corner of the same library)
    like = set(re.findall(r'cell\s*\(\s*"?([^")\s]+)"?\s*\)', open(sys.argv[4]).read()))
    sys.argv = sys.argv[:3]
pats = sys.argv[3:] or DEFAULT
t = open(src).read()
out, i, dropped, kept = [], 0, 0, 0
for m in re.finditer(r'\n[ \t]*cell\s*\(\s*"?([^")\s]+)"?\s*\)\s*\{', t):
    if m.start() < i:
        continue
    d, j = 1, m.end()
    while d:
        c = t[j]; d += (c == "{") - (c == "}"); j += 1
    name = m.group(1)
    if (like is not None and name not in like) or (like is None and any(fnmatch.fnmatch(name.lower(), p) for p in pats)):
        out.append(t[i:m.start()]); i = j; dropped += 1
    else:
        kept += 1
out.append(t[i:])
open(dst, "w").write("".join(out))
print(f"kept {kept} cells, dropped {dropped}")
