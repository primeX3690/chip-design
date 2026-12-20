"""Map the same replicated MAC16 circuit with streaming and flat synthesis."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

from run_suite import HERE, TAPEOUT, write_results
from synthesize import LIB, monitor, write_json

SIZES = (10_000, 100_000, 1_000_000, 10_000_000)


def generate(target, path):
    from evohdl.eda import native
    from evohdl.eda.streaming import mac_block, _gnet

    tile, inputs, outputs = mac_block(16)
    aig = native.from_native(tile)
    copies = max(1, target // tile.info()["ands"])
    ports = list(map(_gnet, inputs + outputs))
    names = {0: "1'b0", **{lit >> 1: _gnet(name) for name, lit in aig.inputs}}

    def signal(lit):
        return ("~" if lit & 1 else "") + names[lit >> 1]

    with path.open("w", encoding="utf-8") as out:
        out.write(f"module mac_tile({', '.join(ports)});\n")
        out.write(f"input {', '.join(ports[:len(inputs)])};\noutput {', '.join(ports[len(inputs):])};\n")
        for i, kind in enumerate(aig.kind):
            if kind == "a":
                names[i] = f"n{i}"
                out.write(f"wire n{i} = {signal(aig.f0[i])} & {signal(aig.f1[i])};\n")
        for name, lit in aig.outputs:
            out.write(f"assign {_gnet(name)} = {signal(lit)};\n")
        ni, no = len(inputs), len(outputs)
        out.write(f"endmodule\nmodule evo_top(input [{copies * ni - 1}:0] a, output [{copies * no - 1}:0] y);\n")
        out.write(f"for (genvar t=0; t<{copies}; t=t+1) begin : tiles\nmac_tile m(\n")
        out.write(",\n".join([*(f".{n}(a[t*{ni}+{i}])" for i, n in enumerate(ports[:ni])),
                              *(f".{n}(y[t*{no}+{i}])" for i, n in enumerate(ports[ni:]))]))
        out.write("\n);\nend\nendmodule\n")
    return copies * tile.info()["ands"]


def streaming(target, work):
    from evohdl.eda.liberty import load_liberty
    from evohdl.eda.streaming import run_streaming

    result = run_streaming("soc", target, load_liberty(LIB), out_path=work / "streamed.v", log=print)
    write_json(work / "mapped.json", result)
    success = result["end_to_end_sim"] == "PASS" and result["block_lec"] == "EQUIVALENT"
    return int(not success)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=int)
    parser.add_argument("--sizes", type=int, nargs="+", default=SIZES)
    args = parser.parse_args()
    if args.worker:
        return streaming(args.worker, Path.cwd())
    os.environ.update({"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    os.environ.setdefault("EVOHDL_NATIVE_LIB", str(TAPEOUT / ".work/native/evohdl_native.so"))
    work = HERE / ".work"
    for size in args.sizes:
        scale = work / f"scale-{size}"
        for arm in ("streaming", "flat_abc"):
            case = scale / arm
            case.mkdir(parents=True, exist_ok=True)
            print(f"{size} {arm}", flush=True)
            if arm == "streaming":
                command = [sys.executable, str(Path(__file__).resolve()), "--worker", str(size)]
                result = monitor(command, case, "scale", timeout=480, child_stack=64)
                path = case / "mapped.json"
                if path.exists():
                    data = json.loads(path.read_text(encoding="utf-8"))
                    nodes = data["and_nodes"]
                    result.update({"cells": data["unique_cells"] * data["instances"],
                                   "area_um2": round(data["unique_area"] * data["instances"], 6),
                                   "lec": "BLOCK_PASS" if data["block_lec"] == "EQUIVALENT" else "UNKNOWN"})
            else:
                nodes = generate(size, case / "input.v")
                (case / "flat.ys").write_text(f'read_verilog -sv input.v\nsynth -flatten -noabc -top evo_top\n'
                                              f'abc -liberty "{LIB}"\nstat -liberty "{LIB}"\nwrite_verilog -noattr mapped.v\n',
                                              encoding="utf-8")
                result = monitor(["yosys", "-Q", "-s", "flat.ys"], case, "scale", timeout=480, child_stack=64,
                                 guest_reserve_mib=512)
                if result["status"] == "PASS":
                    log = (case / "scale.monitor.log").read_text(encoding="utf-8", errors="replace")
                    area = re.findall(r"Chip area (?:in|for) module .*?:\s+([\d.eE+-]+)", log)
                    cells = re.findall(r"^ABC RESULTS:\s+sky130_\S+ cells:\s+(\d+)", log, re.M)
                    if not cells:
                        result["status"] = "ERROR"
                    else:
                        result["cells"] = sum(map(int, cells))
                        if area:
                            result["area_um2"] = float(area[-1])
            result.update({"suite": "scale", "design": f"MAC16 {size}", "arm": arm, "scale_ands": nodes,
                           "memory_limit_mib": 2600, "detail": f".work/scale-{size}/{arm}/scale.monitor.log"})
            write_json(case / "result.json", result)
            write_results(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
