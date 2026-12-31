import json
from functools import wraps
from pathlib import Path
import sys
from time import monotonic

sys.path.insert(0, str(Path.cwd()))
from benchmarks.run_v2_batch_g import _recover_mapped_pico
from evohdl.eda import area_recovery

root = Path(__file__).resolve().parent
work = root / "sky130-rerun"
work.mkdir(exist_ok=True)
for name in ("corner.lib", "pico"):
    local = work / name
    if not local.exists():
        local.symlink_to(root / "sky130" / name)

start = monotonic()

def timed(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        label = fn.__name__
        if label == "_logic_edits":
            label += " " + args[4]
        print(f"{monotonic() - start:.1f} {label} started", flush=True)
        result = fn(*args, **kwargs)
        value = result[2] if label.startswith("_logic_edits") else ""
        print(f"{monotonic() - start:.1f} {label} finished {value}", flush=True)
        return result
    return wrapper

for name in ("_logic_edits", "_overloaded_critical_fanouts", "recover"):
    setattr(area_recovery, name, timed(getattr(area_recovery, name)))
import benchmarks.run_v2_batch_g as benchmark
benchmark.recover = area_recovery.recover
result = _recover_mapped_pico(work, "sky130")
(work / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
print(json.dumps(result), flush=True)
