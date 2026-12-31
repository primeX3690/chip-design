from functools import wraps
import json
from pathlib import Path
import sys
from time import monotonic
from types import SimpleNamespace

sys.path.insert(0, str(Path.cwd()))
import benchmarks.run_v2_batch_g as benchmark

root = Path(__file__).resolve().parent
pdk = sys.argv[1]
work = root / (sys.argv[2] if len(sys.argv) > 2 else f"{pdk}-shared-mux")
work.mkdir(exist_ok=True)
start = monotonic()

def traced(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        print(f"{monotonic() - start:.1f} {fn.__name__} started", flush=True)
        result = fn(*args, **kwargs)
        print(f"{monotonic() - start:.1f} {fn.__name__} finished", flush=True)
        return result
    return wrapper

for stage in ("prepare", "map_and_emit", "prove", "_recover_mapped_pico"):
    setattr(benchmark, stage, traced(getattr(benchmark, stage)))
opts = SimpleNamespace(yosys="yosys", abc="yosys-abc", timeout=900,
                       nangate45_lib=root / "nangate45/corner.lib")
row = benchmark._fresh_pico(work, pdk, opts)
(work / "result.json").write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
print(json.dumps(row), flush=True)
