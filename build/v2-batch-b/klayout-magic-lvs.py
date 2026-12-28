from pathlib import Path
import json
import os
import re
import subprocess
import sys

root = Path.cwd()
sys.path.insert(0, str(root))
from evohdl.eda.openroad_bridge import _reachable_cdl, _run_klayout, _run_logged, _signoff_artifacts

logs = root / "build/v2-batch-b"
pdk = Path("/home/acer_kings/.ciel/ciel/sky130/versions/8afc8346a57fe1ab7934ba5a6056ea8b43078e71")
masters = pdk / "sky130A/libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
image = "ghcr.io/librelane/librelane:3.0.17"


def normalized(text):
    def value(word):
        number = word.split("=", 1)[1]
        return float(number[:-1]) * 1e-6 if number.lower().endswith("u") else float(number)

    def device(match):
        row = match[0].split()
        i = next((i for i, word in enumerate(row) if word.startswith("sky130_fd_pr__")), None)
        if i is None:
            return match[0]
        name, pins, model, params = row[0][1:], " ".join(row[1:i]), row[i], row[i+1:]
        parameters = {a.split("=")[0].lower(): value(a) for a in params if "=" in a}
        if "fet_" in model:
            return f"M{name} {pins} {model} W={parameters['w']:.12g}u L={parameters['l']:.12g}u"
        if model == "sky130_fd_pr__res_generic_po":
            return f"R{name} {pins} {parameters['l']/parameters['w']:.12g}"
        if model == "sky130_fd_pr__diode_pw2nd_05v5":
            return f"D{name} {pins} {model} AREA={parameters['area']:.12g}"
        raise ValueError(f"unsupported extracted primitive {model}")

    return re.sub(r"^[xX][^\n]+", device, text, flags=re.M)


for arm, route_name in (("picorv32", "resume-dir.txt"), ("abc", "abc-route-dir.txt")):
    bundle = logs / arm
    route = Path((logs / route_name).read_text().strip())
    work = route / "magic-gds-lvs"
    layout = work / "layout.spice"
    _, paths = _signoff_artifacts(route)
    odb = paths["odb"][0]
    schematic = work / "schematic.spice"
    source = work / "schematic.tcl"
    source.write_text(f"read_db {{{odb}}}\nwrite_cdl -include_fillers -masters {{{masters}}} {{{schematic}}}\nexit\n")
    prefix = ["docker", "run", "--rm", "--pull=never", "--network=none", "--cpus=2", "--memory", "1900m",
              "--memory-swap", "4g", "--user", f"{os.getuid()}:{os.getgid()}"]
    for path in (root, pdk, route):
        prefix.extend(("-v", f"{path}:{path}"))
    prefix += ["-e", "HOME=/tmp", "-e", "QT_QPA_PLATFORM=offscreen", "-w", str(work), image]
    log = bundle / "klayout_magic_lvs.log"
    result = {"status": "UNAVAILABLE", "log": str(log)}
    try:
        _run_logged([*prefix, "openroad", "-exit", str(source)], bundle / "klayout_magic_reference.log", 120)
        compare = work / "compare.py"
        normalized_input = work / "layout.normalized.spice"
        normalized_ref = work / "schematic.normalized.spice"
        normalized_input.write_text(normalized(layout.read_text()))
        generated = schematic.read_text()
        top_end = re.search(r"(?im)^\.ends\s+picorv32\s*$", generated)
        top = generated[:top_end.end()]
        used = set(re.findall(r"(sky130_fd_sc_hd__\w+)\s*$", top, re.M))
        blocks = re.finditer(r"(?ims)^\.subckt[ \t]+(\S+)[^\n]*\n.*?^\.ends\b[^\n]*", masters.read_text())
        used_masters = "\n".join(block[0] for block in blocks if block[1] in used)
        normalized_ref.write_text(_reachable_cdl(normalized(top), normalized(used_masters), "picorv32"))
        compare.write_text("""import pya
import sys

def read(path):
    result = pya.Netlist()
    result.read(path, pya.NetlistSpiceReader())
    result.simplify()
    return result

lhs, rhs = read(layout), read(schematic)
same = pya.NetlistComparer().compare(lhs, rhs)
print('KLayout circuit comparison:', 'PASS' if same else 'FAIL')
""")
        _run_klayout(prefix, ["klayout", "-b", "-r", str(compare), "-rd", f"layout={normalized_input}", "-rd",
                              f"schematic={normalized_ref}"], log, 600)
        transcript = log.read_text(errors="replace")
        if "KLayout circuit comparison: PASS" in transcript:
            result["status"] = "PASS"
        elif "KLayout circuit comparison: FAIL" in transcript:
            result["status"] = "FAIL"
        match = re.search(r"KLayout peak RSS \(KiB\): (\d+)", transcript)
        if match:
            result["peak_rss_kib"] = int(match[1])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result["detail"] = str(exc)
    (bundle / "klayout_magic_lvs.json").write_text(json.dumps(result, indent=2) + "\n")
    print(arm, result, flush=True)
