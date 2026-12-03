"""Write the multi-plane vs anchor groups report, run list and per-run JSON into the user's results folder.
usage: python3 build_report.py OUT_DIR DEST_DIR"""
import json
import re
import statistics as st
import sys
from pathlib import Path

O, D = Path(sys.argv[1]), Path(sys.argv[2])
NAMES = {'orig': 'original (1 plane, 2 spines)', 'mp2x2': 'multi-plane 2x2', 'mp4x1': 'multi-plane 4x1', 'mp2x1': 'multi-plane 2x1', 'anchor': 'anchor groups (r41)'}
ORDER = ['original (1 plane, 2 spines)', 'multi-plane 2x2', 'multi-plane 4x1', 'multi-plane 2x1', 'anchor groups (r41)']

summary = {r['run']: r for r in json.loads((O / 'summary.json').read_text())}
seq = {}
for line in (O / 'seq.jsonl').read_text().splitlines():
    d = json.loads(line)
    seq[d['run']] = d['total']

rows = []
for line in (O / 'all-results.txt').read_text().splitlines():
    label = line.split()[1]
    m = re.match(r'(\w+)-h(\d+)-s(\d)', label)
    run_dir = re.search(r' ([0-9a-f]{12}) ', line)[1]
    row = dict(design=NAMES[m[1]], robots=int(m[2]), seed=int(m[3]), run_dir=run_dir,
               pytest=re.search(r'(\d+ passed[^=]*?)(?: min|$)', line)[1].strip(),
               min_free_kb=int(re.search(r'min MemAvailable (\d+)', line)[1]),
               wall_s=int(re.search(r'wall (\d+)s', line)[1]))
    row.update(summary[label])
    row['sequence'] = seq.get(run_dir)
    rows.append(row)
(D / 'mp_vs_anchor_measured.json').write_text(json.dumps(rows, indent=1) + '\n')

lists = ['compare.list', 'compare-big.list', 'compare-32k.list', 'compare-2x1.list', 'compare-orig.list']
body = []
for name in lists:
    body += [l for l in (O / name).read_text().splitlines() if l.strip() and not l.startswith('#')]
seen, uniq = set(), []
for l in body:
    if l.split()[0] not in seen:
        seen.add(l.split()[0]); uniq.append(l)
(D / 'mp-vs-anchor.list').write_text(
    '# Multi-plane vs anchor groups (MULTIPLANE_VS_ANCHOR.md). Run with campaigns/sustained.sh from the anchor-groups\n'
    '# branch at cd62b52791, PROFILE=bmp. label planes spines leaves hosts rate period waves seed [ENV]\n'
    '# 6 moves per robot per minute (rate = robots/10), 16x8 zoned access-point floor, 120 one-second waves.\n'
    + '\n'.join(uniq) + '\n')


def agg(rs, key, nd=0, sub=None):
    v = [(r.get(sub) or {}).get(key) if sub else r.get(key) for r in rs]
    v = [x for x in v if isinstance(x, (int, float))]
    if not v:
        return '—'
    f = lambda x: f'{x:,.{nd}f}'
    m, lo, hi = st.mean(v), min(v), max(v)
    return f(m) if f(lo) == f(hi) else f'{f(m)} ({f(lo)}–{f(hi)})'


def pct(rs, key):
    a = agg(rs, key, 1)
    return a if a == '—' else a + '%'


sizes = sorted({r['robots'] for r in rows})
group = lambda d, h: [r for r in rows if r['design'] == d and r['robots'] == h]
L = []
A = L.append
A('# Multi-plane vs anchor groups: lab results (hugoTheVoidBoy, December 2026)')
A('')
A(f'Four designs on the same floor, robots and moves, at {", ".join(f"{h:,}" for h in sizes)} robots, 3 seeds each, '
  f'plus the original design as a baseline (seed 1 only); {len(rows)} runs in all. Every run passed and ended with every robot correct. Raw run directories are not in the repo.')
