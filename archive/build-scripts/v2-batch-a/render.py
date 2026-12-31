from pathlib import Path
import json
import re

root = Path('build/v2-batch-a')
report = Path('benchmarks/V2_BATCH_A_REPORT.md')
metrics = [('area_um2', 'Area (um^2)'), ('dynamic_uw', 'Dynamic power (uW)'),
           ('leakage_uw', 'Leakage power (uW)'), ('total_uw', 'Total power (uW)'),
           ('wns_ns', 'Worst slack (ns)'), ('max_mhz', 'Estimated max frequency (MHz)'),
           ('rss_kib', 'Peak RSS (KiB)')]

def timer(path):
    if path.exists():
        text = path.read_text()
        rss = re.search(r'Maximum resident set size \(kbytes\): (\d+)', text)
        exitcode = re.search(r'Exit status: (\d+)', text)
        if rss and exitcode:
            signal = re.search(r'Command terminated by signal (\d+)', text)
            return int(rss[1]), 128 + int(signal[1]) if signal else int(exitcode[1])
    return None, None

lines = ['# EvoHDL V2 Batch A', '',
         'The comparison uses `sky130_fd_sc_hd__tt_025C_1v80.lib`, ideal clocks, a 50 ns period, 0.01 pF output loads, and OpenSTA statistical power with input activity 0.1 and duty cycle 0.5. Dynamic power includes switching and internal power. Frequency is derived from worst slack at this operating point. GNU time supplies per-run peak process RSS, excluding the OpenSTA process launched by Docker.', '',
         'The PicoRV32 arms start from fresh RTL synthesis using the shared tapeout frontend and a cut-point proof against the RTL. Batch A applies the new passes after EvoHDL mapping and checks emitted connectivity with a second SAT proof. The EPFL arms are synthesized from RTL in this run. Both EvoHDL priority-encoder arms use one native mapping pass. Positive percentages represent improvements. Worst-slack differences use ns and the absolute baseline slack for percentage normalization.', '',
         '## Regression runs', '', '| Check | Result | Peak RSS (KiB) |', '|---|---|---:|']
for case, label in [('build', 'Native build, make -j2'), ('build-final', 'Final native build, make -j2'), ('selftest', 'Native self-test'),
                    ('power-unit-final', 'Focused Batch A tests'), ('power-unit-native0', 'Focused Batch A tests with EVOHDL_NATIVE=0'), ('unit', 'Existing native unit suite'),
                    ('unit-native0', 'Unit suite with EVOHDL_NATIVE=0'), ('scale', '10B scaling, checkout-backed store'),
                    ('scale-linux', '10B scaling, Linux-local store')]:
    rss, code = timer(root / f'{case}.time')
    log = root / f'{case}.log'
    text = log.read_text(errors='replace') if log.exists() else ''
    summary = re.findall(r'^.*passed.* in \d+.*$', text, re.M)
    result = summary[-1] if summary else {None: 'Pending', 0: 'PASS'}.get(code, f'Exit {code}')
    lines.append(f'| {label} | {result} | {rss if rss is not None else "n/a"} |')
for fname in ['scale-linux.json', 'scale.json']:
    scale = root / fname
    if scale.exists():
        s = json.loads(scale.read_text())
        lines += ['', f"The scaling run processed {s['and_nodes']:,} AND nodes, with {s['master_peak_rss_mb']:.2f} MiB master RSS and {max(s['worker_peak_rss_mb'].values()):.2f} MiB maximum worker RSS. Hierarchical LEC returned `{s['lec_status']}`."]
        break
lines += ['', '## Side-by-side results', '']
for design in ['picorv32', 'adder', 'cavlc', 'ctrl', 'dec', 'int2float', 'priority', 'router']:
    lines += [f'### {design}', '', '| Metric | EvoHDL v1 | EvoHDL v2 Batch A | Yosys+ABC | Batch A vs v1 | Batch A vs Yosys+ABC |',
              '|---|---:|---:|---:|---:|---:|']
    results = []
    for arm in ['v1', 'batch-a', 'yosys']:
        directory = root / design / arm
        p = directory / 'metrics.json'
        d = json.loads(p.read_text()) if p.exists() else {}
        d['rss_kib'], d['exit'] = timer(directory / 'peak.time')
        results.append(d)
    def delta(k, base, new):
        if base is None or new is None:
            return 'n/a'
        if k == 'wns_ns':
            return f'{new-base:+.6f} ns ({100*(new-base)/abs(base):+.4f}%)' if base else f'{new-base:+.6f} ns'
        if not base:
            return 'n/a'
        factor = 1 if k == 'max_mhz' else -1
        return f'{100*factor*(new-base)/base:+.4f}%'
    for k, label in metrics:
        a, b, c = [r.get(k) for r in results]
        values = ' | '.join(format(v, '.10g') if v is not None else 'n/a' for v in (a, b, c))
        lines.append(f'| {label} | {values} | {delta(k,a,b)} | {delta(k,c,b)} |')
    def verdict(row):
        status = row.get('batch_a_lec', row.get('lec'))
        return 'PASS' if status == 'EQUIVALENT' else status or ('Pending' if row['exit'] is None else f'Incomplete ({row["exit"]})')
    lines.append('| Formal LEC | ' + ' | '.join(verdict(r) for r in results) + ' | n/a | n/a |')
    stats = results[1].get('power_optimization')
    if stats:
        lines.extend(['', f"Batch A inserted {stats['clock_gates']} clock gates for {stats['gated_bits']} bits, merged {stats['merged_bits']} register bits, and applied {stats['vt_swaps']} HVT swaps."])
    lines.append('')
lines += ['## Scope', '',
          'The supplied SKY130 HD corner provides integrated clock gates. MBFF selection requires positive-edge flops with matching clock, feedback enable, and asynchronous control nets. A single shared asynchronous clear or preset is eligible when the bank preserves polarity, characterized timing arcs, and total control-pin capacitance. MBFF and HVT require suitable characterized variants. Their guards use ideal-clock STA, with an additional conservative hold check for MBFF. The focused tests use a structural MBFF fixture and labeled threshold-voltage variants to exercise their guards. The low-transparent latch fallback is synthesizable and lacks physical characterization. Internal timing for the edited netlist assumes ideal clocks. OpenSTA measures the emitted gate netlists before placement.', '',
          'Reproduce an arm with `python benchmarks/run_v2_batch_a.py DESIGN ARM --work build/v2-batch-a/DESIGN/ARM --sta sta`. Run each invocation under `/usr/bin/time -v` with `EVOHDL_MAX_THREADS=2` and `OMP_NUM_THREADS=2`. Raw run logs and metrics are under `build/v2-batch-a/`.']
lines.extend(['', 'Enable Batch A with `python -m evohdl.eda synth design.v --top top --out gates.v --lib libs/sky130_fd_sc_hd__tt_025C_1v80.lib --v2-power-opt`. Individual switches are `--clock-gating`, `--mbff`, and `--multi-vt`. `--mbff-benchmark-macros` permits bank wrappers made from discrete flops.'])
report.write_text('\n'.join(lines) + '\n', encoding='utf-8')
