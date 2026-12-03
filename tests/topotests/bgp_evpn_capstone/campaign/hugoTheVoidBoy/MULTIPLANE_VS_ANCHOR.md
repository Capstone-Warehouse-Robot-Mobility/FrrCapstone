# Multi-plane vs anchor groups: lab results (hugoTheVoidBoy, December 2026)

Four designs on the same floor, robots and moves, at 1,000, 4,000, 8,000, 16,000, 32,000 robots, 3 seeds each, plus the original design as a baseline (seed 1 only); 65 runs in all. Every run passed and ended with every robot correct. Raw run directories are not in the repo.

## Machine

| | |
|---|---|
| Computer | AMD Ryzen 5 5625U, 12 threads, 7.4 GiB RAM, WSL2 (kernel 6.18.58.1), Ubuntu 26.04.1 |
| FRR | 10.8.0-dev (built from this repository; the anchor branch's evpn-newest patch is not used) |
| Code | `anchor-groups` branch at `cd62b52791` (same multi-plane code as `multi-plane` at `1e9a0b0d14`, which only adds run lists) |
| Host setting | `net.ipv4.neigh.default.gc_thresh1-3` raised (300,000; 1,000,000 for 16,000 robots and up) |

## Designs

| Design | Switches | Notes |
|---|---|---|
| Original | 1 plane, 2 spines, 8 robot leaves, 1 controller leaf, plain EVPN (every leaf hears every move) | Baseline: one run (seed 1) per robot count |
| Multi-plane 2x2 | 2 planes x 2 spines (4 spines), 8 robot leaves (4 per plane), 1 controller leaf per plane | |
| Multi-plane 4x1 | 4 planes x 1 spine (4 spines), 8 robot leaves (2 per plane), 1 controller leaf per plane | One spine per plane: a spine failure takes its plane down |
| Multi-plane 2x1 | 2 planes x 1 spine (2 spines), 8 robot leaves (4 per plane), 1 controller leaf per plane | One spine per plane, as above |
| Anchor groups (r41) | 2 spines (plain IP, no EVPN), 8 robot leaves, 2 groups x anchor pair (4 anchors) | Anchors are per-group route reflectors; floor-neighbour route targets; 3 s ageing fallback (`r41-final`) |

## Workload

- 16 x 8 access-point floor, zoned (one block per leaf; each plane covers the whole floor).
- Each robot asked to roam 6 times a minute (rate = robots / 10 per second), 120 one-second waves, then a final per-robot check.
- 20% corner steps, 1% far reconnects, sender-side loop detection, duplicate-address detection 30 moves / 180 s, BMP route counting.
- Seeds 1, 2 and 3 for every design and size. Run list: `mp-vs-anchor.list`; per-run rows: `mp_vs_anchor_measured.json`
  (columns from `campaigns/summarize/zoning_summary.py`, run status, and `sequence` from the BMP analysis below).
- Reproduce: `PROFILE=bmp OUT=... RUNS=... sh campaigns/sustained.sh mp-vs-anchor.list` on the anchor-groups branch.

## Results

Mean of 3 seeds (min–max when they differ). "Route changes" are RT-2 routes received, counted with BMP.

| Robots | Design | Roams/s | Leaf changes/s | Share of roams changing leaf | Route changes per robot leaf/s | Per anchor/s | Per spine/s | Busiest leaf bgpd | Busiest anchor bgpd | Busiest spine bgpd | UPDATE messages (run) | Settle after last move (s) | Correct at end | Min free memory (GB) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1,000 | original (1 plane, 2 spines) | 99 | 19.2 | 0.193 | 153 | — | 77 | 0.7% | — | 1.0% | 65,464 | 0.16 | 1/1 | 4.91 |
| 1,000 | multi-plane 2x2 | 99 | 12.2 (11.7–12.5) | 0.123 (0.118–0.126) | 49 (47–50) | — | 24 (23–25) | 0.4% | — | 0.5% | 26,527 (25,688–27,444) | 0.13 (0.12–0.13) | 3/3 | 4.95 |
| 1,000 | multi-plane 4x1 | 99 | 3.7 (3.5–4.0) | 0.037 (0.035–0.040) | 4 | — | 4 | 0.1 (0.1–0.2)% | — | 0.2% | 3,413 (3,266–3,686) | 0.10 | 3/3 | 4.94 |
| 1,000 | multi-plane 2x1 | 99 | 12.2 (11.7–12.5) | 0.123 (0.118–0.126) | 24 (23–25) | — | 24 (23–25) | 0.3% | — | 0.5% | 13,263 (12,844–13,726) | 0.12 (0.12–0.13) | 3/3 | 4.76 |
| 1,000 | anchor groups (r41) | 98 | 19.4 (18.9–19.6) | 0.197 (0.193–0.199) | 81 (79–82) | 39 (38–40) | 0 (no EVPN) | 0.8 (0.8–0.9)% | 1.0 (1.0–1.1)% | — | 52,830 (52,067–53,443) | 0.18 (0.16–0.21) | 3/3 | 4.99 |
| 4,000 | original (1 plane, 2 spines) | 396 | 79.0 | 0.199 | 632 | — | 316 | 2.0% | — | 1.7% | 149,678 | 0.39 | 1/1 | 4.74 |
| 4,000 | multi-plane 2x2 | 396 | 48.8 (48.7–49.0) | 0.123 (0.123–0.124) | 195 (195–196) | — | 98 (97–98) | 0.7% | — | 0.6% | 61,097 (60,986–61,308) | 0.22 (0.22–0.23) | 3/3 | 4.90 |
| 4,000 | multi-plane 4x1 | 395 | 14.7 (14.2–15.1) | 0.037 (0.036–0.038) | 15 (14–15) | — | 15 (14–15) | 0.3% | — | 0.4% | 9,844 (9,441–10,102) | 0.14 (0.14–0.15) | 3/3 | 4.94 |
| 4,000 | multi-plane 2x1 | 396 | 48.9 (48.8–49.0) | 0.123 (0.123–0.124) | 98 | — | 98 | 0.6% | — | 0.7% | 30,546 (30,487–30,654) | 0.24 (0.23–0.24) | 3/3 | 4.76 |
| 4,000 | anchor groups (r41) | 391 | 77.7 (77.5–78.0) | 0.198 (0.198–0.199) | 323 (322–324) | 157 (156–158) | 0 (no EVPN) | 1.7% | 1.8% | — | 135,374 (134,235–136,603) | 0.32 (0.32–0.33) | 3/3 | 4.83 |
| 8,000 | original (1 plane, 2 spines) | 791 | 157.0 | 0.199 | 1,256 | — | 628 | 3.6% | — | 2.1% | 181,498 | 0.72 | 1/1 | 4.27 |
| 8,000 | multi-plane 2x2 | 789 (789–790) | 97.9 (96.1–99.6) | 0.124 (0.122–0.126) | 391 (384–398) | — | 196 (192–199) | 1.2 (1.1–1.2)% | — | 0.8 (0.7–0.8)% | 79,967 (78,264–81,168) | 0.37 | 3/3 | 4.67 |
| 8,000 | multi-plane 4x1 | 789 | 29.2 (28.4–30.0) | 0.037 (0.036–0.038) | 29 (28–30) | — | 29 (28–30) | 0.4% | — | 0.4% | 14,563 (14,438–14,676) | 0.20 (0.20–0.21) | 3/3 | 4.79 |
| 8,000 | multi-plane 2x1 | 790 | 98.0 (96.2–99.7) | 0.124 (0.122–0.126) | 196 (192–199) | — | 196 (192–199) | 0.9% | — | 0.8% | 39,989 (39,126–40,595) | 0.38 | 3/3 | 4.70 |
| 8,000 | anchor groups (r41) | 776 (775–776) | 152.9 (152.0–154.0) | 0.197 (0.196–0.199) | 636 (632–641) | 307 (304–309) | 0 (no EVPN) | 2.7 (2.7–2.8)% | 2.6% | — | 188,027 (187,219–188,508) | 0.57 (0.56–0.58) | 3/3 | 4.57 |
| 16,000 | original (1 plane, 2 spines) | 1,574 | 310.0 | 0.197 | 2,480 | — | 1,240 | 6.5% | — | 2.5% | 206,774 | 1.54 | 1/1 | 3.52 |
| 16,000 | multi-plane 2x2 | 1,572 | 196.6 (195.7–198.0) | 0.125 (0.124–0.126) | 787 (783–792) | — | 393 (391–396) | 2.1 (2.0–2.1)% | — | 0.9 (0.9–1.0)% | 96,089 (95,652–96,540) | 0.67 (0.66–0.67) | 3/3 | 4.28 |
| 16,000 | multi-plane 4x1 | 1,571 | 60.0 (59.7–60.4) | 0.038 | 60 | — | 60 | 0.5% | — | 0.4% | 20,144 (20,035–20,274) | 0.31 | 3/3 | 4.56 |
| 16,000 | multi-plane 2x1 | 1,556 (1,547–1,573) | 194.7 (192.9–196.3) | 0.125 (0.124–0.126) | 390 (386–393) | — | 390 (386–393) | 2.5 (1.5–3.1)% | — | 1.7 (1.0–2.0)% | 49,343 (48,282–49,961) | 1.20 (0.65–1.48) | 3/3 | 4.50 |
| 16,000 | anchor groups (r41) | 1,526 (1,525–1,526) | 301.5 (299.9–304.1) | 0.198 (0.197–0.199) | 1,254 (1,250–1,262) | 604 (601–610) | 0 (no EVPN) | 4.9 (4.8–4.9)% | 4.0% | — | 238,873 (237,398–239,891) | 1.06 | 3/3 | 4.05 |
| 32,000 | original (1 plane, 2 spines) | 3,124 | 610.5 | 0.195 | 4,884 | — | 2,442 | 17.9% | — | 5.7% | 248,710 | 4.02 | 1/1 | 2.19 |
| 32,000 | multi-plane 2x2 | 3,118 | 386.2 (383.7–387.5) | 0.124 (0.123–0.124) | 1,545 (1,535–1,550) | — | 772 (767–775) | 3.6 (3.4–3.9)% | — | 1.4 (1.3–1.5)% | 110,516 (109,260–112,262) | 1.32 (1.30–1.35) | 3/3 | 3.42 |
| 32,000 | multi-plane 4x1 | 3,116 (3,115–3,119) | 117.3 (117.1–117.5) | 0.038 | 117 | — | 117 | 0.7% | — | 0.4% | 24,680 (24,396–24,845) | 0.57 (0.54–0.61) | 3/3 | 4.18 |
| 32,000 | multi-plane 2x1 | 3,036 (3,034–3,038) | 376.0 (373.6–377.4) | 0.124 (0.123–0.124) | 752 (747–755) | — | 752 (747–755) | 5.2 (5.1–5.3)% | — | 2.7 (2.7–2.8)% | 59,217 (58,615–60,238) | 2.82 (2.81–2.83) | 3/3 | 3.96 |
| 32,000 | anchor groups (r41) | 2,953 (2,952–2,954) | 579.4 (576.9–581.2) | 0.196 (0.195–0.197) | 2,409 (2,397–2,420) | 1,162 (1,156–1,168) | 0 (no EVPN) | 10.4 (10.3–10.6)% | 7.9 (7.8–8.0)% | — | 289,020 (288,270–289,869) | 2.18 (2.17–2.19) | 3/3 | 3.08 |

Anchor groups only (mid-run samples every 5 s, worst anchor):

| Robots | Settled robots with a stale route on an anchor | Anchor-pair disagreements (samples per run) | Wrong on an anchor at the end |
|---|---|---|---|
| 1,000 | 0.01% | 0.0 | 0 |
| 4,000 | 0.02 (0.02–0.03)% | 0.7 (0.0–1.0) | 0 |
| 8,000 | 0.03 (0.02–0.03)% | 0.7 (0.0–1.0) | 0 |
| 16,000 | 0.03% | 2.3 (0.0–4.0) | 0 |
| 32,000 | 0.03 (0.03–0.04)% | 13.7 (12.0–17.0) | 0 |

No run flagged a robot as a duplicate, fell behind on its waves, timed out or ran low on memory.

## MAC mobility sequence numbers

Decoded offline from every leaf's and anchor's BMP route mirror (every UPDATE received), with `seq_analysis.py`.
Per router and per robot route (MAC, or MAC+IP), a route is live from its originating leaf while any peer still advertises it.
Counts are summed over all leaves and anchors of a run (mean of 3 seeds):

- **Ties**: a new advertisement arrives with the same sequence number as a live route from another leaf.
- **Lower**: it arrives with a lower number, so the new move loses.
- **Resets**: a robot route re-advertised at sequence 0 after the router had seen it higher.
- **Harmful overlaps**: two leaves live for one route where the newest advertisement tied or lost; their length is until only one leaf was live.
  Ordinary overlaps (the new route has the higher number and wins at once; the old one is withdrawn moments later) are not counted.

| Robots | Design | Robot route adverts received | Ties | Lower | Resets to 0 | Harmful overlaps | Longest (s) | Worst router p99 (s) | Open at end | BMP gaps |
|---|---|---|---|---|---|---|---|---|---|---|
| 1,000 | original (1 plane, 2 spines) | 106,112 | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 1,000 | multi-plane 2x2 | 39,608 (38,736–40,240) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 1,000 | multi-plane 4x1 | 5,779 (5,704–5,924) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 1,000 | multi-plane 2x1 | 19,805 (19,368–20,120) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 1,000 | anchor groups (r41) | 68,765 (67,640–69,472) | 529 (440–576) | 569 (540–596) | 665 (644–680) | 756 (708–784) | 4.58 (3.86–5.91) | 4.31 (3.06–5.91) | 0 | 0 |
| 4,000 | original (1 plane, 2 spines) | 434,336 | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 4,000 | multi-plane 2x2 | 158,789 (158,592–159,104) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 4,000 | multi-plane 4x1 | 23,144 (22,904–23,328) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 4,000 | multi-plane 2x1 | 79,395 (79,296–79,552) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 4,000 | anchor groups (r41) | 276,648 (276,160–277,360) | 2,065 (2,056–2,072) | 2,441 (2,288–2,624) | 2,827 (2,628–3,020) | 3,127 (3,032–3,236) | 3.94 (3.92–3.96) | 3.63 (3.10–3.93) | 0 | 0 |
| 8,000 | original (1 plane, 2 spines) | 865,856 | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 8,000 | multi-plane 2x2 | 318,501 (314,976–321,840) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 8,000 | multi-plane 4x1 | 46,209 (45,832–46,604) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 8,000 | multi-plane 2x1 | 159,251 (157,488–160,920) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 8,000 | anchor groups (r41) | 550,477 (547,888–553,248) | 4,599 (4,488–4,664) | 4,786 (4,534–4,924) | 5,561 (5,448–5,692) | 6,481 (6,366–6,580) | 4.77 (4.11–5.10) | 3.93 (3.87–3.97) | 0 | 0 |
| 16,000 | original (1 plane, 2 spines) | 1,721,920 | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 16,000 | multi-plane 2x2 | 640,264 (638,448–642,952) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 16,000 | multi-plane 4x1 | 93,328 (93,200–93,528) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 16,000 | multi-plane 2x1 | 320,141 (319,224–321,504) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 16,000 | anchor groups (r41) | 1,102,701 (1,100,160–1,107,784) | 9,141 (8,812–9,324) | 9,640 (9,056–10,140) | 11,237 (10,516–11,772) | 13,036 (12,800–13,453) | 5.78 (5.04–6.17) | 3.89 (3.87–3.91) | 0 | 0 |
| 32,000 | original (1 plane, 2 spines) | 3,425,216 | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 32,000 | multi-plane 2x2 | 1,273,061 (1,268,128–1,275,680) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 32,000 | multi-plane 4x1 | 185,827 (185,752–185,864) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 32,000 | multi-plane 2x1 | 636,531 (634,064–637,840) | 0 | 0 | 0 | 0 | 0.00 | 0.00 | 0 | 0 |
| 32,000 | anchor groups (r41) | 2,193,688 (2,186,336–2,200,424) | 18,630 (17,972–19,330) | 19,233 (18,284–19,856) | 22,344 (21,280–23,188) | 26,312 (25,268–27,216) | 6.39 (6.19–6.63) | 3.84 (3.73–3.94) | 0 | 0 |

BMP mirror gaps (lost route copies): 0 of 65 runs; harmful overlaps still open when the capture ended: 0 runs.

## Findings and problems

| # | Type | Finding |
|---|---|---|
| 1 | Test design | The load is too light to rank throughput: the busiest bgpd peaked at 10.4% (anchor-design robot leaves, 32,000 robots). Every count grew in a straight line with robots. A rate sweep is needed to find where each design breaks. |
| 2 | Move ordering (anchor groups) | **Sequence numbers fail by design.** Across the anchor runs 1.7% of robot route advertisements tied with or lost to the old leaf's live route, and robots were re-advertised at sequence 0 after having been seen higher (22,344 times per run at 32,000 robots). Multi-plane had none of either in all 45 runs. |
| 3 | Move ordering (anchor groups) | Harmful overlaps (a router holding the old leaf's route while the new one tied or lost) last up to 6.4 s, and up to about 3.9 s at the 99th percentile. The 3 s ageing fallback does not bound them strictly. They grow in step with robots (756 per run at 1,000 robots, 26,312 at 32,000). None were left open at the end and every robot was correct at the end. |
| 4 | Move ordering (anchor groups) | Anchor-pair disagreements rise sharply at 32,000 robots (13.7 samples per run, against 2.3 at 16,000), while the share of stale robots stays about 0.03%. |
| 5 | Design (anchor groups) | Robot leaves still receive robot routes through floor-neighbour reflection: the highest robot-leaf load of all designs (2,409 route changes/s at 32,000 robots, 1.6x multi-plane 2x2). In exchange the spines carry no robot routes. |
| 6 | Performance (anchor groups) | 2.0x to 2.6x the UPDATE messages of multi-plane 2x2, growing with robots. Settling after the last move: 2.18 s at 32,000 robots against 1.32 s (2x2) and 0.57 s (4x1). |
| 7 | Performance (multi-plane 2x1) | Half the leaf route changes and UPDATEs of 2x2, but the slowest settling at 16,000 and 32,000 robots (1.20 s and 2.82 s against 0.67 s and 1.32 s for 2x2), with run-to-run spread at 16,000 (0.65–1.48 s). |
| 8 | Performance (all) | At 32,000 robots the achieved roam rate fell short of the 3,200/s asked: 3,118 (2x2), 3,116 (4x1), 3,036 (2x1), 2,953 (anchor groups). The robots were moved, but more slowly than requested, most for anchor groups. |
| 9 | Design (multi-plane 4x1 and 2x1) | One spine per plane breaks the at-least-2-spines-per-plane rule: a spine failure takes its plane's robots offline (a quarter with 4x1, half with 2x1). 4x1 had the lowest load everywhere. |
| 10 | Test design | The designs have different zone sizes: about 4% (4x1) and 12% (2x2, 2x1) of roams change leaf, against about 20% with anchors. Per leaf change, the costs are similar: 4.0 route changes per leaf for 2x2; 4.16 per leaf plus 2.0 per anchor for anchors. |
| 11 | Baseline (original design) | The original flat design (1 plane, 2 spines, one run per size) has no sequence-number failures either, but the heaviest load of all: at 32,000 robots 4,884 route changes per robot leaf per second (3.2x multi-plane 2x2, 2.0x anchor groups), the busiest leaf bgpd at 17.9%, 4.02 s to settle and the least free memory (2.19 GB). Splitting it into planes cuts every load figure, and anchor groups cut the spines' to zero. |
| 12 | Test design | No layout keeps a 1:4 spine-to-leaf ratio (anchors: 2 spines for 12 leaves; multi-plane: 2 or 4 spines for 10 or 12 leaves); the teammate's comparison parameters were kept instead. |

## Files

- `mp-vs-anchor.list`: the 65 runs (60 for the four designs, 5 for the original baseline).
- `mp_vs_anchor_measured.json`: one row per run (65) (summary columns, run status, `sequence` counts).
- `seq_analysis.py`: the sequence-number analysis, `python3 seq_analysis.py SUITE_DIR RUN_DIR ...` (SUITE_DIR is the anchor-groups `bgp_evpn_capstone`).
- `build_report.py`: rebuilds this report and the JSON from the run output (`python3 build_report.py OUT_DIR THIS_DIR`); the findings above are written by hand.
- `mp-vs-anchor-performance.png`, `mp-vs-anchor-design.png`, `mp-vs-anchor-failures.png`: the three tables as images (original design in purple; not in the design table).
