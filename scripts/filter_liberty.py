#!/usr/bin/env python3
"""Write a copy of a Liberty file with cells matching fnmatch patterns removed (a physical 'dont_use' list), so that
tools without -dont_use support (older Yosys/ABC) and the native flow see exactly the same cell set."""
import fnmatch
import re
import sys


def filter_lib(src: str, dst: str, patterns) -> int:
    text = open(src).read()
    out, i, removed = [], 0, 0
    pat = re.compile(r'\n\s*cell\s*\(\s*"?([^")\s]+)"?\s*\)\s*\{')
    while True:
        m = pat.search(text, i)
        if not m:
            out.append(text[i:])
            break
        out.append(text[i:m.start()])
        depth, j = 1, m.end()
        while depth:
            c = text[j]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            j += 1
        if any(fnmatch.fnmatch(m.group(1), p) for p in patterns):
            removed += 1
        else:
            out.append(text[m.start():j])
        i = j
    open(dst, "w").write("".join(out))
    return removed


if __name__ == "__main__":
    n = filter_lib(sys.argv[1], sys.argv[2], sys.argv[3:])
    print(f"removed {n} cells -> {sys.argv[2]}")
