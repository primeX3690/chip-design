from functools import wraps
import json
from pathlib import Path
import sys
from time import monotonic

sys.path.insert(0, str(Path.cwd()))
import benchmarks.run_v2_batch_g as benchmark
from evohdl.eda import area_recovery

root = Path(__file__).resolve().parent
work = root / "asap7-power-rerun"
work.mkdir(exist_ok=True)
for name in ("corner.lib", "pico"):
    local = work / name
    if not local.exists():
        local.symlink_to(root / "asap7-shared-mux" / name)

start = monotonic()
original_logic_edits = area_recovery._logic_edits

@wraps(original_logic_edits)
def traced_logic_edits(*args, **kwargs):
    mode = args[4]
    print(f"{monotonic() - start:.1f} {mode} started", flush=True)
    result = original_logic_edits(*args, **kwargs)
    print(f"{monotonic() - start:.1f} {mode} finished {result[2]}", flush=True)
    return result

area_recovery._logic_edits = traced_logic_edits
row = benchmark._recover_mapped_pico(work, "asap7")
row["provenance"] += ". EvoHDL mapping considered an optimized shared mux decoder candidate"
(work / "result.json").write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
print(json.dumps(row), flush=True)
