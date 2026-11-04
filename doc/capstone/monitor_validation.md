# MAC, FDB, and DAD monitor: validation and reading the graphs

Validated on 2026-11-04 in the existing FRR container using an isolated copy at
`/tmp/capstone-monitor-validation`. No FRR debug commands were added or enabled
by the monitor. This is functional validation, not overhead qualification.

## Results

| Check | Result |
| --- | --- |
| Fresh capstone topology run | 9 tests passed in 190.26 seconds |
| Focused Python checks in the container | 11 passed: FDB parsing, return detection, unknown state, MAC/IP JSON, UI routes, cached state, and controls |
| JavaScript chart-data check | Passed: counts, event points, duplicate flag, matching time axes, and rejection of old-run records |
| Python/JavaScript syntax and diff whitespace | Passed |
| Listener shutdown | No FDB listener processes remained after teardown |

The fresh run, `428bbfa390bd`, saved 27 FDB records, 49 FRR query/state pairs,
21 route-count samples, and four move-phase records for tracked host11.
All three listeners reported ready. There were no reported collection gaps or
FRR query errors, and saved collector sequence numbers were contiguous.
This establishes that no loss was reported, not an absolute guarantee against
every possible source of missing observations.

The smallest measured interval between FRR query starts was 0.571 seconds,
consistent with the limit of at most two commands per second. Query wall time
averaged 116 ms and peaked at 196 ms in this run. Those durations include process
and namespace work; they are not FRR CPU measurements. Monitoring impact on
convergence has not been qualified.

## A real move in the fresh run

All times below are seconds since collection started. FDB times are notification
receipt times. The actual move was leaf1 to leaf2.

| Time | Source | Observation |
| --- | --- | --- |
| 57.152 | Move script | Port move started |
| 57.308 | Kernel, leaf1 | Old access-port MAC entry deleted |
| 57.513 | Kernel, leaf3 | Old remote location `10.0.0.1` deleted |
| 57.768 | Move script | Port attached to leaf2 |
| 57.986 | Kernel, leaf2 | MAC learned on `eth-host11` |
| 58.029 | Kernel, leaf1 | Remote entry points to `10.0.0.2` |
| 58.034 | Kernel, leaf3 | Remote entry points to `10.0.0.2` |

This is useful evidence that the installed MAC location followed the move.
It is not an exact BGP convergence measurement or a record of individual RT-2
advertisements and withdrawals. FRR snapshots are taken separately on each leaf;
the latest table can contain readings from different sides of a move, especially
when the run ends before the next complete refresh round.

## Correction found using the multi-move experiment

Run `33752cbb949f` contains seven tracked move starts, 152 FDB records, and 489
successful FRR queries. The seven moves include the final automatic move at the
end of the manually held test. The original detector marked 13 returns.

The old code treated a notification without a remote VTEP as a change to the
interface name. Interleaving `10.0.0.2`, `vni1000`, `10.0.0.2` therefore produced
a false return. The corrected detector uses only explicit remote VTEP addresses,
within the same observer and FDB context. Replaying that saved run produces
zero return labels. Regression tests still detect a genuine `A → B → A` sequence
and reset history after a reported collection gap.

Existing saved records retain the original labels. A new run uses the corrected
detector; historical labels must be recomputed before analysis.

## Reading each panel

| Panel | Useful signal | What it cannot establish |
| --- | --- | --- |
| RT-2 routes stored per leaf | A leaf's stored route count changes near a move | Number of advertisements/withdrawals, or whether a message was lost |
| Move actions and kernel FDB events | Old location removed, new location installed; a remote location returns to an earlier VTEP | Every internal FRR transition, or the cause of an unexpected return |
| FRR MAC mobility and duplicate status | Sampled sequence numbers and FRR's duplicate flag | Exact DAD transition time, or absence of a flag between samples |

Each graph uses the same elapsed-time axis. Select the same robot and compare
the move marker with observations on each leaf. Whole-leaf RT-2 counts remain
context: they include other robots. Recent-observation rows now include the
actual FRR location, sequence numbers, detection count, and duplicate flag.

Look for these investigation candidates:

- An unexpected remote-location return while the collection history is complete.
- A duplicate flag reported by FRR; inspect that leaf's DAD count and policy.
- A sufficiently recent FRR reading that disagrees with the expected location.
  Check its query time before attributing the difference to the network.
- A collection gap or query error. This is a monitoring problem, and prevents
  conclusions about the missing interval.

A return can be expected if the experiment deliberately moves the robot back.
Routine flag-only notifications are not location changes. Red/triangle markers
must not be interpreted automatically as a control-plane failure.

## Remaining validation before performance claims

- Trigger DAD and recovery in a controlled live experiment. Current checks cover
  real DAD configuration replies and synthetic duplicate-state handling; this
  validation run did not demonstrate a live DAD trigger or freeze.
- Compare identical monitoring-off/on workloads for CPU, memory, and independently
  measured control-plane response. A query-rate limit alone does not prove low impact.
- Visually verify chart layout in a real browser. The JavaScript data checks and
  Flask page/asset checks are automated; browser rendering was not automated.
- Add per-robot BGP route state or separately collected RT-2 TX/RX events before
  diagnosing dropped control-plane messages or precise BGP propagation delays.

## Repeat the focused checks

From this checkout:

```bash
python3 -m unittest discover -s tests/topotests/bgp_evpn_capstone/unit -v
node tests/topotests/bgp_evpn_capstone/unit/test_mac_dad_ui.js
```

The three Flask checks skip when Flask/Flask-SocketIO are unavailable. Run them
inside the FRR container for the complete suite. Run the full topology separately
using the [student cookbook](student_cookbook.md).
