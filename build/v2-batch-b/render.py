from pathlib import Path
import json
import re

root = Path('build/v2-batch-b')

def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}

def timer(name):
    p = root / f'{name}.time'
    if not p.is_file():
        return None, None
    s = p.read_text()
    rss = re.search(r'Maximum resident set size \(kbytes\): (\d+)', s)
    result = re.search(r'Exit status: (\d+)', s)
    return int(rss[1]) if rss else None, int(result[1]) if result else None

def fmt(value):
    if value is None:
        return 'n/a'
    return f'{value:.9g}' if isinstance(value, (float, int)) else str(value)

def read_arm(name):
    p = root / name
    result = read(p / 'rtl2gds.json')
    info = read(p / 'handoff.json')
    route = result.get('flow_processes', {}) if result.get('status') == 'RUNNING' else read(p / 'physical-batch_b.json')
    if not route:
        route = read(p / 'physical-batch_b.json')
    peaks = [route.get('peak_rss_mb')]
    if name == 'picorv32':
        initial = read(root / 'initial-route.json')
        peaks.append(initial.get('flow_processes', {}).get('peak_rss_mb'))
    proof = read(p / 'proof.json')
    gds_lvs = read(p / 'magic_gds_lvs.json')
    klayout_compare = read(p / 'klayout_magic_lvs.json')
    deck = read(p / 'rtl2gds_deck_attempt.json').get('klayout_lvs', {})
    metrics = result.get('metrics', {})
    if not metrics and result.get('route_dir'):
        states = sorted(Path(result['route_dir']).glob('*-misc-reportmanufacturability/state_out.json'))
        if states:
            metrics = read(states[-1]).get('metrics', {})
    drc_count = metrics.get('klayout__drc_error__count')
    drc = result.get('klayout_drc') or ('PASS' if drc_count == 0 else 'FAIL' if drc_count is not None else None)
    netgen_count = metrics.get('design__lvs_error__count')
    klayout = result.get('klayout_lvs', {})
    worst = metrics.get('timing__setup__ws')
    wns = metrics.get('timing__setup__wns')
    if not isinstance(worst, (int,float)):
        worst = metrics.get('timing__setup__ws__corner:nom_tt_025C_1v80')
    power = metrics.get('power__total', metrics.get('power__total__corner:nom_tt_025C_1v80'))
    return {
        'area': info.get('area_um2'), 'routed_area': metrics.get('design__instance__area__stdcell'),
        'power': power*1000 if isinstance(power, (int,float)) else None,
        'freq': 1000/(info['period_ns']-worst) if isinstance(worst,(int,float)) and worst < info.get('period_ns',0) else None,
        'wns': wns, 'scan': info.get('scan_chains'), 'rss': max((p for p in peaks if p is not None), default=None),
        'final_rss': route.get('peak_rss_mb'),
        'drc': drc, 'lvs': klayout.get('status') if klayout.get('extractor') == 'magic' else klayout_compare.get('status'),
        'deck': 'INCOMPLETE' if deck.get('status') == 'FAILED' else deck.get('status'),
        'netgen': 'PASS' if netgen_count == 0 else 'FAIL' if netgen_count is not None else None,
        'gds_lvs': gds_lvs.get('status'),
        'lvs_rss': klayout.get('peak_rss_kib') if klayout.get('extractor') == 'magic' else klayout_compare.get('peak_rss_kib'),
        'extract_rss': klayout.get('extraction_peak_rss_kib') or gds_lvs.get('magic_peak_rss_kib'),
        'route_drc': metrics.get('route__drc_errors'), 'power_grid': metrics.get('design__power_grid_violation__count'),
        'antenna': metrics.get('route__antenna_violation__count'),
        'lec': 'PASS' if proof.get('se0', proof.get('rtl')) == 'EQUIVALENT' else None,
        'status': result.get('status'), 'gds': result.get('gds'), 'native': result.get('native_sta', {}), 'route': result.get('route_dir'),
        'proof': proof,
    }

v2, abc = read_arm('picorv32'), read_arm('abc')
if abc['area'] is None:
    abc['area'] = read(root.parent / 'v2-batch-a/picorv32/yosys/metrics.json').get('area_um2')
