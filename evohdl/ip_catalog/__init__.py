"""Synthesis-ready IP templates and proof-producing catalog builds."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path


CORES = {
    "axi4_lite_interconnect": {"MASTERS": 2, "SLAVES": 2, "ADDR_WIDTH": 16, "DATA_WIDTH": 32, "REGION_BITS": 12},
    "spi_uart_can_peripherals": {"SPI_DIV": 4, "UART_DIV": 16, "CAN_DIV": 16, "SPI_MODE": 0},
    "aes256_sha3_engine": {},
    "space_watchdog_tmr": {"COUNTER_BITS": 8, "TIMEOUT_CYCLES": 64, "REDUNDANCY": 3},
}
ROOT = Path(__file__).resolve().parent


def _options(core, overrides):
    opts = CORES[core].copy()
    for item in overrides:
        key, sep, val = item.upper().partition("=")
        if not sep or key not in opts or not val.isdecimal():
            raise ValueError(f"invalid {core} parameter {item!r}")
        opts[key] = int(val)
    if core == "axi4_lite_interconnect":
        m, s, aw, dw, r = (opts[k] for k in ("MASTERS", "SLAVES", "ADDR_WIDTH", "DATA_WIDTH", "REGION_BITS"))
        if not (1 <= m <= 16 and 1 <= s <= 16 and 4 <= aw <= 32 and dw in (32, 64) and 2 <= r < aw and s <= 1 << (aw-r)):
            raise ValueError("AXI requires 1–16 masters and slaves, 4–32 address bits, 32 or 64 data bits, and disjoint regions")
    elif core == "spi_uart_can_peripherals":
        if not (1 <= opts["SPI_DIV"] <= 4096 and 4 <= opts["UART_DIV"] <= 4096 and 8 <= opts["CAN_DIV"] <= 4096 and
                0 <= opts["SPI_MODE"] <= 3):
            raise ValueError("peripheral clock divisors or SPI mode are outside the supported range")
    elif core == "space_watchdog_tmr":
        w, timeout, n = (opts[k] for k in ("COUNTER_BITS", "TIMEOUT_CYCLES", "REDUNDANCY"))
        if not (2 <= w <= 32 and 1 <= timeout < 1 << w and n in (1, 3)):
            raise ValueError("watchdog requires 2–32 counter bits, a positive representable timeout, and redundancy 1 or 3")
    return opts


def _mul(a, b):
    result = 0
    for _ in range(8):
        if b & 1:
            result ^= a
        a = ((a << 1) & 0xff) ^ (0x1b if a & 0x80 else 0)
        b >>= 1
    return result


def _aes_sbox(byte):
    # AES substitution is the affine image of the inverse in GF(2^8).
    if byte == 0:
        return 0x63
    inventory = 1
    power = byte
    for k in range(8):
        if (254 >> k) & 1:
            inventory = _mul(inventory, power)
        power = _mul(power, power)
    return 0x63 ^ inventory ^ _rol8(inventory, 1) ^ _rol8(inventory, 2) ^ _rol8(inventory, 3) ^ _rol8(inventory, 4)


def _rol8(word, count):
    return ((word << count) | (word >> (8-count))) & 0xff


def _rtl(core, params):
    rtl = (ROOT / "rtl" / f"{core}.sv").read_text(encoding="utf-8")
    for name, value in params.items():
        rtl, count = re.subn(rf"(\b{name}\s*=\s*)\d+", rf"\g<1>{value}", rtl, count=1)
        if count != 1:
            raise ValueError(f"missing IP template parameter {name}")
    if core == "aes256_sha3_engine":
        sbox = "\n".join(f"        8'h{i:02x}: data_out = 8'h{_aes_sbox(i):02x};" for i in range(256))
        rtl += "\nmodule aes256_sbox(input wire [7:0] data_in, output reg [7:0] data_out);\n"
        rtl += "    always @* begin\n      case (data_in)\n" + sbox
        rtl += "\n        default: data_out = 8'h00;\n      endcase\n    end\nendmodule\n"
    return rtl


def _testbench(core, params):
    tb = (ROOT / "tb" / f"{core}.sv").read_text(encoding="utf-8")
    values = dict(params)
    if core == "aes256_sha3_engine":
        values.update(ABC=hashlib.sha3_256(b"abc").hexdigest(), RATE=hashlib.sha3_256(bytes(136)).hexdigest(),
                      STREAM=hashlib.sha3_256(bytes(136) + b"abc").hexdigest())
    if core == "space_watchdog_tmr":
        values.update(WATCHDOG_STEPS=min(64, params["TIMEOUT_CYCLES"]),
                      PRELOAD=max(0, params["TIMEOUT_CYCLES"] - 64))
    for key, value in values.items():
        tb = tb.replace(f"@{key}@", str(value))
    return tb


def _run(command, directory, log_name, timeout):
    log = directory / log_name
    try:
        with log.open("w", encoding="utf-8") as stream:
            run = subprocess.run(command, cwd=directory, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout,
                                 env={**os.environ, "OMP_NUM_THREADS": "2", "EVOHDL_MAX_THREADS": "2"})
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{command[0]} exceeded {timeout} seconds; see {log}") from exc
    if run.returncode:
        raise ValueError(f"{command[0]} failed; see {log}\n{log.read_text(encoding='utf-8', errors='replace')[-1200:]}")


def _sha(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def _protection_sources(work, core, rtl, params):
    if core == "aes256_sha3_engine":
        name = "sha3_chi_slice"
        leaf = re.search(r"\bmodule sha3_chi_slice\b.*?endmodule", rtl, re.S)
        text, option = leaf.group(), "--sca-shield"
    elif core == "space_watchdog_tmr":
        name, option = "space_watchdog_scalar", "--rad-hard-tmr"
        width, limit = params["COUNTER_BITS"], params["TIMEOUT_CYCLES"]
        text = f"""module {name}(input clk, rst, kick, enable, output expired,
    output [{width-1}:0] elapsed);
  reg [{width-1}:0] count;
  assign elapsed = count;
  assign expired = count >= {width}'d{limit};
  always @(posedge clk) begin
    if (rst || kick) count <= {width}'d0;
    else if (enable && !expired) count <= count + {width}'d1;
  end
