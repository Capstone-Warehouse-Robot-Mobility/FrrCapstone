# Multi-plane vs anchor groups: lab results (hugoTheVoidBoy, December 2026)

Three designs on the same floor, robots and moves, at 1,000 to 16,000 robots, 3 seeds each (36 runs).
Every run passed and ended with every robot correct. Raw run directories are not in the repo.

## Machine

| | |
|---|---|
| Computer | AMD Ryzen 5 5625U, 12 threads, 7.4 GiB RAM, WSL2 (kernel 6.18.58.1), Ubuntu 26.04.1 |
| FRR | 10.8.0-dev (built from this repository; the anchor branch's evpn-newest patch is not used) |
| Code | `anchor-groups` branch at `cd62b52791` (same multi-plane code as `multi-plane` at `1e9a0b0d14`, which only adds run lists) |
| Host setting | `net.ipv4.neigh.default.gc_thresh1-3` raised to 200,000 / 250,000 / 300,000 (1,000,000 for the 16,000-robot runs) |

## Designs

| Design | Switches | Notes |
|---|---|---|
| Multi-plane 2x2 | 2 planes x 2 spines, 8 robot leaves (4 per plane), 1 controller leaf per plane | |
| Multi-plane 4x1 | 4 planes x 1 spine, 8 robot leaves (2 per plane), 1 controller leaf per plane | One spine per plane: a spine failure takes its plane down |
| Anchor groups (r41) | 2 spines (plain IP, no EVPN), 8 robot leaves, 2 groups x anchor pair (4 anchors) | Anchors are per-group route reflectors; floor-neighbour route targets; 3 s ageing fallback (`r41-final`) |

## Workload

- 16 x 8 access-point floor, zoned (one block per leaf; each plane covers the whole floor).
- Each robot asked to roam 6 times a minute (rate = robots / 10 per second), 120 one-second waves, then a final per-robot check.
- 20% corner steps, 1% far reconnects, sender-side loop detection, duplicate-address detection 30 moves / 180 s, BMP route counting.
- Seeds 1, 2 and 3 for every design and size. Run list: `mp-vs-anchor.list`; per-run rows: `mp_vs_anchor_measured.json`
  (columns from `campaigns/summarize/zoning_summary.py`, plus run status).
- Reproduce: `PROFILE=bmp OUT=... RUNS=... sh campaigns/sustained.sh mp-vs-anchor.list` on the anchor-groups branch.

## Results

Mean of 3 seeds (min–max when they differ). "Route changes" are RT-2 routes received, counted with BMP.

| Robots | Design | Roams/s | Leaf changes/s | Share of roams changing leaf | Route changes per robot leaf/s | Per anchor/s | Per spine/s | Busiest leaf bgpd | Busiest anchor bgpd | Busiest spine bgpd | UPDATE messages (run) | Settle after last move (s) | Correct at end | Min free memory (GB) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1,000 | multi-plane 2x2 | 99 | 12.2 (11.7–12.5) | 0.123 (0.118–0.126) | 49 (47–50) | — | 24 (23–25) | 0.4% | — | 0.5% | 26,527 (25,688–27,444) | 0.13 (0.12–0.13) | 3/3 | 4.95 |
| 1,000 | multi-plane 4x1 | 99 | 3.7 (3.5–4.0) | 0.037 (0.035–0.040) | 4 | — | 4 | 0.1 (0.1–0.2)% | — | 0.2% | 3,413 (3,266–3,686) | 0.10 | 3/3 | 4.94 |
| 1,000 | anchor groups (r41) | 98 | 19.4 (18.9–19.6) | 0.197 (0.193–0.199) | 81 (79–82) | 39 (38–40) | 0 (no EVPN) | 0.8 (0.8–0.9)% | 1.0 (1.0–1.1)% | — | 52,830 (52,067–53,443) | 0.18 (0.16–0.21) | 3/3 | 4.99 |
| 4,000 | multi-plane 2x2 | 396 | 48.8 (48.7–49.0) | 0.123 (0.123–0.124) | 195 (195–196) | — | 98 (97–98) | 0.7% | — | 0.6% | 61,097 (60,986–61,308) | 0.22 (0.22–0.23) | 3/3 | 4.90 |
| 4,000 | multi-plane 4x1 | 395 | 14.7 (14.2–15.1) | 0.037 (0.036–0.038) | 15 (14–15) | — | 15 (14–15) | 0.3% | — | 0.4% | 9,844 (9,441–10,102) | 0.14 (0.14–0.15) | 3/3 | 4.94 |
| 4,000 | anchor groups (r41) | 391 | 77.7 (77.5–78.0) | 0.198 (0.198–0.199) | 323 (322–324) | 157 (156–158) | 0 (no EVPN) | 1.7% | 1.8% | — | 135,374 (134,235–136,603) | 0.32 (0.32–0.33) | 3/3 | 4.83 |
| 8,000 | multi-plane 2x2 | 789 (789–790) | 97.9 (96.1–99.6) | 0.124 (0.122–0.126) | 391 (384–398) | — | 196 (192–199) | 1.2 (1.1–1.2)% | — | 0.8 (0.7–0.8)% | 79,967 (78,264–81,168) | 0.37 | 3/3 | 4.67 |
| 8,000 | multi-plane 4x1 | 789 | 29.2 (28.4–30.0) | 0.037 (0.036–0.038) | 29 (28–30) | — | 29 (28–30) | 0.4% | — | 0.4% | 14,563 (14,438–14,676) | 0.20 (0.20–0.21) | 3/3 | 4.79 |
| 8,000 | anchor groups (r41) | 776 (775–776) | 152.9 (152.0–154.0) | 0.197 (0.196–0.199) | 636 (632–641) | 307 (304–309) | 0 (no EVPN) | 2.7 (2.7–2.8)% | 2.6% | — | 188,027 (187,219–188,508) | 0.57 (0.56–0.58) | 3/3 | 4.57 |
| 16,000 | multi-plane 2x2 | 1,572 | 196.6 (195.7–198.0) | 0.125 (0.124–0.126) | 787 (783–792) | — | 393 (391–396) | 2.1 (2.0–2.1)% | — | 0.9 (0.9–1.0)% | 96,089 (95,652–96,540) | 0.67 (0.66–0.67) | 3/3 | 4.28 |
| 16,000 | multi-plane 4x1 | 1,571 | 60.0 (59.7–60.4) | 0.038 | 60 | — | 60 | 0.5% | — | 0.4% | 20,144 (20,035–20,274) | 0.31 | 3/3 | 4.56 |
| 16,000 | anchor groups (r41) | 1,526 (1,525–1,526) | 301.5 (299.9–304.1) | 0.198 (0.197–0.199) | 1,254 (1,250–1,262) | 604 (601–610) | 0 (no EVPN) | 4.9 (4.8–4.9)% | 4.0% | — | 238,873 (237,398–239,891) | 1.06 | 3/3 | 4.05 |

Anchor groups only (mid-run samples every 5 s, worst anchor):

| Robots | Settled robots with a stale route on an anchor | Anchor-pair disagreements (samples per run) | Wrong on an anchor at the end |
|---|---|---|---|
| 1,000 | 0.01% | 0.0 | 0 |
| 4,000 | 0.02 (0.02–0.03)% | 0.7 (0.0–1.0) | 0 |
| 8,000 | 0.03 (0.02–0.03)% | 0.7 (0.0–1.0) | 0 |
| 16,000 | 0.03% | 2.3 (0.0–4.0) | 0 |

No run flagged a robot as a duplicate, fell behind on its waves, timed out or ran low on memory.

## Findings and problems

| # | Type | Finding |
|---|---|---|
| 1 | Test design | The load is too light to rank throughput: the busiest bgpd stayed in single-digit percent even at 16,000 robots. Every number grew in a straight line with robots. A rate sweep is needed to find where each design breaks. |
| 2 | Design (anchor groups) | Robot leaves still receive robot routes: floor-neighbour reflection sends each leaf its neighbours' moves. Robot-leaf load is the highest of the three designs (about 1.6x multi-plane 2x2). In exchange the spines carry no robot routes at all. |
| 3 | Design (anchor groups) | Short stale windows: a small share of settled robots had a stale route on an anchor mid-run, and anchor pairs occasionally disagreed (the move-ordering problem, covered by 3 s ageing). None were wrong at the end. |
| 4 | Performance (anchor groups) | 2.0x to 2.5x the UPDATE messages of multi-plane 2x2 (the gap grows with robots) and the slowest settling after the last move (1.06 s at 16,000 robots, against 0.67 s and 0.31 s). |
| 5 | Design (multi-plane 4x1) | Lowest load everywhere, but one spine per plane breaks the at-least-2-spines-per-plane rule: a spine failure takes a quarter of the robots offline. |
| 6 | Test design | The designs have different zone sizes: only about 4% (4x1) and 12% (2x2) of roams change leaf, against about 20% with anchors. Per leaf change the costs are similar (4.0 route changes per leaf for 2x2; 4.16 per leaf plus 2.0 per anchor for anchors). |
| 7 | Test design | No layout keeps a 1:4 spine-to-leaf ratio (anchors: 2 spines for 12 leaves; multi-plane: 4 spines for 10 or 12 leaves); the teammate's comparison parameters were kept instead. |
| 8 | Not run | 32,000 robots: stopped before the first run finished (by request); no data. |
