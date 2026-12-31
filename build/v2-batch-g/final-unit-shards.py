from collections import Counter
from pathlib import Path
import subprocess
import sys
from time import monotonic
import xml.etree.ElementTree as ET

directory = Path(__file__).resolve().parent
examples = ET.parse(directory / "closure-unit.xml").iter("testcase")
durations = Counter()
for case in examples:
    durations[case.get("classname", "").split(".")[-1]] += float(case.get("time", "0"))

shards = [[], []]
loads = [0.0, 0.0]
for path in sorted(Path("tests/unit").rglob("test_*.py"), key=lambda p: (-durations[p.stem], p.name)):
    index = min(range(len(loads)), key=loads.__getitem__)
    shards[index].append(str(path))
    loads[index] += durations[path.stem]

start = monotonic()
processes = []
for i, shard in enumerate(shards):
    log = directory / f"closure-final-unit-{i}.log"
    output = directory / f"closure-final-unit-{i}.xml"
    with log.open("w", encoding="utf-8") as stream:
        process = subprocess.Popen([sys.executable, "-m", "pytest", "-q", *sorted(shard), "--junitxml", str(output)],
                                   stdout=stream, stderr=subprocess.STDOUT)
    processes.append((process, output))
    print(f"Unit shard {i} started with {len(shard)} files and an estimated {loads[i]:.0f} seconds", flush=True)

combined = ET.Element("testsuite", name="closure-final-unit")
totals = Counter()
codes = [process.wait() for process, _ in processes]
for _, output in processes:
    source = ET.parse(output).getroot().find("testsuite")
    combined.extend(source.findall("testcase"))
    for key in ("tests", "failures", "errors", "skipped"):
        totals[key] += int(source.get(key, "0"))
for key, total in totals.items():
    combined.set(key, str(total))
combined.set("time", f"{monotonic() - start:.3f}")
root = ET.Element("testsuites")
root.append(combined)
ET.ElementTree(root).write(directory / "closure-final-unit.xml", encoding="utf-8", xml_declaration=True)
print(dict(totals), flush=True)
raise SystemExit(int(any(codes)))
