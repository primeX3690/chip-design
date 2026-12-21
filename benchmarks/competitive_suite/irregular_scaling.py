"""Run serial flat AIGER capacity measurements in a Linux or WSL guest."""

import argparse
import ctypes as C
import fcntl
import hashlib
import json
import os
import platform
import re
import resource
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import psutil

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WORK = HERE / ".work"
SOURCE = HERE / "irregular_flat.cpp"
LIBERTY = ROOT / "libs/sky130_fd_sc_hd__tt_025C_1v80.lib"
CELL_NAMES = tuple("sky130_fd_sc_hd__" + name for name in ("buf_1", "inv_1", "mux2_1", "nand2_1", "xor2_1"))
SIZES = (1_000_000, 5_000_000)
LIMIT_BYTES = 5_500_000_000
RESERVE_BYTES = 512 * 2**20
SAMPLE_S = 0.025
K, MAX_CUTS, RECOVERY = 3, 1, 1
TIMEOUTS = {"evohdl": 600, "yosys_abc": 120}


def probe(path):
    lib = C.CDLL(str(path))
    lib.irregular_generate.argtypes = [C.c_char_p, C.c_int]
    lib.irregular_generate.restype = C.c_int
    lib.irregular_load.argtypes = [C.c_char_p, C.c_int]
    lib.irregular_load.restype = C.c_void_p
    lib.irregular_check.argtypes = [C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p, C.c_int]
    lib.irregular_check.restype = C.c_int
    return lib


