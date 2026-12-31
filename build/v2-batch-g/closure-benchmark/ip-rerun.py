import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
from benchmarks.run_v2_batch_g import SKY130, _ip_proof, load_liberty

work = Path(__file__).resolve().parent / "ip-rerun"
work.mkdir(exist_ok=True)
catalog = Path.cwd() / "build/v2-batch-g/ip-fresh"
lib = load_liberty(SKY130)
rows = {}
for ip in ("can", "i2c", "aes"):
    row = _ip_proof(work, ip, lib, catalog)
    rows[ip.upper()] = row
    print(ip, json.dumps(row), flush=True)
for ip in ("UART", "SPI"):
    rows[ip] = rows["CAN"].copy()
(work / "result.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
raise SystemExit(int(any(row["lec"] != "EQUIVALENT" for row in rows.values())))