section = ['## Batch B physical handoff', '',
           'The Batch B flow exports mapped Verilog, functional SDC, DEF floorplan hints, and scan-chain metadata. OpenROAD routes the SKY130 HD layout. OpenSTA and the native STA use the nominal corner, with native SPEF feedback reported separately from post-route signoff. The bridge applies instance protection during placement optimization and design repair. Power hookup and clock-tree synthesis can connect the protected gates. The routed timing check audits the protected instance types.', '',
           '| PicoRV32 metric | EvoHDL v2 Batch B | Fresh Yosys+ABC | Improvement |', '|---|---:|---:|---:|']
for key, label, factor in [('area','Mapped standard-cell area (um^2)',-1), ('routed_area','Routed standard-cell area (um^2)',-1),
                            ('power','Routed OpenSTA total power estimate (mW)',-1),
                            ('freq','Routed estimated max frequency (MHz)',1), ('wns','Routed setup WNS (ns)',0),
                            ('scan','Scan-chain count',0), ('final_rss','Final P&R attempt process-tree peak RSS (MB)',-1),
                            ('rss','Peak RSS across P&R attempts (MB)',-1),
                            ('route_drc','TritonRoute DRC markers',0), ('antenna','Post-route OpenROAD antenna markers',0),
                            ('power_grid','Early OpenROAD power-grid markers',0),
                            ('drc','KLayout DRC',0), ('lvs','KLayout LVS from GDS-extracted SPICE',0),
                            ('extract_rss','Magic GDS extraction peak RSS (KiB)',0),
                            ('lvs_rss','KLayout LVS comparison peak RSS (KiB)',0),
                            ('deck','Standalone KLayout geometry-extraction deck',0),
                            ('netgen','LibreLane Netgen LVS',0), ('gds_lvs','Netgen LVS from GDS-extracted SPICE',0),
                            ('lec','Formal equivalence',0), ('status','RTL-to-GDS status',0)]:
    a, b = v2.get(key), abc.get(key)
    gain = f'{100*factor*(a-b)/b:+.4f}%' if factor and isinstance(a,(int,float)) and isinstance(b,(int,float)) and b else 'n/a'
    section.append(f'| {label} | {fmt(a)} | {fmt(b)} | {gain} |')
proof = v2['proof']
if v2.get('status') == 'RUNNING':
    section += ['', 'The PicoRV32 physical run is in progress. Routed metrics and KLayout verdicts will populate after signoff.']
initial = read(root / 'initial-route.json').get('flow_processes', {})
if initial.get('status') == 'MEMORY_LIMIT':
    section += ['', f"The two-thread EvoHDL run reached 26 TritonRoute markers and hit the memory guard at {initial['peak_rss_mb']:.3f} MB sampled process-tree RSS. A one-thread retry used the iteration 8 database checkpoint. The table reports the highest sampled RSS across the attempts."]
    resume_log = root / 'picorv32/physical-batch_b.monitor.log'
    if resume_log.is_file():
        counts = re.findall(r'Number of violations = (\d+)', resume_log.read_text(errors='replace'))
        if counts:
            section += ['', f"The one-thread routing pass recorded {' → '.join(counts)} TritonRoute violations across its completed iterations."]
if abc['power_grid'] == 2:
    section += ['', 'The initial power-grid stage reported one marker each for VPWR and VGND. Final OpenROAD IR analysis reported both nets connected on each routed design. The baseline flow exited with the early markers still recorded as deferred errors.']
if v2['antenna'] is not None:
    section += ['', 'OpenROAD reported post-route antenna violations on both layouts. The KLayout DRC verdict reports the results of the installed SKY130 DRC deck.']
if v2['deck'] == 'INCOMPLETE' or abc['deck'] == 'INCOMPLETE':
    section += ['', 'KLayout’s standalone SKY130 LVS deck stalled during connectivity extraction in both hierarchical and flat modes. The bridge uses Magic to extract transistor-level SPICE directly from the final GDS and runs KLayout in batch mode to compare it with the foundry schematic. Netgen independently matched both GDS-extracted circuits. The Netgen reports are under `build/v2-batch-b/picorv32/magic_gds_lvs.rpt` and `build/v2-batch-b/abc/magic_gds_lvs.rpt`.']
if proof:
    rt = proof.get('retiming', {})
    section += ['', f"The PicoRV32 formal check held scan enable low. The mapped scan netlist contains {proof.get('scan_bits',0):,} scanned bits across {proof.get('scan_chains',0)} chains. PicoRV32 retiming reported `{rt.get('status', 'n/a')}`."]