endmodule"""
    else:
        return {}
    model = work / f"{name}.v"
    model.write_text(text + "\n", encoding="utf-8")
    return {option: {"top": name, "rtl": str(model)}}


def _state_boundary(module):
    inputs, outputs, state = {}, {}, {}
    for name, port in module["ports"].items():
        ports = inputs if port["direction"] == "input" else outputs
        ports.update(((name, i), bit) for i, bit in enumerate(port["bits"]))
    clocks = {bit: port for port, bit in inputs.items()}
    for name, cell in module["cells"].items():
        if not cell["type"].startswith("$_DFF"):
            continue
        pins = cell["connections"]
        if cell["type"] != "$_DFF_P_" or pins["C"][0] not in clocks:
            raise ValueError(f"unsupported formal state cut at {name}")
        q, d = pins["Q"][0], pins["D"][0]
        state[q] = (d, clocks[pins["C"][0]], name)
    aliases, initialization = {}, {}
    for name, wire in module["netnames"].items():
        init = wire.get("attributes", {}).get("init", "")[::-1]
        for i, bit in enumerate(wire["bits"]):
            if bit in state:
                if not wire["hide_name"]:
                    aliases[name, i] = bit
                if len(init) > i and init[i] in "01":
                    initialization[bit] = init[i]
    return inputs, outputs, state, aliases, initialization


def _cutpoints(work, top):
    source, target = [json.loads((work / f"{side}.json").read_text())["modules"][top] for side in ("gold", "gate")]
    left, right = _state_boundary(source), _state_boundary(target)
    if left[0].keys() != right[0].keys() or left[1].keys() != right[1].keys():
        raise ValueError("synthesis changed the external IP interface")
    pairs, seen = {}, set()
    for label in sorted(left[3].keys() & right[3].keys()):
        a, b = left[3][label], right[3][label]
        if a in pairs:
            if pairs[a] != b:
                raise ValueError(f"state aliases disagree at {label}")
            continue
        if b in seen or left[2][a][1] != right[2][b][1] or left[4].get(a) != right[4].get(b):
            raise ValueError(f"state signature changed at {label}")
        pairs[a] = b
        seen.add(b)
    if len(pairs) != len(left[2]) or len(seen) != len(right[2]):
        raise ValueError("synthesis changed the number or identity of state bits")
    for side, module, cut, seq in (("gold", source, left, pairs), ("gate", target, right, pairs.values())):
        ports = {}
        for prefix, direction, values in (("i", "input", [cut[0][k] for k in sorted(cut[0])]),
                                          ("q", "input", list(seq)),
                                          ("o", "output", [cut[1][k] for k in sorted(cut[1])]),
                                          ("d", "output", [cut[2][q][0] for q in seq])):
            ports.update({f"{prefix}{i}": {"direction": direction, "bits": [bit]} for i, bit in enumerate(values)})
        flop_names = {state[2] for state in cut[2].values()}
        net = {"ports": ports, "netnames": {n: {"hide_name": 0, "bits": p["bits"]} for n, p in ports.items()},
               "cells": {n: c for n, c in module["cells"].items() if n not in flop_names and c["type"] != "$scopeinfo"}}
        (work / f"{side}-cut.json").write_text(json.dumps({"modules": {f"{side}_cut": net}}, separators=(",", ":")), encoding="utf-8")
    (work / "cut.ys").write_text("""read_json gold-cut.json
