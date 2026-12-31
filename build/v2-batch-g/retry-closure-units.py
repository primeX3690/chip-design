from collections import Counter
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

work = Path(__file__).resolve().parent
attempt = work / "closure-final-unit-initial.xml"
merged = work / "closure-final-unit.xml"
if not attempt.exists():
    shutil.copyfile(merged, attempt)
resume = "--resume" in sys.argv[1:]
original = ET.parse(merged if resume else attempt)
cases = list(original.iter("testcase"))
failed = [case for case in cases if any(case.find(tag) is not None for tag in ("failure", "error", "skipped"))]
nodes = [f"tests/unit/{case.get('classname').split('.')[-1]}.py::{case.get('name')}" for case in failed]
retry = work / ("closure-final-unit-native-retry.xml" if resume else "closure-final-unit-retry.xml")
command = [sys.executable, "-m", "pytest", "-q", "--junitxml", str(retry), *nodes]
print(f"Retrying {len(nodes)} cases that have yet to pass on the final kernel", flush=True)
code = subprocess.run(command).returncode
rerun = ET.parse(retry)
key = lambda case: (case.get("classname"), case.get("name"))
replacements = {key(case): case for case in rerun.iter("testcase")}
if set(replacements) != {key(case) for case in failed}:
    raise ValueError("retry results do not cover the original failed cases")
suite = original.getroot().find("testsuite")
suite[:] = [replacements.get(key(case), case) for case in cases]
counts = Counter(tag for case in suite for tag in ("failure", "error", "skipped") if case.find(tag) is not None)
for singular, plural in (("failure", "failures"), ("error", "errors"), ("skipped", "skipped")):
    suite.set(plural, str(counts[singular]))
original.write(merged, encoding="utf-8", xml_declaration=True)
print(f"{len(cases)} distinct cases checked, with {sum(counts.values())} cases remaining", flush=True)
raise SystemExit(code or int(bool(counts)))
