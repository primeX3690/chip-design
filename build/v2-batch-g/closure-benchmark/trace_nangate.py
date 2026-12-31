import json
from pathlib import Path
import sys
from time import monotonic

sys.path.insert(0, str(Path.cwd()))
from benchmarks.run_v2_batch_g import _recover_mapped_pico

root = Path(__file__).resolve().parent
work = root / "nangate-trace"
work.mkdir(exist_ok=True)
for name in ("corner.lib", "pico"):
    local = work / name
    if not local.exists():
        local.symlink_to(root / "nangate45" / name)

start = monotonic()
def trace(frame, event, value):
    label = frame.f_code.co_name
    if event not in ("call", "return") or label not in (
            "fix_hold_violations_first", "_logic_edits", "_pico_recover", "recover"):
        return
    if not frame.f_code.co_filename.endswith(("area_recovery.py", "run_v2_batch_g.py")):
        return
    mode = frame.f_locals.get("mode", "")
    counts = value[2] if event == "return" and label in ("_logic_edits", "fix_hold_violations_first") and value else ""
    print(f"{monotonic() - start:.1f} {label} {mode} {event} {counts}", flush=True)

sys.setprofile(trace)
result = _recover_mapped_pico(work, "nangate45")
sys.setprofile(None)
print(json.dumps(result), flush=True)
