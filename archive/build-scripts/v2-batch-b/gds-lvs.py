from pathlib import Path
import json
import os
import re
import subprocess
import sys

root = Path.cwd()
logs = root / "build/v2-batch-b"
pdk = Path("/home/acer_kings/.ciel/ciel/sky130/versions/8afc8346a57fe1ab7934ba5a6056ea8b43078e71")
image = "ghcr.io/librelane/librelane:3.0.17"
for arm, route_name in (("picorv32", "resume-dir.txt"), ("abc", "abc-route-dir.txt")):
    bundle = logs / arm
    route = Path((logs / route_name).read_text().strip())
    work = route / "magic-gds-lvs"
    work.mkdir(exist_ok=True)
    magic = work / "extract.tcl"
    layout = work / "layout.spice"
    magic.write_text(f"""gds read {{{bundle / 'final.gds'}}}
load picorv32 -dereference
cd {{{work}}}
extract do local
extract no capacitance
extract no coupling
extract no resistance
extract no adjust
extract unique
extract
ext2spice lvs
ext2spice -o {{{layout}}} picorv32.ext
feedback save feedback.txt
quit -noprompt
""")
    prefix = ["docker", "run", "--rm", "--pull=never", "--network=none", "--cpus=2",
              "--memory", "1900m", "--memory-swap", "4g", "--user", f"{os.getuid()}:{os.getgid()}"]
    for path in (root, pdk, route):
        prefix.extend(("-v", f"{path}:{path}"))
    prefix += ["-e", "HOME=/tmp", "-e", f"PDK_ROOT={pdk}", "-e",
               f"NETGEN_SETUP={pdk / 'sky130A/libs.tech/netgen/sky130A_setup.tcl'}", "-w", str(work), image, "python3", "-c",
               "import resource, subprocess, sys\nr = subprocess.run(sys.argv[1:], timeout=1800)\nprint('Tool peak RSS (KiB):', resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)\nsys.exit(r.returncode)"]
    def run(name, args):
        file = bundle / name
        with file.open("w") as out:
            result = subprocess.run(prefix + args, stdout=out, stderr=subprocess.STDOUT, timeout=1860)
        output = file.read_text(errors="replace")
        peak = re.search(r"Tool peak RSS \(KiB\): (\d+)", output)
        return result.returncode, int(peak[1]) if peak else None

    rc_magic, rss_magic = run("magic_gds_extract.log", ["magic", "-dnull", "-noconsole", "-rcfile",
                              str(pdk / "sky130A/libs.tech/magic/sky130A.magicrc"), str(magic)])
    report = bundle / "magic_gds_lvs.rpt"
    if rc_magic == 0 and layout.is_file():
        original = next(route.glob("*-netgen-lvs/lvs_script.lvs"))
        script = original.read_text()
        script = re.sub(r"^set circuit1 \[readnet spice .*?\]$", f"set circuit1 [readnet spice {{{layout}}}]", script, flags=re.M)
        script = re.sub(r"\S+/lvs\.netgen\.rpt(?:\s+-blackbox)?", str(report), script)
        script = re.sub(r"\S+/scripts/netgen/setup.tcl", str(pdk / "sky130A/libs.tech/netgen/sky130A_setup.tcl"), script)
        tcl = work / "netgen.tcl"
        tcl.write_text(script)
        rc_netgen, rss_netgen = run("magic_gds_lvs.log", ["netgen", "-batch", "source", str(tcl)])
        comparison = report.read_text(errors="replace") if report.is_file() else ""
        passed = rc_netgen == 0 and "Final result: Circuits match uniquely." in comparison
    else:
        passed, rss_netgen = False, None
    data = {"status": "PASS" if passed else "FAIL", "magic_peak_rss_kib": rss_magic, "netgen_peak_rss_kib": rss_netgen,
            "layout_spice": str(layout), "report": str(report)}
    (bundle / "magic_gds_lvs.json").write_text(json.dumps(data, indent=2) + "\n")
    print(arm, data, flush=True)
