# Capstone Plan: Control-Plane Performance Science

**Scope:** measuring EVPN-VXLAN control-plane performance during robot mobility,
with the smallest amount of overhead that can be defended with numbers.
**Status:** living document — mirrors `mac_fdb_dad_monitoring_design.md` plus
decisions recovered from prior working sessions.

## 1. The question

How fast and how hard does the EVPN control plane react when robots move
between leaves, and how much does our measurement instrument change that answer?

- **Response:** time from a move stimulus until a remote leaf's control plane
  reflects the robot's new location.
- **Churn:** RT-2 advertisements/withdrawals, route counts, sequence changes.
- **Load capacity:** actual moves/sec the fabric sustains before misses/late
  states appear.
- **Overhead:** the CPU/RAM/latency our monitor adds on top of an instrumented
  baseline.

The deliverable is a **qualified** monitor: bounded collection, measured loss,
and a numerical comparison against an uninstrumented control. "Low overhead" is
a claim we only make after that comparison passes.

## 2. Measurement layers and why each one exists

| Layer | Tool | Answers | Why this, not that |
| --- | --- | --- | --- |
| Move truth | `move_hosts.py` + `experiment.py` scheduler | What moved, when, and whether the requested load was actually delivered | Open-loop: schedule does not depend on convergence, so misses are visible as `generator_miss` |
| Kernel FDB | `fdb_listener.py` (Netlink `RTMGRP_NEIGH`) | When each leaf's forwarding table actually changed | Event-driven, not polling; but timestamps are receipt time, not kernel time |
| FRR MAC/IP + DAD | `evpn_monitor.py` `show evpn ... json` queries | FRR's own location, mobility sequence, duplicate/freeze state | Direct FRR ground truth; sampled, so short states can be missed |
| BGP state stream | `bmp_stream.py` (BMP loc-rib) | Route table per router without polling | BMP is cheaper than table scraping; RFC 7854 may coalesce intermediate states |
| Actual RT-2 on wire | `bgp_capture.py` (tshark, decode after run) | TX→RX propagation per path, message counts | Packet capture has overhead, so it is a *reference* capture, not the only signal |
| Daemon resources | `router_observer.py` (`/proc` CPU/RSS + zebra DAD log) | bgpd/zebra CPU and memory cost | Direct per-daemon deltas; first sample is always discarded |

**Deliberately rejected:** FRR `debug bgp updates` log parsing. An earlier
session established this adds formatting/logging work inside bgpd's update path
and contaminates the timing being measured. We use packet capture and FRR JSON
state instead.

## 3. The metrics we report

Control-plane response (primary):

- `sampled_response_p95_upper_ms` — upper bound on time from stimulus to the
  first correct FRR MAC sample per leaf; p95 across leaf/move observations.
  A previous incorrect sample supplies the lower bound; a deadline crossed
  between samples is `unknown`, never a fake number.
- `propagation_p95_ms` — passive packet capture TX→RX on each spine path, when
  the reference capture is enabled.

Load and churn:

- `scheduled_moves`, `announced_moves`, `generator_misses`
- `actual_moves_per_second` (stimuli / wall duration)
- RT-2 counts per router (BMP) and per path (capture)

Overhead:

- bgpd/zebra CPU% and RSS (per-daemon deltas)
- collector CPU% and RSS
- FRR query wall duration (mean/p95) and query rate (hard cap 2/s)
- collection gaps / lost records
- host CPU% and steal%

## 4. The overhead budget (current design targets)

- One tracked robot; source + destination + one other leaf initially.
- FDB: continuous while armed.
- FRR MAC/IP refresh: every 5 s, rotating coverage, **≤ 2 commands/s total**,
  one in flight.
- DAD config: at start and every 60 s.
- UI batches: ≤ 2/s.
- Manual refresh shares the same budget; no catch-up bursts.
- FDB events never trigger a `show` command.

These are starting points, not benchmark results. They get adjusted only after
the cost is measured.

## 5. Experiment protocol (the "science" part)

1. Fixed workload per comparison: robots, leaves, cycles, interval, pattern, seed.
2. Fresh topology per run (no state leaks).
3. Profiles alternated per repeat to reduce order effects.
4. Reference capture stays on in **every** profile so incremental cost is what
   we compare; the shared capture is itself a non-zero baseline and is labeled
   as such.
5. Repeats give baseline variability; we report mean + spread, not one lucky run.
6. Stop on infrastructure/test failure, never on a slow measurement.

Overhead comparison matrix (identical workload, repeated, alternated order):

- `reference` — capture only, monitor off.
- `fdb` — + FDB listener.
- `state` — + FRR MAC/IP/DAD queries.
- `full` — FDB + state (+ BMP route counts).
- `bmp` — BMP stream only.

## 6. Build & validate order

1. **FDB history** — done: listener, move markers, saved records, UI timeline.
2. **FRR state** — done: selective MAC/IP queries + DAD status under the budget.
3. **Correctness** — done: ordinary move, planned return, gap handling;
   regression tests in `unit/`.
4. **Overhead** — in progress: sweep aggregator + qualified comparison.
5. **Scale** — after cost/loss at current workload is reported.

Remaining validation before performance claims:

- Live DAD trigger and recovery (synthetic state handled; no live freeze yet).
- Monitoring-off/on CPU/RAM + response comparison (this document, section 5).
- Real-browser chart verification.
- Per-robot RT-2 TX/RX already exists via capture; wire it into the summary.

## 7. Artifacts per run

`run.json`, `moves.jsonl`, `fdb_events.jsonl`, `frr_state.jsonl`,
`monitor_health.jsonl`, CSV exports, `results.json`, `results.csv`,
`packet_rt2.jsonl/csv`, `propagation.csv`, `capture_points.json`.

Every record: `run_id`, source, observer, collector `sequence`, UTC, monotonic
receipt/query time, MAC/IP/VNI where known. Collector sequence is our order,
never confused with BGP/kernel sequence numbers.

## 8. Defensible statements we are allowed to make

- "What moved, what each leaf installed, whether the location returned, and
  what FRR reported about mobility and DAD."
- "Collection cost is bounded and measured; overhead is qualified only after
  the off/on comparison."

We do **not** claim: exact DAD transition time, message loss from a single
signal, or that a flag change proves two robots share an address.