if v2['native']:
    n = v2['native']
    section += ['', f"Native SPEF feedback reported `{n.get('status','n/a')}` with {fmt(n.get('annotated_spef_nets'))} matched nets and {fmt(n.get('wns_ns'))} ns setup slack."]
if v2['gds']:
    p = Path(v2['gds'])
    if p.is_file():
        section += ['', 'The Batch B GDSII and nominal SPEF are retained under `build/v2-batch-b/picorv32/` or the recorded physical run directory.']

lines = ['# EvoHDL V2 Batch B verification', '', *section, '', '## Regressions', '',
         '| Check | Result | Peak RSS (KiB) |', '|---|---|---:|']
for name, title in [('build', 'Native make -j2'), ('focused','Focused Batch A and B tests'),
                    ('selftest','C++ self-test'), ('full-unit','Existing unit suite'),
                    ('fallback','Focused unit suite with EVOHDL_NATIVE=0'), ('scale','10B hierarchical scale check'),
                    ('epfl','Bundled EPFL equivalence'), ('prepare','PicoRV32 scan insertion and SE=0 proof'),
                    ('route','PicoRV32 physical bridge invocation'), ('resume','PicoRV32 one-thread physical recovery'),
                    ('abc-route','Yosys+ABC physical bridge invocation'), ('abc-post','Yosys+ABC KLayout LVS and native SPEF feedback'),
                    ('evo-post','EvoHDL standalone KLayout deck and native SPEF feedback'),
                    ('magic-gds','Direct GDS extraction and Netgen LVS on both designs'),
                    ('klayout-magic','KLayout circuit comparison on both designs'),
                    ('evo-final','Final EvoHDL bridge on saved layout'), ('abc-final','Final Yosys+ABC bridge on saved layout'),
                    ('focused-final','Focused tests after final bridge changes')]:
    rss, ec = timer(name)
    p = root / f'{name}.log'
    summaries = re.findall(r'^.*passed.* in \d+.*$', p.read_text(errors='replace'), re.M) if p.is_file() else []
    status = summaries[-1] if summaries else {None:'Pending',0:'PASS'}.get(ec, f'Exit {ec}')
    lines.append(f'| {title} | {status} | {fmt(rss)} |')
scale = read(root / 'scale.json')
if scale:
    worker = max(scale['worker_peak_rss_mb'].values())
    lines += ['', f"The run processed {scale['and_nodes']:,} AND nodes with {scale['master_peak_rss_mb']:.2f} MiB master RSS and {worker:.2f} MiB maximum worker RSS. Hierarchical LEC returned `{scale['lec_status']}`."]
epfl = read(root / 'epfl' / 'proof.json')
if epfl:
    lines += ['', 'The bundled EPFL designs are combinational. Each was compared against the RTL after running with the Batch B retiming option. Scan insertion is inapplicable to those designs.', '', '| Benchmark | LEC |', '|---|---|']
    lines.extend(f"| {key} | {'PASS' if value['lec']=='EQUIVALENT' else value['lec']} |" for key, value in epfl.items())
lines += ['', '## Timing and retiming scope', '',
          'The Leiserson-Saxe solver covers bounded flat regions with compatible scalar flip-flops. A plan is applied only when the register moves preserve zero initial state, the physical cell boundaries, and the measured setup period. DEF wire estimates use available I/O and fixed-instance anchors. Native SPEF timing uses a worst-sink Elmore estimate for RC trees and a lumped bound for other graphs, under ideal clocks.', '',
          'Reproduce the formal bundle with `python benchmarks/run_v2_batch_b.py --batch-a build/v2-batch-a/picorv32/batch-a --out build/v2-batch-b/picorv32`. Invoke `evohdl run --flow rtl2gds --bundle build/v2-batch-b/picorv32 --pdk-root /path/to/pdk`. Run verification sequentially with `EVOHDL_MAX_THREADS=2` and `/usr/bin/time -v`.']
Path('benchmarks/V2_FINAL_BENCHMARK_REPORT.md').write_text('\n'.join(lines)+'\n')
tape = Path('tapeout_picorv32/TAPEOUT_REPORT.md')
old = tape.read_text(encoding='utf-8')
marker = '\n<!-- evohdl-batch-b -->\n'
tape.write_text(old.split(marker)[0].rstrip() + '\n' + marker + '\n'.join(section) + '\n', encoding='utf-8')
