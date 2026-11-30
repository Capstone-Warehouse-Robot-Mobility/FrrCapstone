# MAC, FDB, and DAD monitoring design

**Status:** Proposed design; monitoring is not implemented yet.  
**Scope:** Ahmed's monitoring and UI work.  
**Basis:** `UI_functions` at `da04c7a573`, the [student cookbook](student_cookbook.md),
the [project proposal](project_proposal.md), and the sources linked below.

## 1. Recommendation

Build a small, read-only monitor with two sources:

- **Kernel FDB notifications** to record changes as they happen, including a
  location changing and then changing back.
- **Selective FRR JSON queries** to show MAC location, mobility sequence numbers,
  and duplicate address detection (DAD) status.

Connect both to the existing UI. Start with one tracked robot and three observed
leaves. Measure the cost before increasing coverage.

Use no FRR debug commands or debug-log parsing. The target is **low, measured
overhead**, not a claim of zero overhead.

## 2. What each source means

The project measures the EVPN overlay control plane. FDB observations help explain
its interaction with the kernel; they are supporting evidence.

| Source | Question it answers | Limit |
| --- | --- | --- |
| Move script | Which robot did we move, from where to where, and when? | A requested move can fail; record completion separately. |
| Kernel FDB | What MAC location changed on this leaf? | Does not identify individual BGP messages or every internal FRR change. |
| FRR EVPN MAC/IP state | What location and sequence numbers does FRR currently hold? | A snapshot can miss a short-lived state. |
| FRR DAD state | Has FRR marked this MAC or IP duplicate? What policy is configured? | A duplicate flag is not proof that two physical robots share an address. |