def evo_worker(helper, size):
    sys.path.insert(0, str(ROOT))
    from evohdl.eda import native
    from evohdl.eda.liberty import load_liberty
    from evohdl.eda.techmap import TechMapper

    lib = native.load()
    if lib is None or Path(lib._name).resolve() != Path(os.environ["EVOHDL_NATIVE_LIB"]):
        raise RuntimeError("the staged native library did not load")
    graph = helper.irregular_load(b"input.aig", size)
    if not graph:
        raise RuntimeError("failed to load flat AIGER")
    result = None
    try:
        graph_nodes = C.c_long()
        aig_bytes = lib.evo_aig_mem(graph, C.byref(graph_nodes))
        mapper = TechMapper(load_liberty(Path("corner.lib")), k=K, max_cuts=MAX_CUTS,
                            recovery_passes=RECOVERY)
        mapping_lib = native.NativeMapLib(mapper)
        print(f"Mapping {size:,} live ANDs in one native AIG", flush=True)
        start = time.monotonic()
        result = lib.evo_map(mapping_lib.h, graph, None, 0, MAX_CUTS, RECOVERY)
        mapper_s = time.monotonic() - start
        bad = C.c_int()
        status = lib.evo_map_status(result, C.byref(bad))
        if status:
            raise RuntimeError(f"native mapping status {status} at node {bad.value}")
        count = len(mapping_lib.cells)
        truth = (C.c_uint64 * count)()
        pins = (C.c_int * count)()
        for index, cell in enumerate(mapping_lib.cells):
            if 2 <= len(cell.input_pins) <= K and len(cell.output_pins) == 1:
                pins[index] = len(cell.input_pins)
                truth[index] = cell.truth_table(cell.input_pins)
        cells = helper.irregular_check(graph, result, truth, pins, count)
        if cells <= 0:
            raise RuntimeError("native cover validation failed")
        print(json.dumps({"and_nodes": size, "graph_nodes": graph_nodes.value,
                          "aig_storage_bytes": aig_bytes, "mapped_cells": cells,
                          "mapper_wall_s": round(mapper_s, 3), "cover_vectors": 64,
                          "kernel_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024}),
              flush=True)
    finally:
        if result:
            lib.evo_map_free(result)
        lib.evo_aig_free(graph)


def monitor(command, cwd, arm, env):
    """Sample aggregate RSS and stop the entire job on the first observed limit."""
    timeout = TIMEOUTS[arm]
    peak = 0
    min_available = psutil.virtual_memory().available
    status = None
    log = cwd / f"{arm}.log"
    env = {**env, "TMPDIR": str(cwd)}
    start = time.monotonic()
    with log.open("wb") as out:
        proc = subprocess.Popen(command, cwd=cwd, env=env, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
        try:
            root = psutil.Process(proc.pid)
            while True:
                members = [root, *root.children(recursive=True)]
                rss = 0
                for member in members:
                    try:
                        rss += member.memory_info().rss
                    except psutil.NoSuchProcess:
                        pass
                available = psutil.virtual_memory().available
                peak = max(peak, rss)
                min_available = min(min_available, available)
                now = time.monotonic()
                if rss >= LIMIT_BYTES:
                    status = "OOM (5.5 GB limit)"
                elif available < RESERVE_BYTES:
                    status = "OOM (guest RAM guard)"
                elif proc.poll() is not None:
                    break
                elif now - start >= timeout:
                    status = "Timeout"
                if status:
                    break
                time.sleep(max(0, min(SAMPLE_S, start + timeout - now)))
        finally:
            if proc.poll() is None or status:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            proc.wait()
    result = {
        "status": status or ("PASS" if proc.returncode == 0 else "ERROR"),
        "wall_s": round(time.monotonic() - start, 3),
        "sampled_peak_rss_bytes": peak,
        "peak_rss_bytes": peak,
        "guest_min_available_bytes": min_available,
        "returncode": proc.returncode,
    }
    replay = log.read_text(encoding="utf-8", errors="replace")
    if result["status"] == "PASS" and arm == "evohdl":
        result.update(json.loads(replay.splitlines()[-1]))
        result["peak_rss_bytes"] = max(peak, result["kernel_peak_rss_bytes"])
        if result["peak_rss_bytes"] >= LIMIT_BYTES:
            result["status"] = "OOM (5.5 GB limit)"
    elif arm == "yosys_abc":
        result["abc_pass_started"] = "Executing ABC pass" in replay
        result["abc_extraction_finished"] = "Extracted " in replay
        result["abc_process_started"] = "Running ABC command" in replay
        cells = re.findall(r"^ABC RESULTS:\s+sky130_\S+ cells:\s+(\d+)", replay, re.M)
        if cells:
            result["mapped_cells"] = sum(map(int, cells))
        elif result["status"] == "PASS":
            result["status"] = "ERROR (no ABC mapped cells)"
    return result


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_results(path, result):
    pending = path.with_suffix(".pending")
    pending.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def stage_liberty(path):
    sys.path.insert(0, str(ROOT))
    from benchmarks.industry_ppa_assets import liberty_parts

    prefix, body, groups = liberty_parts(LIBERTY.read_text(encoding="utf-8"))
    source = prefix + body
    selected = {key[2] for key, _, _ in groups if key[0] == "cell" and key[2] in CELL_NAMES}
    if selected != set(CELL_NAMES):
        raise RuntimeError("the source Liberty is missing a benchmark cell")
    pieces = []
    offset = 0
    for key, start, block in groups:
        if key[0] == "cell" and key[2] not in selected:
            pieces.append(source[offset:start])
            offset = start + len(block)
    pieces.append(source[offset:])
    path.write_text("".join(pieces) + "}\n", encoding="utf-8")


def run(args):
    if any(not 1 <= size <= max(SIZES) for size in args.sizes):
        raise ValueError("sizes must be in 1..5000000")
    yosys, abc, gxx = (shutil.which(tool) for tool in (args.yosys, args.abc, args.cxx))
    if not all((yosys, abc, gxx)):
        raise RuntimeError("Yosys, yosys-abc and a C++ compiler must be on PATH")
    run_dir = WORK / args.run
    run_dir.mkdir(parents=True)
    native_lib = run_dir / "evohdl_native.so"
    helper = run_dir / "irregular_flat.so"
    corner = run_dir / "corner.lib"
    stage_liberty(corner)
    env = {**os.environ, "TMPDIR": str(run_dir), "PYTHONDONTWRITEBYTECODE": "1",
           "EVOHDL_NATIVE": "1", "EVOHDL_NATIVE_LIB": str(native_lib), "EVOHDL_CACHE": str(run_dir),
           "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    cpu = Path("/proc/cpuinfo").read_text()
    simd = ["-mavx2", "-mpopcnt"] if re.search(r"^flags\s*:.*\bavx2\b", cpu, re.M) else []
    flags = ["-std=c++17", "-O3", "-shared", "-fPIC", "-pthread", "-ffp-contract=off", *simd]
    print("Building the EvoHDL kernel and benchmark adapter in the run directory", flush=True)
    with (run_dir / "build.log").open("w", encoding="utf-8") as log:
        for source, output in ((ROOT / "native/api.cpp", native_lib), (SOURCE, helper)):
            subprocess.run([gxx, *flags, "-I", str(ROOT / "native"), "-o", str(output), str(source)],
                           cwd=run_dir, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)

    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--helper", str(helper)]
    def version(exe, *arguments):
        return subprocess.check_output([exe, *arguments], cwd=run_dir, env=env, text=True).strip()

    summary = {
        "platform": platform.platform(),
        "cpu": re.search(r"^model name\s*:\s*(.*)$", cpu, re.M)[1],
        "guest_total_bytes": psutil.virtual_memory().total,
        "guest_swap_total_bytes": psutil.swap_memory().total,
        "rss_limit_bytes": LIMIT_BYTES,
        "guest_reserve_bytes": RESERVE_BYTES,
        "rss_sample_interval_s": SAMPLE_S,
        "timeouts_s": TIMEOUTS,
        "yosys": version(yosys, "-V"),
        "abc": version(abc, "-c", "version"),
        "compiler": version(gxx, "--version").splitlines()[0],
        "compiler_flags": flags,
        "native_sources_git_tree": version("git", "-C", str(ROOT), "rev-parse", "HEAD:native"),
        "mapper": {"k": K, "max_cuts": MAX_CUTS, "area_recovery_passes": RECOVERY},
        "liberty": LIBERTY.name,
        "source_liberty_sha256": digest(LIBERTY),
        "liberty_sha256": digest(corner),
        "liberty_cells": CELL_NAMES,
        "cases": [],
    }
    for size in args.sizes:
        case = run_dir / str(size)
        case.mkdir()
        shutil.copyfile(corner, case / "corner.lib")
        print(f"Generating {size:,} unique AND nodes", flush=True)
        generated = subprocess.check_output([*command, "--generate", str(size)], cwd=case, env=env, text=True)
        record = json.loads(generated)
        record["input_sha256"] = digest(case / "input.aig")
        record["arms"] = {}
        (case / "flat.ys").write_text(
            f'read_aiger -module_name irregular input.aig\n'
            f'abc -exe "{abc}" -liberty corner.lib\nstat -liberty corner.lib\n', encoding="utf-8")
        summary["cases"].append(record)
        for arm, invocation in (
            ("evohdl", [*command, "--worker", str(size)]),
            ("yosys_abc", [yosys, "-Q", "-s", "flat.ys"]),
        ):
            print(f"{size:,} {arm} started", flush=True)
            result = monitor(invocation, case, arm, env)
            record["arms"][arm] = result
            write_results(run_dir / "results.json", summary)
            print(json.dumps(result), flush=True)
    return int(any(case["arms"]["evohdl"]["status"] != "PASS"
                   or case["arms"]["yosys_abc"]["status"].startswith("ERROR") for case in summary["cases"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=SIZES)
    parser.add_argument("--run", default="irregular-recheck", help="new directory name in .work")
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--abc", default="yosys-abc")
    parser.add_argument("--cxx", default="g++")
    parser.add_argument("--helper", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--generate", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.generate:
        return probe(args.helper).irregular_generate(b"input.aig", args.generate)
    if args.worker:
        evo_worker(probe(args.helper), args.worker)
        return 0
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", args.run):
        parser.error("--run must be a directory name containing letters, numbers, dashes or underscores")
    WORK.mkdir(exist_ok=True)
    with (WORK / "irregular.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return run(args)


if __name__ == "__main__":
    sys.exit(main())