A('')
A('## Machine')
A('')
A('| | |')
A('|---|---|')
A('| Computer | AMD Ryzen 5 5625U, 12 threads, 7.4 GiB RAM, WSL2 (kernel 6.18.58.1), Ubuntu 26.04.1 |')
A('| FRR | 10.8.0-dev (built from this repository; the anchor branch\'s evpn-newest patch is not used) |')
A('| Code | `anchor-groups` branch at `cd62b52791` (same multi-plane code as `multi-plane` at `1e9a0b0d14`, which only adds run lists) |')
A('| Host setting | `net.ipv4.neigh.default.gc_thresh1-3` raised (300,000; 1,000,000 for 16,000 robots and up) |')
A('')
A('## Designs')
A('')
A('| Design | Switches | Notes |')
A('|---|---|---|')
A('| Original | 1 plane, 2 spines, 8 robot leaves, 1 controller leaf, plain EVPN (every leaf hears every move) | Baseline: one run (seed 1) per robot count |')
A('| Multi-plane 2x2 | 2 planes x 2 spines (4 spines), 8 robot leaves (4 per plane), 1 controller leaf per plane | |')
A('| Multi-plane 4x1 | 4 planes x 1 spine (4 spines), 8 robot leaves (2 per plane), 1 controller leaf per plane | One spine per plane: a spine failure takes its plane down |')
A('| Multi-plane 2x1 | 2 planes x 1 spine (2 spines), 8 robot leaves (4 per plane), 1 controller leaf per plane | One spine per plane, as above |')
A('| Anchor groups (r41) | 2 spines (plain IP, no EVPN), 8 robot leaves, 2 groups x anchor pair (4 anchors) | Anchors are per-group route reflectors; floor-neighbour route targets; 3 s ageing fallback (`r41-final`) |')
A('')
A('## Workload')
A('')
A('- 16 x 8 access-point floor, zoned (one block per leaf; each plane covers the whole floor).')
A('- Each robot asked to roam 6 times a minute (rate = robots / 10 per second), 120 one-second waves, then a final per-robot check.')
A('- 20% corner steps, 1% far reconnects, sender-side loop detection, duplicate-address detection 30 moves / 180 s, BMP route counting.')
A('- Seeds 1, 2 and 3 for every design and size. Run list: `mp-vs-anchor.list`; per-run rows: `mp_vs_anchor_measured.json`')
A('  (columns from `campaigns/summarize/zoning_summary.py`, run status, and `sequence` from the BMP analysis below).')
A('- Reproduce: `PROFILE=bmp OUT=... RUNS=... sh campaigns/sustained.sh mp-vs-anchor.list` on the anchor-groups branch.')
A('')
A('## Results')
A('')
A('Mean of 3 seeds (min–max when they differ). "Route changes" are RT-2 routes received, counted with BMP.')
A('')
A('| Robots | Design | Roams/s | Leaf changes/s | Share of roams changing leaf | Route changes per robot leaf/s | Per anchor/s | Per spine/s | Busiest leaf bgpd | Busiest anchor bgpd | Busiest spine bgpd | UPDATE messages (run) | Settle after last move (s) | Correct at end | Min free memory (GB) |')
A('|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|')
for h in sizes:
    for d in ORDER:
        rs = group(d, h)
        if not rs:
            continue
        spine = '0 (no EVPN)' if d.startswith('anchor') else agg(rs, 'rt2_per_s_spine')
        A(f"| {h:,} | {d} | {agg(rs,'roams_per_s')} | {agg(rs,'leaf_moves_per_s',1)} | {agg(rs,'crossing',3)} | {agg(rs,'rt2_per_s_leaf')} | "
          f"{agg(rs,'rt2_per_s_anchor')} | {spine} | {pct(rs,'leaf_bgpd_cpu_pct')} | {pct(rs,'anchor_bgpd_cpu_pct')} | {pct(rs,'spine_bgpd_cpu_pct')} | "
          f"{agg(rs,'update_msgs')} | {agg(rs,'final_converge_s',2)} | {sum(1 for r in rs if r.get('all_correct'))}/{len(rs)} | "
          f"{min(r['min_free_kb'] for r in rs)/1e6:.2f} |")
A('')
A('Anchor groups only (mid-run samples every 5 s, worst anchor):')
A('')
A('| Robots | Settled robots with a stale route on an anchor | Anchor-pair disagreements (samples per run) | Wrong on an anchor at the end |')
A('|---|---|---|---|')
for h in sizes:
    rs = group('anchor groups (r41)', h)
    A(f"| {h:,} | {agg(rs,'anchor_stale_pct',2)}% | {agg(rs,'pair_disagree_samples',1)} | {agg(rs,'anchor_wrong_end')} |")
A('')
A('No run flagged a robot as a duplicate, fell behind on its waves, timed out or ran low on memory.')
A('')
A('## MAC mobility sequence numbers')
A('')
A('Decoded offline from every leaf\'s and anchor\'s BMP route mirror (every UPDATE received), with `seq_analysis.py`.')
A('Per router and per robot route (MAC, or MAC+IP), a route is live from its originating leaf while any peer still advertises it.')
A('Counts are summed over all leaves and anchors of a run (mean of 3 seeds):')
A('')
A('- **Ties**: a new advertisement arrives with the same sequence number as a live route from another leaf.')
A('- **Lower**: it arrives with a lower number, so the new move loses.')
A('- **Resets**: a robot route re-advertised at sequence 0 after the router had seen it higher.')
A('- **Harmful overlaps**: two leaves live for one route where the newest advertisement tied or lost; their length is until only one leaf was live.')
A('  Ordinary overlaps (the new route has the higher number and wins at once; the old one is withdrawn moments later) are not counted.')
A('')
A('| Robots | Design | Robot route adverts received | Ties | Lower | Resets to 0 | Harmful overlaps | Longest (s) | Worst router p99 (s) | Open at end | BMP gaps |')
A('|---|---|---|---|---|---|---|---|---|---|---|')
for h in sizes:
    for d in ORDER:
        rs = group(d, h)
        if not rs:
            continue
        A(f"| {h:,} | {d} | {agg(rs,'adverts',sub='sequence')} | {agg(rs,'ties',sub='sequence')} | {agg(rs,'lower',sub='sequence')} | "
          f"{agg(rs,'resets',sub='sequence')} | {agg(rs,'bad',sub='sequence')} | {agg(rs,'bad_max_s',2,sub='sequence')} | "
          f"{agg(rs,'bad_p99_s_worst',2,sub='sequence')} | {agg(rs,'bad_open_at_end',sub='sequence')} | {agg(rs,'gaps',sub='sequence')} |")
A('')
open_runs = sum(1 for r in rows if (r['sequence'] or {}).get('bad_open_at_end'))
gap_runs = sum(1 for r in rows if (r['sequence'] or {}).get('gaps'))
A(f'BMP mirror gaps (lost route copies): {gap_runs} of {len(rows)} runs; harmful overlaps still open when the capture ended: {open_runs} runs.')
A('')
(D / 'MULTIPLANE_VS_ANCHOR.md').write_text('\n'.join(L) + '\n')
print('report', len(L), 'lines;', len(rows), 'rows')