DAD is relevant because frequent movement can trigger duplicate detection, and
the freeze policy can suppress local advertisements or prevent remote updates
from changing kernel entries. Therefore, FDB notifications cannot replace DAD
queries. See [NVIDIA's FRR-based EVPN documentation](https://docs.nvidia.com/networking-ethernet-software/cumulus-linux-511/Network-Virtualization/Ethernet-Virtual-Private-Network-EVPN/EVPN-Enhancements/#duplicate-address-detection).

This feature measures no application traffic, throughput, packet delivery, or
Controller ping success. Actual RT-2 TX/RX measurement is a separate integration.

## 3. How collection works

```mermaid
flowchart LR
    M[Move script: start and completion] --> C[Collector and timestamped records]
    K[Leaf kernels: FDB notifications] --> C
    F[FRR: selected MAC/IP and DAD queries] --> C
    C --> S[Saved JSONL and CSV]
    C --> U[Existing visualizer: cached state and timeline]
```

### FDB: listen for changes

Use a persistent Netlink socket in each observed leaf's network namespace.
Subscribe to neighbour notifications and retain bridge FDB messages
(`AF_BRIDGE`, `RTM_NEWNEIGH`, and `RTM_DELNEIGH`). New-neighbour messages can be
updates to existing entries, so they must not all be counted as new MACs.
Linux supports this subscription model; `bridge monitor fdb` is a useful manual
inspection tool. The collector should read structured Netlink messages directly
so it can detect errors and retain attributes. See the
[bridge manual](https://man7.org/linux/man-pages/man8/bridge.8.html#bridge_monitor_-_state_monitoring).

Retain the robot MAC, observing leaf, interface, bridge, VLAN, VNI mapping,
remote VTEP where supplied, message type, and raw flags/state. Keep an interface
map updated through link notifications: our move script transfers interfaces
between namespaces, so startup interface names alone are insufficient.

Keep bridge and VXLAN-device entries distinct. Interpret `self`, `master`, and
`extern_learn` according to their kernel meaning; a flag alone does not prove
which BGP message caused an update. Never equate kernel `local`/permanent with
FRR's meaning of a locally attached robot. See the
[FDB flag definitions](https://man7.org/linux/man-pages/man8/bridge.8.html#bridge_fdb_-_forwarding_database_management).

### MAC and DAD: ask FRR for selected entries

Use the commands already implemented in this checkout:

```text
show evpn mac vni <vni> mac <mac> json
show evpn arp-cache vni <vni> ip <ip> json
show evpn json
```

The first two provide location, local/remote sequence numbers, `detectionCount`,
and `isDuplicate`. The last provides DAD enablement, movement threshold,
detection window, and freeze configuration. Read actual settings from each leaf;
do not assume every leaf has the same defaults.

The [single-MAC handler](../../zebra/zebra_vxlan.c) looks up the requested entry.
The full-table handler walks the MAC table and explicitly warns that JSON output
is expensive at scale. The fields are generated in
[MAC output](../../zebra/zebra_evpn_mac.c) and
[IP-binding output](../../zebra/zebra_evpn_neigh.c).

Snapshots remain necessary even without FDB activity: DAD state can change
without a corresponding FDB update. Missing JSON fields mean **unknown**.
An empty result needs an EVPN/VNI availability check before it means **entry
absent**. A timeout or unsupported command means **collection failed**.

## 4. Keep the cost bounded

These are proposed starting settings, not benchmark results:

| Setting | Initial design | Reason |
| --- | --- | --- |
| Coverage | One tracked robot; source, destination, and one other leaf | Observe local learning and a remote leaf's view. |
| FDB collection | Continuous while the experiment is armed | Retain short changes between snapshots. |
| MAC/IP refresh | Every 5 seconds for that robot on the three leaves | Six small queries per round instead of full-table scans. |
| DAD configuration | At start and every 60 seconds | Settings normally change less often than entries. |
| FRR query budget | At most 2 commands/second overall; one in flight | Spread work and avoid concurrent bursts. |
| UI updates | Batched at most twice per second | Preserve records without redrawing for every event. |
| Monitoring off | Stop listeners and queries | Permit an uninstrumented baseline for this feature. |

Manual refresh shares the same budget. A slow collection delays the next one;
there is no catch-up burst. FDB events do not each launch a show command.
As coverage grows, lengthen the refresh cycle and display the actual age of each
reading. Do not silently increase the query budget with robot count.

Filter irrelevant events early and buffer file writes. Filtering in the collector
reduces processing and storage, but does not eliminate kernel notification
delivery costs. Every browser uses the same cache; opening another tab must not
create another router poller. Bound buffers and report overflow or write failure.

## 5. Preserve a trustworthy timeline

Before the first move, subscribe, collect an initial FDB snapshot, and reconcile
notifications received during setup. Start measurement only after setup is
complete. Dumps are not necessarily atomic: interrupted dumps must be retried
within a bounded setup period, or the run starts with collection marked
unavailable. See [Linux's dump consistency guidance](https://docs.kernel.org/userspace-api/netlink/intro.html#dump-consistency).

Record actual move start, port-transfer completion, announcement start/end, and
failure inside the move script. A browser click is not the move timestamp.
Keep any traffic required to introduce the robot to the fabric as an explicit,
fixed experiment stimulus; it is not a monitoring probe or a measured outcome.

All collectors in this VM use its monotonic clock for ordering and elapsed time.
Record UTC for sharing results. A Netlink timestamp is **collector receipt time**,
not an exact kernel-change or BGP-processing timestamp. Each FRR query records
start and finish; readings from different leaves are not an atomic snapshot.

Detect socket overflow (`ENOBUFS`), truncated messages, collector restarts, and
application-buffer loss. Mark the affected interval incomplete and obtain a new
baseline. Recovery does not reconstruct missing history. Netlink notification
sequence numbers do not provide a universal loss detector. See the
[Netlink manual](https://man7.org/linux/man-pages/man7/netlink.7.html).

For a given leaf, MAC, and forwarding-entry context, a location sequence
`A → B → A` is an **observed FDB return**. Compare it with recorded moves:
a planned return is expected; an unplanned return is a candidate for investigation.
Flag-only updates and copies in different tables are not location reversals.
Do not declare a return across an incomplete interval.

Correlation uses run, MAC, VNI, observer, and time. If multiple moves overlap,
retain candidate move IDs and mark ambiguity rather than inventing causality.

## 6. What appears in the UI

Add a **MAC & DAD** view linked from the topology and route chart.

| Area | Contents |
| --- | --- |
| Selection | Run, robot, leaf, VNI; monitoring on/off |
| FRR state | MAC/IP, local or remote, interface/VTEP, sequence numbers, sample age |
| DAD | Enabled/disabled, detection count, duplicate flag, threshold/window, freeze policy |
| Timeline | Actual moves, FDB changes, observed returns, sampled FRR state changes |
| Collection health | Last update, query duration, delayed readings, gaps and errors |

Use explicit labels: **Move action**, **Kernel FDB event**, and **FRR snapshot**.
Show **Duplicate flagged** separately from **Freeze policy enabled**; configuration
alone does not prove an entry is currently frozen. Display DAD independently per
leaf, since leaves may make different decisions.

The timeline preserves events even when the latest state has returned to its
original value. A sampled DAD transition is labelled **first observed at**.
Exact DAD transition timestamps are not guaranteed by this design.

The first version only observes DAD. Configuration, clear, and forced-duplicate
controls would be a separate, explicit experiment feature.

## 7. Save enough to reproduce the result

Each run saves:

| File | Contents |
| --- | --- |
| `run.json` | Schema version, commit, FRR/kernel versions, topology, tracked MAC/IPs, DAD settings, move plan, observation points, collection limits |
| `moves.jsonl` | Actual actions, results, and timing per robot |
| `fdb_events.jsonl` | Relevant notifications with original attributes and collection metadata |
| `frr_state.jsonl` | Exact commands, query start/end, raw JSON, and errors |
| `monitor_health.jsonl` | Gaps, restarts, query cost, and buffer/write failures |
| CSV exports | Flat views produced from saved records, preferably after the run |

Every record carries `run_id`, source, observer, collector sequence, UTC, and
monotonic receipt/query time. Entries also carry MAC, IP when available, and VNI
or an explicit unresolved mapping. A collector sequence is our record order,
not a BGP or kernel sequence number.

## 8. Build and validate in this order

1. **FDB history:** add the listener, move markers, saved records, and UI timeline.
2. **FRR state:** add selective MAC/IP queries and DAD status with the query budget.
3. **Correctness:** exercise an ordinary move, a deliberately planned return,
   DAD detection/recovery, and a collector gap. Confirm UI labels match evidence.
4. **Overhead:** compare repeated identical runs with this feature off, FDB only,
   FDB plus queries, and then the UI connected. Alternate run order and keep the
   topology, movement stimulus, and any independent measurement identical.
5. **Scale:** expand robots and observers only after reporting collection cost
   and loss at the current workload.

Measure `bgpd`/Zebra CPU and memory, collector CPU/memory, query duration,
collection gaps, and a consistently measured control-plane response metric.
Agree on a numerical acceptable-impact threshold before qualification; report
baseline variability and observed differences. Until that comparison passes,
describe the monitor as **bounded collection, overhead not yet qualified**.

The current runner moves eight hosts around four leaves and gates successive
moves on convergence and Controller reachability. A one-robot preset and an
explicit `A → B → A` preset require runner work. For control-plane performance
runs, schedule moves from the declared plan independently of Controller pings,
and record actual schedule delays. The existing displayed convergence timer
includes host announcement work and polling; it is not a pure BGP measurement.
See the [move helper](../../tests/topotests/bgp_evpn_capstone/lab/move_hosts.py) and
[test runner](../../tests/topotests/bgp_evpn_capstone/test_evpn_capstone.py).

## 9. Why this approach first

| Alternative | Decision |
| --- | --- |
| Frequent full-table JSON polling | Avoid: table walking and serialization grow with table size and can miss short changes. |
| FDB notifications alone | Insufficient: they do not expose FRR's DAD decision or every control-plane transition. |
| BMP Route Monitoring | Useful for a future BGP-state stream, but the standard allows intermediate states to be combined. |
| BMP Route Mirroring | Not the first choice for low-impact monitoring; it adds router work and buffering. |
| Management API subscription | Revisit when the needed EVPN fields are implemented and validated in our build. |
| Passive BGP observation | Separate work for actual RT-2 TX/RX evidence; join through shared run/MAC/VNI identifiers. |

BMP's state compression and mirroring tradeoffs are described in
[RFC 7854, sections 5–6](https://www.rfc-editor.org/rfc/rfc7854.html#section-5).
FRR documents its module and buffering requirements in the
[BMP manual](https://docs.frrouting.org/en/latest/bmp.html).
In this checkout, the EVPN information, MAC, and ARP retrieval RPC handlers are
still stubs in [zebra_nb_rpcs.c](../../zebra/zebra_nb_rpcs.c); a YANG definition
alone is not evidence of a working telemetry feed.

This first version answers: **what moved, what each observed leaf installed,
whether that location returned, and what FRR reported about MAC mobility and
DAD**. Claims about individual RT-2 messages, exact DAD transition time, or
control-plane message loss require additional evidence.