read_json gate-cut.json
miter -equiv -flatten -make_assert gold_cut gate_cut cutpoint
hierarchy -top cutpoint
opt -full
sat -verify -set-def-inputs -prove-asserts
""", encoding="utf-8")
    return len(pairs)


def _prove_cutpoints(work, count):
    abc = shutil.which("yosys-abc") or shutil.which("abc")
    if abc:
        lower = work / "cut_aiger.ys"
        lower.write_text("""read_json gold-cut.json
hierarchy -top gold_cut
opt_clean
aigmap
write_aiger -symbols gold.aig
design -reset
read_json gate-cut.json
hierarchy -top gate_cut
opt_clean
aigmap
write_aiger -symbols gate.aig
""", encoding="utf-8")
        _run(["yosys", "-s", lower.name], work, "cut_aiger.log", 180)
        formal = work / "cut.abc"
        formal.write_text("cec gold.aig gate.aig\n", encoding="utf-8")
        _run([abc, "-f", formal.name], work, "lec.log", 180)
        if not re.search(r"(?im)^Networks are equivalent\b", (work / "lec.log").read_text(encoding="utf-8")):
            raise ValueError("ABC did not establish combinational equivalence of the state cuts")
        return formal, f"ABC SAT-sweeping CEC over public outputs and all {count} matched register next-state functions"
    formal = work / "cut.ys"
    _run(["yosys", "-s", formal.name], work, "lec.log", 480)
    return formal, f"Yosys SAT over public outputs and all {count} matched register next-state functions"


def generate(core, out, overrides=(), verify=True):
    if core not in CORES:
        raise ValueError(f"unknown catalog core {core!r}")
    params = _options(core, overrides)
    work = Path(out).resolve()
    work.mkdir(parents=True, exist_ok=True)
    rtl, tb = work / f"{core}.sv", work / "tb.sv"
    text = _rtl(core, params)
    rtl.write_text(text, encoding="utf-8")
    tb.write_text(_testbench(core, params), encoding="utf-8")
    report = {"core": core, "parameters": params, "rtl": str(rtl), "testbench": str(tb), "lec": "UNRUN"}
    protection = _protection_sources(work, core, text, params)
    if protection:
        report["protection_sources"] = protection
    cert = work / "lec_certificate.json"
    if cert.exists():
        cert.unlink()  # a certificate applies to a specific RTL and configuration
    if not verify:
        return report
    for tool in ("iverilog", "vvp", "yosys"):
        if not shutil.which(tool):
            raise ValueError(f"verifying the generated IP needs {tool}; RTL and testbench are in {work}")
    _run(["iverilog", "-g2012", "-s", "tb", "-o", "sim", rtl.name, tb.name], work, "iverilog.log", 180)
    _run(["vvp", "sim"], work, "simulation.log", 180)
    if "IP_TEST_PASS" not in (work / "simulation.log").read_text(encoding="utf-8"):
        raise ValueError(f"the {core} testbench did not reach its success checks")
    script = work / "lec.ys"
    script.write_text(f"""read_verilog -sv {rtl.name}
hierarchy -check -top {core}
proc
flatten
memory_map
techmap
opt_clean
opt -nodffe -nosdff
setundef -undriven -zero
write_json gold.json
rename {core} gold
design -save reference
rename gold {core}
synth -top {core} -flatten -noabc -nofsm
dffunmap
check -assert
write_verilog -noattr gate.v
write_json gate.json
write_rtlil gate.il
""", encoding="utf-8")
    _run(["yosys", "-s", script.name], work, "synthesis.log", 480)
    try:
        matched = _cutpoints(work, core)
        formal_script, method = _prove_cutpoints(work, matched)
    except ValueError as exc:
        (work / "cutpoint_attempt.log").write_text(str(exc) + "\n", encoding="utf-8")
        formal_script = work / "sequential.ys"
        formal_script.write_text(f"""read_json gold.json
rename {core} gold
read_rtlil gate.il
rename {core} gate
equiv_make gold gate compare
hierarchy -top compare
equiv_struct -fwd -icells -maxiter 5
equiv_simple -undef -seq 1
equiv_induct -undef -seq 8
equiv_simple -undef -seq 2
equiv_induct -seq 2
equiv_status
equiv_status -assert
""", encoding="utf-8")
        _run(["yosys", "-s", formal_script.name], work, "lec.log", 480)
        method = "Yosys equivalence SAT and temporal induction after generic gate synthesis"
    gate = work / "gate.v"
    proof = {"core": core, "parameters": params, "lec": "PASS", "testbench": "PASS",
             "method": method,
             "rtl_sha256": _sha(rtl), "testbench_sha256": _sha(tb), "gate_sha256": _sha(gate),
             "lec_log_sha256": _sha(work / "lec.log"), "script_sha256": _sha(formal_script),
             "synthesis_script_sha256": _sha(script)}
    cert.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
    return {**report, "lec": "PASS", "netlist": str(gate), "certificate": str(cert)}
