"""Input discovery and local staging for the industry PPA runner."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SUITES = ("epfl", "iscas89", "riscv")
PDKS = ("SKY130", "ASAP7")
SOURCE_REPOS = {
    "epfl": ("benchmarks", "https://github.com/lsils/benchmarks.git", ()),
    "iscas89": ("logikbench", "https://github.com/zeroasiccorp/logikbench.git", ("logikbench/benchmarks/iscas89",)),
    "picorv32": ("picorv32", "https://github.com/YosysHQ/picorv32.git", ()),
    "serv": ("serv", "https://github.com/olofk/serv.git", ()),
    "ibex": ("ibex", "https://github.com/lowRISC/ibex.git", ()),
    "uart": ("opencores/uart", "https://github.com/freecores/uart16550.git", ()),
    "spi": ("opencores/spi", "https://github.com/freecores/tiny_spi.git", ()),
}


@dataclass(frozen=True)
class Design:
    name: str
    suite: str
    top: str
    files: tuple[Path, ...]
    clocks: tuple[str, ...] = ()
    issue: str = ""
    frontend: str = "verilog"
    includes: tuple[Path, ...] = ()


@dataclass(frozen=True)
class Platform:
    name: str
    corner: str
    liberty: tuple[Path, ...]
    lef: tuple[Path, ...]


def sha256(path):
    with path.open("rb") as handle:
        digest = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def read_text(path: Path) -> str:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return stream.read()


def fetch_checkout(root, name, url, paths):
    dest = root / name
    if (dest / ".git").exists():
        missing = [path for path in paths if not (dest / path).exists()]
        if missing:
            subprocess.run(["git", "-C", str(dest), "sparse-checkout", "add", *missing], check=True, timeout=300)
        return
    if dest.exists():
        raise ValueError(f"cannot fetch into existing directory {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    command = ["git", "clone", "--depth", "1"]
    if paths:
        command += ["--filter=blob:none", "--sparse"]
    subprocess.run([*command, url, str(dest)], check=True, timeout=300)
    if paths:
        subprocess.run(["git", "-C", str(dest), "sparse-checkout", "set", *paths], check=True, timeout=300)


def fetch_missing(bench_dir, pdk_dir, suites, pdks):
    errors = []
    wanted = (["epfl"] if "epfl" in suites else []) + (["iscas89"] if "iscas89" in suites else [])
    if "riscv" in suites:
        wanted += ["picorv32", "serv", "ibex", "uart", "spi"]
    jobs = [(bench_dir, *SOURCE_REPOS[key]) for key in wanted]
    platforms = [name for name in pdks if not find_platform(pdk_dir, name).lef]
    if platforms:
        paths = tuple(f"flow/platforms/{'sky130hd' if name == 'SKY130' else 'asap7'}/{sub}"
                      for name in platforms for sub in ("lib", "lef"))
        jobs.append((pdk_dir, "OpenROAD-flow-scripts",
                     "https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts.git", paths))
    for root, name, url, paths in jobs:
        try:
            fetch_checkout(root, name, url, paths)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.append(f"{name}: {exc}")
    return errors


def source_revisions(bench_dir, pdk_dir):
    """Record the public checkout revisions alongside exact file hashes."""
    pdk_checkout = pdk_dir / "OpenROAD-flow-scripts"
    if not (pdk_checkout / ".git").exists():
        pdk_checkout = next((p for p in (pdk_dir, *pdk_dir.parents) if (p / ".git").exists()), pdk_checkout)
        if pdk_checkout == ROOT:
            pdk_checkout = None
    repositories = {name: bench_dir / layout for name, (layout, _, _) in SOURCE_REPOS.items()}
    repositories["ORFS"] = pdk_checkout
    revisions = {}
    for name, path in repositories.items():
        if path is None or not (path / ".git").exists():
            continue
        try:
            result = subprocess.run(["git", "-C", str(path), "rev-parse", "--verify", "HEAD"],
                                    capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            revisions[name] = result.stdout.strip()
    return revisions


def top_name(path, fallback):
    if path.suffix == ".v" or path.suffix == ".sv":
        modules = re.findall(r"(?m)^\s*module\s+([\w$]+)", read_text(path))
        if fallback in modules or not modules:
            return fallback
        return modules[-1]
    if path.suffix == ".blif":
        match = re.search(r"(?m)^\.model\s+(\S+)", read_text(path))
        return match[1] if match else fallback
    return fallback


def circuits(directories, suffix_order):
    found = {}
    for directory in directories:
        for suffix in suffix_order:
            for path in sorted(directory.glob(f"*{suffix}")):
                found.setdefault(path.stem, path)
    return found


def discover_designs(root, suites, manifest=None):
    designs = {}
    if "epfl" in suites:
        sources = circuits([root / "benchmarks" / sub for sub in ("arithmetic", "random_control")]
                           + [root / "epfl" / sub for sub in ("arithmetic", "random_control")]
                           + [root / "arithmetic", root / "random_control", root / "epfl", ROOT / "benchmarks" / "epfl"],
                           (".v", ".blif"))
        designs.update({name: Design(name, "epfl", top_name(path, name), (path,)) for name, path in sources.items()})
    if "iscas89" in suites:
        local = root / "iscas89"
        mirror = root / "logikbench/logikbench/benchmarks/iscas89"
        sources = circuits([local, mirror, *sorted(local.glob("*/rtl")), *sorted(mirror.glob("*/rtl"))],
                           (".v", ".bench", ".blif"))
        designs.update({name: Design(name, "iscas89", top_name(path, name), (path,),
                                     ("CK",) if path.suffix == ".bench" else ())
                        for name, path in sources.items()})
        if not sources:
            designs["iscas89"] = Design("iscas89", "iscas89", "", (), issue="ISCAS-89 sources absent")
    if "riscv" in suites:
        picorv = root / "picorv32/picorv32.v"
        designs["picorv32"] = Design("picorv32", "riscv", "picorv32", (picorv,))
        serv = root / "serv/rtl"
        serv_files = tuple(sorted(serv.glob("*.v")))
        designs["serv"] = Design("serv", "riscv", "serv_rf_top", serv_files, includes=(serv,),
                                 issue="" if serv_files else "SERV checkout absent")
        ibex_top = root / "ibex-build/ibex_top.v"
        ibex = root / "ibex"
        if ibex_top.is_file():
            designs["ibex"] = Design("ibex", "riscv", "ibex_top", (ibex_top,))
        elif (ibex / "rtl/ibex_top.sv").is_file():
            lowrisc = ibex / "vendor/lowrisc_ip"
            prim, generic = lowrisc / "ip/prim/rtl", lowrisc / "ip/prim_generic/rtl"
            dependencies = (
                *(prim / f"prim_{part}_pkg.sv" for part in ("util", "mubi", "secded")),
                *(generic / f"prim_{part}.sv" for part in
                  ("ram_1p_pkg", "pkg", "clock_gating", "buf", "flop", "and2", "clock_mux2")),
                *sorted(prim.glob("prim_onehot_*.sv")),
            )
            rtl = ibex / "rtl"
            designs["ibex"] = Design("ibex", "riscv", "ibex_top",
                                     (*dependencies, *sorted(rtl.glob("*.sv"))), frontend="slang",
                                     includes=(prim, lowrisc / "dv/sv/dv_utils", rtl))
        else:
            designs["ibex"] = Design("ibex", "riscv", "ibex_top", (), issue="Ibex checkout absent")
        for block, aliases in {"uart": ("uart_top", "uart"), "spi": ("tiny_spi", "spi_top", "spi")}.items():
            directory = root / "opencores" / block
            layouts = [directory / sub for sub in ("rtl/verilog", "rtl", "")]
            rtl = next((p for p in layouts if any((p / f"{top}.v").is_file() for top in aliases)), directory)
            files = tuple(sorted(p for p in rtl.glob("*.v") if re.search(r"(?m)^\s*module\s+", read_text(p))))
            tops = {path.stem: path for path in files}
            top = next((name for name in aliases if name in tops), aliases[0])
            designs[block] = Design(block, "riscv", top, files, includes=(rtl,),
                                    issue="" if top in tops else f"OpenCores {block} sources need a manifest entry")
        alu = ROOT / "designs/seed/picorv32_alu.v"
        if alu.is_file():
            designs["picorv32_alu"] = Design("picorv32_alu", "riscv", "picorv32_alu", (alu,))
    if manifest:
        for row in json.loads(manifest.read_text(encoding="utf-8"))["designs"]:
            if row["suite"] in suites:
                designs[row["name"]] = Design(
                    row["name"], row["suite"], row["top"], tuple(manifest.parent / f for f in row["files"]),
                    tuple(row.get("clocks", ())), frontend=row.get("frontend", "verilog"),
                    includes=tuple(manifest.parent / p for p in row.get("includes", ())),
                )
    return designs


def find_platform(root, name):
    if name == "SKY130":
        candidates = (root, root / "sky130hd", root / "sky130A", root / "SKY130",
                      root / "flow/platforms/sky130hd", root / "OpenROAD-flow-scripts/flow/platforms/sky130hd")
        corner = "tt_025C_1v80"
        lib_name = f"sky130_fd_sc_hd__{corner}.lib"
        for path in candidates:
            ref = path / "libs.ref/sky130_fd_sc_hd"
            lib = next((p for p in (path / "lib" / lib_name, ref / "lib" / lib_name, path / lib_name)
                        if p.is_file()), None)
            tech = next((p for p in (path / "lef/sky130_fd_sc_hd.tlef",
                                     ref / "techlef/sky130_fd_sc_hd__nom.tlef") if p.is_file()), None)
            macro = next((p for p in (path / "lef/sky130_fd_sc_hd_merged.lef",
                                      path / "lef/sky130_fd_sc_hd.lef",
                                      ref / "lef/sky130_fd_sc_hd.lef") if p.is_file()), None)
            if lib and tech and macro:
                return Platform(name, corner, (lib,), (tech, macro))
            if path == candidates[0]:
                partial = (lib,) if lib else ()
            elif lib and not partial:
                partial = (lib,)
        bundled = ROOT / "libs" / lib_name
        return Platform(name, corner, partial or ((bundled,) if bundled.is_file() else ()), ())
    candidates = (root, root / "asap7", root / "ASAP7", root / "flow/platforms/asap7",
                  root / "OpenROAD-flow-scripts/flow/platforms/asap7")
    for path in candidates:
        libs = sorted(p for p in (path / "lib").rglob("*_RVT_TT_nldm_*.lib*")
                      if re.match(r"asap7sc7p5t_(?:AO|INVBUF|OA|SEQ|SIMPLE)_", p.name))
        if not libs:
            continue
        # The platform ships both 4x historical abstracts and area-scaled 1x abstracts.
        tech = path / "lef/asap7_tech_1x_201209.lef"
        macros = sorted((path / "lef").glob("*R_1x*.lef*"))
        return Platform(name, "RVT_TT_NLDM", tuple(libs), (tech, *macros) if tech.is_file() and macros else ())
    return Platform(name, "RVT_TT_NLDM", (), ())


_LIB_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|/\*.*?\*/|//[^\n]*|[{}();:,]|[\w.$+\-]+', re.S)


def liberty_parts(text):
    """Extract complete top-level groups while preserving nested Liberty text."""
    depth = 0
    first = close = start = None
    members = []
    pending = []
    for token in _LIB_TOKEN.finditer(text):
        value = token[0]
        if value.startswith(("//", "/*")):
            continue
        if value == "{":
            if depth == 0:
                first = token.end()
            if depth == 1:
                if not pending:
                    raise ValueError("unnamed Liberty group")
                start = pending[0].start()
                key = tuple(t[0].strip('"') for t in pending)
                pending.clear()
            depth += 1
        elif value == "}":
            depth -= 1
            if depth == 1:
                group = text[start:token.end()]
                if key[0] == "normalized_driver_waveform":
                    name = re.search(r'driver_waveform_name\s*:\s*"([^"]+)"', group)
                    if name:
                        key = (*key, name[1])
                members.append((key, start, group))
            if depth == 0:
                close = token.start()
        elif depth == 1:
            if value == ";":
                pending.clear()
            else:
                pending.append(token)
    if first is None or close is None or depth:
        raise ValueError("unbalanced Liberty library")
    return text[:first], text[first:close], members


def stage_platform(platform, work):
    """Materialize Liberty/LEF and prepare one ABC Liberty library."""
    first, body, groups = liberty_parts(read_text(platform.liberty[0]))
    if len(platform.liberty) > 1:
        known = {key: value for key, _, value in groups}
        header = body[:groups[0][1] - len(first)]
        extras = []
        for path in platform.liberty[1:]:
            _, _, addition = liberty_parts(read_text(path))
            for key, _, value in addition:
                if key not in known:
                    known[key] = value
                    extras.append(value)
                elif "cell" in key[:1] or re.sub(r"\s+", "", value) != re.sub(r"\s+", "", known[key]):
                    raise ValueError(f"conflicting Liberty group {' '.join(key)} in {path.name}")
        body = header + "\n" + "\n".join([*(value for _, _, value in groups), *extras])
    (work / "corner.lib").write_text(first + body + "\n}\n", encoding="utf-8")
    lefs = []
    for i, path in enumerate(platform.lef):
        name = f"abstract-{i}.lef"
        (work / name).write_text(read_text(path), encoding="utf-8")
        lefs.append(name)
    return lefs
