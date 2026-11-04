# Measurement corrections

These changes supersede the targeted polling and permissive BMP warmup behavior
in the original monitoring design. They do not qualify monitoring overhead.

## Packet correlation

Movement records contain a contemporaneous wall-clock/monotonic pair. Packet
timestamps are compared with the individual movement's wall time, never with
`run start UTC + elapsed`. A move's window ends at the next physical move start
for that robot. Route identity, originating next hop, path and mobility sequence
must match; an absent mobility community is equivalent to sequence zero.

`propagation.csv` includes a rejection reason: missing timestamp, missing source
or destination advertisement, route identity/sequence mismatch, timestamp order,
or ambiguous candidates. Capture decoding success does not imply correlation
success. Clock-offset changes greater than 50 ms between recorded clock pairs
invalidate intersecting move windows; their propagation times remain empty.
This is conservative and cannot detect a clock excursion entirely between pairs.

Legacy journals can use event UTC timestamps for retrospective analysis. They
have fewer contemporaneous clock anchors, so new runs are preferred. Original
saved results are not rewritten automatically.

## Sampled Zebra state

MAC collection uses one detailed VNI table query per observer per round, covering
all tracked robots. IP and DAD tables are refreshed every 60 seconds. All queries
share the existing two-command-per-second cap. Query timing starts after waiting
for that cap. Short transitions can still occur between samples, and large
tables can cost more CPU per query; measure profile overhead before scaling.

Results include `deadline_coverage_fraction`, `state_assessments`, and measured
`mac_sample_interval_p95_ms`. The UI labels the sampled metric as a
first-correct-sample upper bound, not convergence latency. The existing
`sampled_response_p95_upper_ms` field remains for compatibility. Missing and
uncertain observations are not counted as successful deadline outcomes.

## BMP readiness

Experiment BMP sessions start after the initial topology/route validation.
The collector parses EVPN End-of-RIB structurally and distinguishes default
Loc-RIB view synchronization from ordinary neighbor Peer Up/Down events.
Reconnections and Loc-RIB resynchronization invalidate old readiness.

The FRR BMP snapshot walker is also repaired: advancing an RD or skipping a
non-selected Loc-RIB path must reschedule the pull writer when it emits no bytes.
Otherwise the initial dump can stall before End-of-RIB.

All required mobile-leaf views must become ready within the warmup deadline.
Failure names the missing observers and stops the test before movement. An
incomplete run is excluded from sweep averages.
Schema-3 runs are grouped separately from older collection methods in sweeps.

The producer repair requires rebuilding and installing the BMP module, not just
restarting the Python visualizer. Inside the existing configured lab container:

```bash
cd /home/frr/frr
make -j2 bgpd/bgpd_bmp.la
sudo ./libtool --mode=install /usr/bin/install -c bgpd/bgpd_bmp.la /usr/lib/frr/modules
```

New topology processes load the rebuilt module. Existing bgpd processes must be
restarted before they use it. The normal full FRR build/install also includes it.
