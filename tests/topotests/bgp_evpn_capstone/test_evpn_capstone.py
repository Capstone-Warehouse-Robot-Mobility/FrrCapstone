#!/usr/bin/env python
# SPDX-License-Identifier: ISC

#
# test_evpn_capstone.py
# Part of NetDEF Topology Tests
#
# Copyright (c) 2026 by the FRR Capstone Program
#

"""
test_evpn_capstone.py: Bring-up test for the Capstone EVPN fabric.

The topology matches project_topology.pdf:

  * spine1, spine2           - eBGP underlay, EVPN transit (AS 65000)
  * leaf1 .. leaf4           - VTEPs, L2VNI 1000 (subnet 45.0.0.0/24, SVI 45.0.0.1)
  * leaf5                    - VTEP, L2VNI 2000 (SVI 20.0.0.1), hosts the Controller
  * all leaves               - L3VNI 500 in tenant VRF500 (symmetric IRB)
  * host11/host12 .. host41/host42 - dual hosts behind leaf1..leaf4
  * Controller               - behind leaf5

The underlay runs eBGP-unnumbered between each leaf and both spines. EVPN is
carried over the same sessions with explicit route-targets so that routes
import correctly across the different leaf ASNs.

This test validates that the fabric comes up:
  * every FRR process starts,
  * the eBGP underlay sessions reach Established,
  * the L2VPN EVPN sessions reach Established, and
  * every leaf has learned its L2VNI and the L3VNI (500).

It then moves the L2VNI 1000 hosts to randomly selected different leaves. leaf5 is not part of the ring because it serves a different
L2VNI and subnet.

The visualizer can add hosts to leaf1..leaf4. The test starts with the hosts set
on the page, then adds or deletes hosts while it serves move requests. Added
hosts join every check above and move with the other hosts.

The visualizer's button can also drive the moves, choosing how many moves to
make and the interval between the start of each move (moves do not wait for
EVPN to converge; convergence is checked after the last move). It starts this test with
MOBILITY_RUN_ONCE set, which makes the test run that one request and finish. Set
MOBILITY_HOLD_SECONDS by hand to keep the topology up for several requests.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

# Save the Current Working Directory to find configuration files.
CWD = os.path.dirname(os.path.realpath(__file__))
sys.path.append(os.path.join(CWD, "../"))
sys.path.append(CWD)

# pylint: disable=C0413
# Import topogen and topotest helpers
from lib import topotest
from lib.topogen import Topogen, get_topogen
from lib.topolog import logger
from host_allocation import host_identity, initial_hosts
from move_hosts import delete_host, in_parallel, move_hosts_to_random_leaf, select_hosts
from move_hosts import _move_port
from evpn_monitor import EvpnMonitor
from experiment import Experiment, run_schedule
from benchmark_topology import leaves_for, router_config
from bgp_capture import Capture, analyze_captures
from rt2_counter import Rt2Counter
from experiment_results import Assessment

EXPERIMENT = Experiment.parse(json.loads(os.environ['CAPSTONE_EXPERIMENT'])) if os.environ.get('CAPSTONE_EXPERIMENT') else None

pytestmark = [pytest.mark.bgpd, pytest.mark.evpn]

# Shared anycast gateway MAC used by every SVI.
ANYCAST_MAC = "00:00:5e:00:01:01"

SPINES = {
    "spine1": "10.0.0.101",
    "spine2": "10.0.0.102",
}

# Per-leaf description. "hosts" maps host name -> (ip/prefix, mac).
LEAVES = {
    "leaf1": {
        "lo": "10.0.0.1",
        "l2vni": 1000,
        "l2br": "br1000",
        "svi": "45.0.0.1/24",
        "hosts": initial_hosts("leaf1"),
        "gw": "45.0.0.1",
    },
    "leaf2": {
        "lo": "10.0.0.2",
        "l2vni": 1000,
        "l2br": "br1000",
        "svi": "45.0.0.1/24",
        "hosts": initial_hosts("leaf2"),
        "gw": "45.0.0.1",
    },
    "leaf3": {
        "lo": "10.0.0.3",
        "l2vni": 1000,
        "l2br": "br1000",
        "svi": "45.0.0.1/24",
        "hosts": initial_hosts("leaf3"),
        "gw": "45.0.0.1",
    },
    "leaf4": {
        "lo": "10.0.0.4",
        "l2vni": 1000,
        "l2br": "br1000",
        "svi": "45.0.0.1/24",
        "hosts": initial_hosts("leaf4"),
        "gw": "45.0.0.1",
    },
    "leaf5": {
        "lo": "10.0.0.5",
        "l2vni": 2000,
        "l2br": "br2000",
        "svi": "20.0.0.1/24",
        "hosts": {
            "controller": ("20.0.0.51/24", "00:00:00:00:00:51"),
        },
        "gw": "20.0.0.1",
    },
}

if EXPERIMENT:
    LEAVES = leaves_for(EXPERIMENT)

# Host name -> MAC, and how many hosts each leaf has before any are added.
HOST_MACS = {
    host: addresses[1]
    for spec in LEAVES.values()
    for host, addresses in spec["hosts"].items()
}
BUILT_IN_HOSTS = {leaf: len(spec["hosts"]) for leaf, spec in LEAVES.items()}

L3VNI = 500
L3BR = "br500"
TENANT_VRF = "VRF500"

VISUALIZER_URL = os.environ.get("VISUALIZER_URL", "http://127.0.0.1:5000")

ENABLE_LIVE_ROUTE_GRAPH = (
    os.environ.get("ENABLE_LIVE_ROUTE_GRAPH", "true").lower() == "true" and not EXPERIMENT
)
ROUTE_SAMPLE_INTERVAL = max(
    0.5, float(os.environ.get("ROUTE_SAMPLE_INTERVAL_SECONDS", "1.0"))
)
_sampler_stop = threading.Event()
_rt2_counter = None
_graph_started = None  # time 0 on the route chart's x axis: the first move's start
_moves_started = None  # set once the first move starts; no samples are sent before
# A robot's move has converged within the deadline if every mobile leaf's FRR MAC
# state shows it at its new leaf no later than this many seconds after its port
# is attached to the new leaf.
INSTALL_DEADLINE_SECONDS = float(os.environ.get("INSTALL_DEADLINE_SECONDS", "2"))
_install = None  # live _InstallTracker while the route graph runs
_monitor = None

MOBILE_L2VNI = 1000
MOBILE_L2BR = "br1000"
MOBILE_GW = "45.0.0.1"
CONTROLLER_IP = "20.0.0.51"
MOBILITY_HOLD_SECONDS = float(os.environ.get("MOBILITY_HOLD_SECONDS", "0"))
MOBILITY_RUN_ONCE = os.environ.get("MOBILITY_RUN_ONCE", "false").lower() == "true"


def _viz_post(event):
    "Best-effort POST of one event to the visualizer; return False if unreachable."
    req = urllib.request.Request(
        VISUALIZER_URL + "/event",
        data=json.dumps(event).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=1).close()
        return True
    except (urllib.error.URLError, OSError):
        return False


def _viz_take_move_request():
    "Return the move request queued by the visualizer's button, or None."
    try:
        with urllib.request.urlopen(
            VISUALIZER_URL + "/mobility/next", timeout=1
        ) as response:
            return json.load(response)["move"]
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return None


def _viz_added_host_counts():
    "Return how many added hosts the page wants on each leaf."
    try:
        with urllib.request.urlopen(VISUALIZER_URL + "/hosts", timeout=1) as response:
            return json.load(response)["counts"]
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return {}


def _viz_mobility_status(state, detail):
    "Tell the visualizer page what the move button is doing."
    _viz_post({"action": "MOBILITY_STATUS", "state": state, "detail": detail})


def _viz_publish_moves(moves):
    "Redraw moved hosts: drop every old link before adding any new one."
    for host, (old_leaf, _) in moves.items():
        _viz_post({"action": "DEL_LINK", "source": old_leaf, "target": host})
    for host, (_, new_leaf) in moves.items():
        _viz_post({"action": "ADD_LINK", "source": new_leaf, "target": host})


def _viz_publish_added_host(tgen, leaf, host):
    "Draw a host added to the running topology."
    _viz_post({"action": "ADD_NODE", "id": host, "type": "host"})
    _viz_post({"action": "ADD_LINK", "source": leaf, "target": host})
    _viz_publish_host_config(tgen, host)


def _viz_publish_topology():
    "Send the fabric nodes and links to the visualizer, if it is running."
    if not _viz_post({"action": "RESET"}):
        logger.info("Visualizer not reachable at %s, skipping", VISUALIZER_URL)
        return False

    for spine in SPINES:
        _viz_post({"action": "ADD_NODE", "id": spine, "type": "spine"})
    for leaf, spec in LEAVES.items():
        _viz_post({"action": "ADD_NODE", "id": leaf, "type": "vtep"})
        for host in spec["hosts"]:
            _viz_post({"action": "ADD_NODE", "id": host, "type": "host"})

    for spine in SPINES:
        for leaf in LEAVES:
            _viz_post({"action": "ADD_LINK", "source": spine, "target": leaf})
    for leaf, spec in LEAVES.items():
        for host in spec["hosts"]:
            _viz_post({"action": "ADD_LINK", "source": leaf, "target": host})
    return True


def _viz_publish_host_config(tgen, host):
    "Send one host's addresses and routes for the visualizer's click panel."
    _viz_post(
        {
            "action": "NODE_CONFIG",
            "id": host,
            "config": tgen.net[host].cmd("ip -br addr; ip -br link; ip route"),
        }
    )


def _viz_publish_configs(tgen):
    "Send each node's configuration so the visualizer can show it on click."
    for rname, router in tgen.routers().items():
        _viz_post(
            {
                "action": "NODE_CONFIG",
                "id": rname,
                "config": router.vtysh_cmd("show running-config"),
            }
        )
    for spec in LEAVES.values():
        for host in spec["hosts"]:
            _viz_publish_host_config(tgen, host)


def _leaf_route_counts(router):
    "Return RT-2, all-EVPN and received-prefix counts for one leaf."
    macip = router.vtysh_cmd(
        "show bgp l2vpn evpn route type macip json", isjson=True
    )
    evpn = router.vtysh_cmd("show bgp l2vpn evpn route json", isjson=True)
    summary = router.vtysh_cmd("show bgp l2vpn evpn summary json", isjson=True)
    pfx_rcvd = sum(
        int(peer.get("pfxRcd", 0)) for peer in summary.get("peers", {}).values()
    )
    return {
        "macip": int(macip.get("numPrefix", 0)),
        "evpn": int(evpn.get("numPrefix", 0)),
        "pfx_rcvd": pfx_rcvd,
    }


def _leaf_dad_entries(router):
    """Return {(kind, address): entry} for what zebra flags as duplicate on the mobile L2VNI.

    kind is "mac" or "ip". zebra prints "{}" when nothing is flagged.
    """
    macs = router.vtysh_cmd(
        "show evpn mac vni {} duplicate json".format(MOBILE_L2VNI), isjson=True
    )
    ips = router.vtysh_cmd(
        "show evpn arp-cache vni {} duplicate json".format(MOBILE_L2VNI), isjson=True
    )
    entries = {("mac", mac): entry for mac, entry in macs.get("macs", {}).items()}
    entries.update(
        (("ip", ip), entry) for ip, entry in ips.items()
        if ip != "numArpNd" and isinstance(entry, dict)
    )
    return entries


def _host_for(kind, address):
    "Return the host name that owns a MAC or IP address, or None."
    for spec in LEAVES.values():
        for host, (ip, mac) in spec["hosts"].items():
            if (mac.lower() if kind == "mac" else ip.split("/")[0]) == address.lower():
                return host
    return None


# (leaf, kind, address) -> host, for entries flagged at the previous sample.
_dad_flagged = {}


def _dad_counts(tgen):
    """Count distinct duplicate MACs and IPs across the mobile leaves.

    Each entry that becomes flagged or is cleared since the previous sample is
    logged and sent to the visualizer as a DAD_EVENT. Times are when the sample
    saw the change, so they are up to one sample interval after zebra flagged it.
    """
    flagged, errors = {}, []
    for leaf in _mobile_leaves():
        try:
            entries = _leaf_dad_entries(tgen.gears[leaf])
        except Exception:  # pylint: disable=broad-except
            # Unknown, not zero: keep this leaf's previous flags.
            errors.append(leaf)
            flagged.update({k: v for k, v in _dad_flagged.items() if k[0] == leaf})
            continue
        for (kind, address), entry in entries.items():
            key = (leaf, kind, address)
            flagged[key] = _dad_flagged.get(key) or {
                "host": _host_for(kind, address),
                "count": entry.get("detectionCount"),
            }

    elapsed = round(time.monotonic() - _graph_started, 1)
    changes = [("detected", k, v) for k, v in flagged.items() if k not in _dad_flagged]
    changes += [("cleared", k, v) for k, v in _dad_flagged.items() if k not in flagged]
    for event, (leaf, kind, address), info in changes:
        logger.warning(
            "DAD %s at t=%.1fs (%s): host %s %s %s on %s",
            event, elapsed, time.strftime("%H:%M:%S"), info["host"] or "unknown",
            kind.upper(), address, leaf,
        )
        _viz_post({
            "action": "DAD_EVENT", "event": event, "t": elapsed,
            "ts": time.strftime("%H:%M:%S"), "host": info["host"], "leaf": leaf,
            "kind": kind, "address": address, "count": info["count"],
        })
    _dad_flagged.clear()
    _dad_flagged.update(flagged)

    return {
        "macs": len({a for (_, k, a) in flagged if k == "mac"}),
        "ips": len({a for (_, k, a) in flagged if k == "ip"}),
        "errors": errors,
    }


# Final unknowns: the deadline fell between two samples, the robot moved again
# before the leaf was seen, or collection had a gap.
_UNKNOWN_OUTCOMES = ("deadline_between_samples", "superseded_unobserved", "observation_gap")


class _InstallTracker:
    """Feed moves and FRR MAC samples to experiment_results.Assessment, live.

    Assessment is the same classifier the experiment harness uses: the first
    correct sample gives an upper bound, an earlier wrong one a lower bound, so a
    deadline crossed between samples stays unknown instead of being guessed.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.moves = 0
        # Slowest robot convergence seen this run, in seconds; it only goes up.
        self.max_convergence = None
        self.assessment = Assessment({
            "run_id": "live",
            "observers": _mobile_leaves(),
            "vteps": {leaf: LEAVES[leaf]["lo"] for leaf in _mobile_leaves()},
            "experiment": {"deadline": INSTALL_DEADLINE_SECONDS},
        }, stimulus_phase="attached")  # clock starts once the port is on the new leaf

    def _ingest(self, record):
        now = time.monotonic()
        record.setdefault("monotonic", now)
        record.setdefault("elapsed", now - _graph_started)
        with self.lock:
            self.assessment.ingest(record)

    def move_callback(self, moves):
        "observe_factory for move_hosts_to_random_leaf: one move_id per batch."
        with self.lock:
            self.moves += 1
            move_id = self.moves

        def observe(host, phase, detail=None):
            old_leaf, new_leaf = moves[host]
            self._ingest({"kind": "move", "move_id": move_id, "host": host, "phase": phase,
                          "old_leaf": old_leaf, "new_leaf": new_leaf, "detail": detail})
        return observe

    def sample(self, tgen):
        "Query each mobile leaf's MAC table once and record it for moving hosts."
        with self.lock:
            hosts = list(self.assessment.current)
        if not hosts:
            return
        for leaf in _mobile_leaves():
            started = time.monotonic() - _graph_started
            try:
                output = tgen.gears[leaf].vtysh_cmd(
                    "show evpn mac vni {} json".format(MOBILE_L2VNI), isjson=True
                )
            except Exception:  # pylint: disable=broad-except
                continue  # no sample: the pair stays unknown, never assumed correct
            macs = output.get("macs", output)
            for host in hosts:
                entry = macs.get(HOST_MACS.get(host), {})
                state = dict(entry, availability="available" if entry else "missing")
                self._ingest({"kind": "state", "source": "mac", "observer": leaf, "host": host,
                              "sample_started_elapsed": started, "state": state})

    def counts(self):
        """Robot/move convergence so far, in total and per move.

        A robot's move has converged within the deadline when every mobile leaf
        shows it at its new leaf within the deadline. It is late if any leaf was
        late, unknown if no leaf was late but one is unknown once all are
        settled, and pending otherwise.
        """
        with self.lock:
            rows = list(self.assessment.rows())
        robots = {}
        for row in rows:
            robot = robots.setdefault((row["move_id"], row["host"]),
                                      {"t": None, "outcomes": [], "upper_ms": []})
            robot["outcomes"].append(row["outcome"])
            robot["upper_ms"].append(row["upper_ms"])
            if row["stimulus_elapsed"] is not None:
                t = round(row["stimulus_elapsed"], 1)
                robot["t"] = t if robot["t"] is None else min(robot["t"], t)

        totals = dict.fromkeys(("within_deadline", "late", "unknown", "pending"), 0)
        per_move = {}
        for (move_id, _), robot in robots.items():
            outcomes = robot["outcomes"]
            if all(u is not None for u in robot["upper_ms"]):
                # Converged once its last leaf was first seen correct (upper bound).
                seconds = max(robot["upper_ms"]) / 1000
                if self.max_convergence is None or seconds > self.max_convergence:
                    self.max_convergence = seconds
            if all(o == "within_deadline" for o in outcomes):
                result = "within_deadline"
            elif "late" in outcomes:
                result = "late"
            elif all(o == "within_deadline" or o in _UNKNOWN_OUTCOMES for o in outcomes):
                result = "unknown"
            else:
                result = "pending"
            totals[result] += 1
            move = per_move.setdefault(move_id, dict(
                move_id=move_id, t=None, total=0, **dict.fromkeys(totals, 0)))
            move[result] += 1
            move["total"] += 1
            if robot["t"] is not None:
                move["t"] = robot["t"] if move["t"] is None else min(move["t"], robot["t"])
        return dict(totals, total=len(robots), deadline=INSTALL_DEADLINE_SECONDS,
                    max_convergence=self.max_convergence,
                    # One entry per move (all robots moved together), in move order.
                    per_move=[m for _, m in sorted(per_move.items()) if m["t"] is not None])


def _route_sampler(tgen):
    "Periodically send per-leaf BGP EVPN route counts to the visualizer."
    if not _viz_post({"action": "ROUTE_SAMPLE_RESET"}):
        return

    metrics = ("macip", "evpn", "pfx_rcvd")
    _dad_flagged.clear()
    # Fixed-rate schedule: one sample per interval, however long the queries take.
    next_sample = time.monotonic() + ROUTE_SAMPLE_INTERVAL
    while not _sampler_stop.wait(max(0, next_sample - time.monotonic())):
        next_sample += ROUTE_SAMPLE_INTERVAL
        if next_sample < time.monotonic():
            # Queries took longer than the interval; skip ahead rather than burst.
            next_sample = time.monotonic() + ROUTE_SAMPLE_INTERVAL
        if _moves_started is None:
            continue  # charts start at the first move
        elapsed = round(time.monotonic() - _graph_started, 1)
        sample = {m: {"total": 0, "per_router": {}} for m in metrics}
        for leaf in LEAVES:
            try:
                counts = _leaf_route_counts(tgen.gears[leaf])
            except Exception:  # pylint: disable=broad-except
                # Router may be starting or stopping; skip it this round.
                continue
            for m in metrics:
                sample[m]["per_router"][leaf] = counts[m]
                sample[m]["total"] += counts[m]

        event = {
                "action": "ROUTE_SAMPLE",
                "ts": time.strftime("%H:%M:%S"),
                "t": elapsed,
                "metrics": sample,
                "dad": _dad_counts(tgen),
            }
        if _rt2_counter:
            # RT-2 UPDATEs the leaves sent since the previous sample.
            event["rt2_messages"] = _rt2_counter.take()
        if _install:
            _install.sample(tgen)
            install = event["install"] = _install.counts()
            if install["total"]:
                logger.info(
                    "Convergence t=%.1fs: %d/%d robot moves converged within %gs, %d late, %d unknown, %d pending, max convergence %s",
                    elapsed, install["within_deadline"], install["total"],
                    install["deadline"], install["late"], install["unknown"], install["pending"],
                    "n/a" if install["max_convergence"] is None
                    else "<= {:.2f}s".format(install["max_convergence"]),
                )
        _viz_post(event)
        if _monitor:
            _monitor.route_sample(event)


def _cable_host(tgen, leaf, host):
    "Create a host and connect it to an access port on its leaf."
    ip = LEAVES[leaf]["hosts"][host][0]
    tgen.add_host(host, ip, "via {}".format(LEAVES[leaf]["gw"]))
    tgen.add_link(
        tgen.gears[host],
        tgen.gears[leaf],
        "eth0",
        "eth-{}".format(host),
    )


def build_topo(tgen):
    "Build the Capstone EVPN fabric."

    for spine in SPINES:
        tgen.add_router(spine)
    for leaf in LEAVES:
        tgen.add_router(leaf)

    # Full spine-leaf mesh: every leaf to every spine.
    # Use direct point-to-point links so the auto-generated switch interface
    # names do not exceed the 15-character Linux interface name limit.
    for spine in SPINES:
        for leaf in LEAVES:
            tgen.add_link(
                tgen.gears[spine],
                tgen.gears[leaf],
                "eth-{}".format(leaf),
                "eth-{}".format(spine),
            )

    # Hosts hang off their leaf access ports.
    for leaf, spec in LEAVES.items():
        for host in spec["hosts"]:
            _cable_host(tgen, leaf, host)


def _setup_leaf_dataplane(tgen, leaf, spec):
    "Create VRF, L3VNI, L2VNI, SVI and enslave access ports on a leaf."
    node = tgen.net[leaf]
    lo = spec["lo"]
    l2vni = spec["l2vni"]
    l2br = spec["l2br"]

    node.cmd_raises(
        """
ip link add {vrf} type vrf table {l3vni}
ip link set {vrf} up

ip link add {l3br} type bridge stp_state 0
ip link set {l3br} master {vrf}
ip link set {l3br} up
ip link add vni{l3vni} type vxlan id {l3vni} dstport 4789 local {lo} nolearning
ip link set vni{l3vni} master {l3br}
ip link set vni{l3vni} up

ip link add {l2br} type bridge stp_state 0
ip link set {l2br} address {mac}
ip link set {l2br} master {vrf}
ip address add {svi} dev {l2br}
ip link set {l2br} up
ip link add vni{l2vni} type vxlan id {l2vni} dstport 4789 local {lo} nolearning
ip link set vni{l2vni} master {l2br}
ip link set vni{l2vni} up
""".format(
            vrf=TENANT_VRF,
            l3vni=L3VNI,
            l3br=L3BR,
            l2vni=l2vni,
            l2br=l2br,
            lo=lo,
            svi=spec["svi"],
            mac=ANYCAST_MAC,
        )
    )

    for host in spec["hosts"]:
        node.cmd_raises(
            "ip link set eth-{host} master {l2br}; "
            "ip link set eth-{host} up".format(host=host, l2br=l2br)
        )


def _plan_added_host(leaf):
    """Allocate the next unique slot in the leaf's reserved address range."""
    spec = LEAVES[leaf]
    number = len(spec["hosts"]) + 1
    host, ip, mac = host_identity(leaf, number)
    spec["hosts"][host] = (ip, mac)
    HOST_MACS[host] = mac
    return host


def _added_hosts(leaf):
    "Return the hosts added to a leaf, oldest first."
    return list(LEAVES[leaf]["hosts"])[BUILT_IN_HOSTS[leaf] :]


def setup_module(mod):
    "Sets up the pytest environment"
    if not EXPERIMENT:
        for leaf, count in _viz_added_host_counts().items():
            for _ in range(count):
                _plan_added_host(leaf)

    global _monitor
    tgen = Topogen(build_topo, mod.__name__)
    tgen.start_topology()

    # Program the VXLAN/bridge/SVI dataplane on every leaf before FRR starts.
    for leaf, spec in LEAVES.items():
        logger.info("Programming EVPN dataplane on %s", leaf)
        _setup_leaf_dataplane(tgen, leaf, spec)

    # Fix host MAC addresses to match the diagram.
    for spec in LEAVES.values():
        for host in spec["hosts"]:
            mac = spec["hosts"][host][1]
            tgen.net[host].cmd_raises(
                "ip link set dev eth0 address {}".format(mac)
            )

    for rname, router in tgen.routers().items():
        logger.info("Loading router %s", rname)
        router.net.performance_logging = True
        # BMP and the EVPN monitor only run for CLI experiment sweeps
        # (run_experiments.py); runs from the visualizer page stay lean.
        bmp = bool(EXPERIMENT) and EXPERIMENT.profile in ('bmp', 'full')
        config_path = Path(tgen.logdir) / (rname + '-capstone.conf')
        config_path.write_text(router_config(rname, LEAVES, SPINES, bmp=bmp))
        router.load_frr_config(str(config_path), daemons=['zebra', ('bgpd', '-M bmp' if bmp else '')])

    _monitor = EvpnMonitor(tgen, LEAVES, _viz_post, VISUALIZER_URL, EXPERIMENT, SPINES) if EXPERIMENT else None
    mod.capture = None
    if EXPERIMENT and EXPERIMENT.capture:
        mod.capture = Capture(tgen, _monitor.path, list(_monitor.observers) + list(SPINES), _expected_peers())
        mod.capture.start()

    global _rt2_counter, _graph_started, _moves_started
    _graph_started = time.monotonic()
    _moves_started = None
    if ENABLE_LIVE_ROUTE_GRAPH:
        # Started before the routers so the initial RT-2 burst is counted too.
        _rt2_counter = Rt2Counter(tgen, {
            leaf: (spec["lo"], "eth-{}".format(next(iter(SPINES))))
            for leaf, spec in LEAVES.items()
        })
        _rt2_counter.start()

    tgen.start_router()

    if _viz_publish_topology():
        _viz_publish_configs(tgen)
        _viz_mobility_status("running", "Test starting")

    if _monitor:
        _monitor.start()

    global _install
    if ENABLE_LIVE_ROUTE_GRAPH:
        _install = _InstallTracker()

        _sampler_stop.clear()
        mod.route_sampler = threading.Thread(
            target=_route_sampler, args=(tgen,), daemon=True
        )
        mod.route_sampler.start()


def teardown_module(mod):
    "Teardown the pytest environment"
    global _monitor, _rt2_counter, _install
    _sampler_stop.set()
    sampler = getattr(mod, "route_sampler", None)
    if sampler:
        sampler.join(timeout=10)
    if _rt2_counter:
        _rt2_counter.stop()
        _rt2_counter = None
    _install = None
    if _monitor:
        _monitor.stop()
        directory, metadata = _monitor.path, _monitor.meta
        _monitor = None
    tgen = get_topogen()
    capture = getattr(mod, 'capture', None)
    errors = capture.stop() if capture else []
    tgen.stop_topology()
    # Decode only after the measurement and router teardown, avoiding decoder
    # CPU contention with bgpd/Zebra during the performance experiment.
    if capture:
        result = analyze_captures(directory, metadata, errors)
        output = json.loads((directory / 'results.json').read_text())
        output['capture'] = result
        (directory / 'results.json.tmp').write_text(json.dumps(output, indent=2))
        (directory / 'results.json.tmp').replace(directory / 'results.json')


def test_routers_running():
    "Verify that every FRR router process is up."
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for rname, router in tgen.routers().items():
        logger.info("Checking router %s is running", rname)
        output = router.vtysh_cmd("show version")
        assert "FRRouting" in output, "{} is not running FRR".format(rname)


def _peers_established(router, afi, expected_peers):
    "Return None when all expected peers are Established, else a message."
    output = router.vtysh_cmd("show bgp {} summary json".format(afi), isjson=True)
    peers = output.get("peers", {})
    for peer in expected_peers:
        state = peers.get(peer, {}).get("state")
        if state != "Established":
            return "{} {} peer {} state {}".format(router.name, afi, peer, state)
    return None


def _expected_peers():
    "Return dict of router -> list of expected unnumbered peer interface names."
    expected = {}
    for spine in SPINES:
        expected[spine] = ["eth-{}".format(leaf) for leaf in LEAVES]
    for leaf in LEAVES:
        expected[leaf] = ["eth-{}".format(spine) for spine in SPINES]
    return expected


def test_bgp_underlay_established():
    "Verify all eBGP (IPv4 unicast) underlay sessions reach Established."
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for rname, peers in _expected_peers().items():
        router = tgen.gears[rname]
        _, result = topotest.run_and_expect(
            lambda r=router, p=peers: _peers_established(r, "ipv4 unicast", p),
            None,
            count=90,
            wait=1,
        )
        assert result is None, "Underlay did not converge: {}".format(result)


def test_evpn_sessions_established():
    "Verify all L2VPN EVPN sessions reach Established."
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for rname, peers in _expected_peers().items():
        router = tgen.gears[rname]
        _, result = topotest.run_and_expect(
            lambda r=router, p=peers: _peers_established(r, "l2vpn evpn", p),
            None,
            count=90,
            wait=1,
        )
        assert result is None, "EVPN sessions did not converge: {}".format(result)


def test_evpn_vnis_present():
    "Verify every leaf learned its L2VNI and the L3VNI (500)."
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for leaf, spec in LEAVES.items():
        router = tgen.gears[leaf]
        wanted = {str(L3VNI), str(spec["l2vni"])}

        def _check(router=router, wanted=wanted):
            output = router.vtysh_cmd("show evpn vni json", isjson=True)
            missing = wanted - set(output.keys())
            if missing:
                return "{} missing VNIs {}".format(router.name, sorted(missing))
            return None

        _, result = topotest.run_and_expect(_check, None, count=60, wait=1)
        assert result is None, result


def _prime_host_adjacencies(tgen):
    "Generate host traffic so every leaf learns its local host MAC/IP."
    for spec in LEAVES.values():
        gw = spec["gw"]
        for host in spec["hosts"]:
            # Best effort: pinging the gateway triggers ARP so the leaf
            # learns the host adjacency and originates a Type-2 route.
            if EXPERIMENT:
                ip, mac = spec['hosts'][host]
                proc = tgen.net[host].popen([sys.executable, str(Path(CWD) / 'announce.py'), mac, ip.split('/')[0], gw])
                if proc.wait(timeout=5):
                    raise RuntimeError('Host announcement failed: ' + host)
            else:
                tgen.net[host].cmd("ping -c 2 -W 1 {}".format(gw))


def _l2vni_host_macs(l2vni):
    "Return the set of host MACs attached to leaves that use the given L2VNI."
    macs = set()
    for spec in LEAVES.values():
        if spec["l2vni"] != l2vni:
            continue
        for host in spec["hosts"]:
            macs.add(spec["hosts"][host][1])
    return macs


def _l2vni_host_ips(l2vni):
    "Return the set of host IPs (no prefix) attached to leaves for an L2VNI."
    ips = set()
    for spec in LEAVES.values():
        if spec["l2vni"] != l2vni:
            continue
        for host in spec["hosts"]:
            ips.add(spec["hosts"][host][0].split("/")[0])
    return ips


def test_evpn_type2_host_adjacencies():
    """Verify host adjacencies are learned on the leaves and exchanged as RT-2.

    Remote host MACs can only appear in a leaf's EVPN MAC table if they were
    received as EVPN Type-2 (MAC/IP) routes, so a full L2VNI 1000 MAC table
    proves both local learning and RT-2 exchange between leaf1..leaf4.
    """
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    _prime_host_adjacencies(tgen)

    l2vni = 1000
    wanted_macs = _l2vni_host_macs(l2vni)
    wanted_ips = _l2vni_host_ips(l2vni)
    leaves = [name for name, spec in LEAVES.items() if spec["l2vni"] == l2vni]

    # Every leaf in the L2VNI must know all host MACs (local + remote via RT-2).
    for leaf in leaves:
        router = tgen.gears[leaf]

        def _check_macs(router=router, wanted_macs=wanted_macs, l2vni=l2vni):
            output = router.vtysh_cmd(
                "show evpn mac vni {} json".format(l2vni), isjson=True
            )
            learned = set(output.get("macs", output).keys())
            missing = {m for m in wanted_macs if m not in learned}
            if missing:
                return "{} missing host MACs {}".format(
                    router.name, sorted(missing)
                )
            return None

        _, result = topotest.run_and_expect(_check_macs, None, count=90, wait=1)
        assert result is None, result

    # The RT-2 (MAC/IP) routes themselves must be present in the EVPN table.
    for leaf in leaves:
        router = tgen.gears[leaf]

        def _check_type2(router=router, wanted_ips=wanted_ips):
            output = router.vtysh_cmd(
                "show bgp l2vpn evpn route type macip json", isjson=True
            )
            blob = json.dumps(output)
            missing = [ip for ip in wanted_ips if ip not in blob]
            if missing:
                return "{} missing Type-2 routes for {}".format(
                    router.name, sorted(missing)
                )
            return None

        _, result = topotest.run_and_expect(_check_type2, None, count=90, wait=1)
        assert result is None, result


def test_evpn_type5_anycast_prefixes():
    """Verify each leaf's SVI anycast subnet is exchanged as EVPN RT-5.

    The connected SVI subnets are redistributed into VRF500 and advertised as
    EVPN Type-5 (IP Prefix) routes, so every leaf must see both the L2VNI 1000
    anycast subnet (45.0.0.0/24) and the leaf5 subnet (20.0.0.0/24).
    """
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    wanted_subnets = ["45.0.0.0", "20.0.0.0"]

    for leaf in LEAVES:
        router = tgen.gears[leaf]

        def _check_type5(router=router, wanted_subnets=wanted_subnets):
            output = router.vtysh_cmd(
                "show bgp l2vpn evpn route type prefix json", isjson=True
            )
            blob = json.dumps(output)
            missing = [s for s in wanted_subnets if s not in blob]
            if missing:
                return "{} missing Type-5 prefixes for {}".format(
                    router.name, sorted(missing)
                )
            return None

        _, result = topotest.run_and_expect(_check_type5, None, count=90, wait=1)
        assert result is None, result


def _vrf_has_bgp_route(router, prefix):
    "Return None if prefix is imported as a BGP route in VRF500, else a message."
    output = router.vtysh_cmd(
        "show ip route vrf {} {} json".format(TENANT_VRF, prefix), isjson=True
    )
    for entry in output.get(prefix, []):
        if entry.get("protocol") == "bgp":
            return None
    return "{} did not import {} into {}".format(router.name, prefix, TENANT_VRF)


def test_evpn_type5_routes_imported():
    """Verify remote SVI subnets (RT-5) are imported into VRF500 on other leaves.

    Each leaf must install the *other* fabric's anycast subnet into its tenant
    VRF via the L3VNI: leaf1..leaf4 import 20.0.0.0/24 (leaf5) and leaf5 imports
    45.0.0.0/24 (leaf1..leaf4).
    """
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for leaf, spec in LEAVES.items():
        remote_subnet = ("45.0.0.0/16" if EXPERIMENT else "45.0.0.0/24") if spec["l2vni"] != 1000 else "20.0.0.0/24"
        router = tgen.gears[leaf]
        _, result = topotest.run_and_expect(
            lambda r=router, p=remote_subnet: _vrf_has_bgp_route(r, p),
            None,
            count=90,
            wait=1,
        )
        assert result is None, result


def test_evpn_type2_routes_imported():
    """Verify RT-2 host adjacencies are imported as /32 routes on a remote L3VNI.

    leaf5 is in a different L2VNI (2000), so it has no L2 adjacency to the
    VNI 1000 hosts. Their reachability must therefore be imported into VRF500
    as /32 host routes through the L3VNI (symmetric IRB).
    """
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    _prime_host_adjacencies(tgen)

    leaf5 = tgen.gears[next(n for n, s in LEAVES.items() if s['l2vni'] == 2000)]
    for ip in _l2vni_host_ips(1000):
        prefix = "{}/32".format(ip)
        _, result = topotest.run_and_expect(
            lambda p=prefix: _vrf_has_bgp_route(leaf5, p),
            None,
            count=90,
            wait=1,
        )
        assert result is None, result


def _mobile_leaves():
    "Return the leaves that share the mobile hosts' L2VNI, in ring order."
    return [
        leaf for leaf, spec in LEAVES.items() if spec["l2vni"] == MOBILE_L2VNI
    ]


def _hosts_converged(tgen, placement):
    "Return None once every leaf points each host at its new leaf, else a message."
    for leaf in _mobile_leaves():
        output = tgen.gears[leaf].vtysh_cmd(
            "show evpn mac vni {} json".format(MOBILE_L2VNI), isjson=True
        )
        macs = output.get("macs", output)
        for host, home in placement.items():
            mac = HOST_MACS[host]
            entry = macs.get(mac, {})
            if leaf == home:
                if entry.get("type") != "local":
                    return "{} has not learned {} ({}) as local: {}".format(
                        leaf, host, mac, entry
                    )
            elif entry.get("remoteVtep") != LEAVES[home]["lo"]:
                return "{} does not point {} ({}) at {}: {}".format(
                    leaf, host, mac, home, entry
                )
    return None


def _hosts_reaching_controller(tgen, hosts):
    "Return None once every host can ping the Controller, else a message."
    unreachable = []

    def _ping(host):
        output = tgen.net[host].cmd("ping -c 1 -W 1 {}".format(CONTROLLER_IP))
        if " 0% packet loss" not in output:
            unreachable.append(host)

    in_parallel(_ping, hosts)
    if unreachable:
        return "{} cannot reach {}".format(sorted(unreachable), CONTROLLER_IP)
    return None


def _hosts_deleted(tgen, deleted):
    "Return None once no leaf or tenant VRF still has a deleted host, else a message."
    for leaf, spec in LEAVES.items():
        router = tgen.gears[leaf]
        output = router.vtysh_cmd(
            "show evpn mac vni {} json".format(spec["l2vni"]), isjson=True
        )
        macs = output.get("macs", output)
        routes = router.vtysh_cmd(
            "show ip route vrf {} json".format(TENANT_VRF), isjson=True
        )
        for host, (ip, mac) in deleted.items():
            if mac in macs:
                return "{} still has {} ({}): {}".format(leaf, host, mac, macs[mac])
            if "{}/32".format(ip.split("/")[0]) in routes:
                return "{} still routes to {} ({})".format(leaf, host, ip)
    return None


def _add_hosts(tgen, placement, leaf, count):
    "Add count hosts to a leaf's running dataplane and return their names."
    spec = LEAVES[leaf]
    hosts = [_plan_added_host(leaf) for _ in range(count)]
    for host in hosts:
        _cable_host(tgen, leaf, host)
    tgen.net.configure_hosts()

    for host in hosts:
        # The MAC comes first, or the bridge could learn the temporary one.
        tgen.net[host].cmd_raises(
            "ip link set dev eth0 address {}".format(spec["hosts"][host][1])
        )
        tgen.net[leaf].cmd_raises(
            "ip link set eth-{host} master {l2br}; "
            "ip link set eth-{host} up".format(host=host, l2br=spec["l2br"])
        )
        placement[host] = leaf
    return hosts


def _delete_hosts(tgen, placement, leaf, count):
    "Delete a leaf's newest added hosts and return host -> (ip, mac)."
    deleted = {}
    for host in reversed(_added_hosts(leaf)[-count:]):
        deleted[host] = LEAVES[leaf]["hosts"].pop(host)
        delete_host(tgen, host, leaf, placement.pop(host))
        _viz_post({"action": "DEL_NODE", "id": host})
    return deleted


def _sync_added_hosts(tgen, placement):
    """Add or delete hosts to match the page; return True if anything changed.

    A host is deleted by the leaf it was added on, wherever moves have taken it.
    """
    changes = {
        leaf: count - len(_added_hosts(leaf))
        for leaf, count in _viz_added_host_counts().items()
    }
    if not any(changes.values()):
        return False

    _viz_mobility_status("running", "Updating hosts")
    added, deleted = [], {}
    for leaf, change in changes.items():
        if change > 0:
            added += [(leaf, h) for h in _add_hosts(tgen, placement, leaf, change)]
        elif change < 0:
            deleted.update(_delete_hosts(tgen, placement, leaf, -change))

    in_parallel(
        lambda item: tgen.net[item[1]].cmd(
            "ping -c 2 -W 1 {}".format(LEAVES[item[0]]["gw"])
        ),
        added,
    )
    for leaf, host in added:
        _viz_publish_added_host(tgen, leaf, host)

    _, result = topotest.run_and_expect(
        lambda: _hosts_deleted(tgen, deleted), None, count=120, wait=0.25
    )
    assert result is None, result

    _, result = topotest.run_and_expect(
        lambda: _hosts_converged(tgen, placement), None, count=120, wait=0.25
    )
    assert result is None, result

    _, result = topotest.run_and_expect(
        lambda: _hosts_reaching_controller(tgen, placement), None, count=30, wait=1
    )
    assert result is None, result
    logger.info("Added %d hosts, deleted %d", len(added), len(deleted))
    return True


def _mark_first_move():
    """Make the first move's start time 0 on every chart, and start counting there.

    RT-2 messages counted before it (the startup burst) are dropped, and the page
    is told to clear its charts.
    """
    global _graph_started, _moves_started
    if _moves_started is not None:
        return
    if _rt2_counter:
        _rt2_counter.take()
    _graph_started = _moves_started = time.monotonic()
    _viz_post({"action": "ROUTE_SAMPLE_RESET"})


def _start_move(tgen, placement, hosts):
    "Move selected hosts to random leaves without waiting for EVPN to converge."
    _mark_first_move()
    moves = move_hosts_to_random_leaf(
        tgen, placement, hosts, _mobile_leaves(), MOBILE_L2BR, MOBILE_GW,
        observe_factory=_monitor.move_callback if _monitor else
        _install.move_callback if _install else None,
    )
    logger.info("Random host moves: %s", moves)
    _viz_publish_moves(moves)
    return moves


def _wait_converged(tgen, placement):
    "Wait until EVPN reflects placement and every host reaches the Controller."
    _, result = topotest.run_and_expect(
        lambda: _hosts_converged(tgen, placement), None, count=120, wait=0.25
    )
    assert result is None, result
    _, result = topotest.run_and_expect(
        lambda: _hosts_reaching_controller(tgen, placement), None, count=30, wait=1
    )
    assert result is None, result


def _run_move(tgen, placement, hosts):
    "Move selected hosts to random leaves and return the seconds EVPN took to converge."
    started = time.monotonic()
    moves = _start_move(tgen, placement, hosts)
    _wait_converged(tgen, placement)
    converged = time.monotonic() - started
    logger.info("Moved %d hosts in %.2fs", len(moves), converged)
    return converged


def _run_move_request(tgen, placement, request, deadline):
    """Run the moves in a button request and return a summary for the page.

    The interval runs from the start of one move to the start of the next, so
    moves follow a fixed schedule and never wait for EVPN to converge. If a move
    takes longer than the interval, the next one starts as soon as it finishes.
    Convergence and Controller reachability are checked once, after the last
    move. Moves stop early if the hold expires.
    """
    total = request["moves"]
    interval = request["interval"]
    hosts = select_hosts(placement, request["robots"])
    logger.info("Selected %d robots for this request: %s", len(hosts), sorted(hosts))

    first = time.monotonic()
    behind = 0
    done = 0
    for number in range(1, total + 1):
        due = first + (number - 1) * interval
        wait = due - time.monotonic()
        if wait > 0:
            _viz_mobility_status(
                "running", "Waiting {:.1f}s before move {}".format(wait, number)
            )
            time.sleep(min(wait, max(0, deadline - time.monotonic())))
        elif number > 1 and wait < -0.1:
            behind += 1
        if time.monotonic() >= deadline:
            break

        # Keep the cohort fixed; apply pending host changes between requests.
        _viz_mobility_status(
            "running", "Move {} of {} ({} robots)".format(number, total, len(hosts))
        )
        last = time.monotonic()
        _start_move(tgen, placement, hosts)
        done += 1

    if not done:
        return "Hold ended before the first move"
    _viz_mobility_status("running", "Waiting for EVPN to converge after move {}".format(done))
    _wait_converged(tgen, placement)
    converged = time.monotonic() - last

    summary = "Finished {} of {} moves of {} hosts, {:g}s apart; converged {:.2f}s after the last move".format(
        done, total, len(hosts), interval, converged
    )
    if behind:
        summary += " ({} moves started late: a move took longer than the interval)".format(behind)
    return summary


def _serve_move_requests(tgen, placement):
    "Run each button request until the hold expires; return any failures."
    failures = []
    handled_request = False
    deadline = time.monotonic() + MOBILITY_HOLD_SECONDS
    logger.info("Holding topology for %.0fs for host moves", MOBILITY_HOLD_SECONDS)
    if not MOBILITY_RUN_ONCE:
        _viz_mobility_status("ready", "Ready to move hosts")

    while time.monotonic() < deadline:
        request = None
        try:
            changed = _sync_added_hosts(tgen, placement)
            request = _viz_take_move_request()
            if request:
                handled_request = True
                summary = _run_move_request(tgen, placement, request, deadline)
        except Exception as error:  # pylint: disable=broad-except
            # Keep the topology up so the failure can be inspected.
            failures.append(str(error))
            _viz_mobility_status("failed", str(error))
        else:
            if request:
                # A run-once test still has to tear down before the next can start.
                state = "finishing" if MOBILITY_RUN_ONCE else "done"
                _viz_mobility_status(state, summary)
            elif changed:
                _viz_mobility_status("done", "Hosts updated")
        if request and MOBILITY_RUN_ONCE:
            break
        time.sleep(0.5)

    return failures, handled_request


def test_host_mobility():
    """Verify all L2VNI 1000 hosts can move to random leaves concurrently.

    Each leaf must learn its new hosts as local, the other leaves must point at
    the new VTEP through RT-2, and every host must still reach the Controller
    over the L3VNI. Button presses are served first so the page starts from the
    topology in the diagram.
    """
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    placement = {
        host: leaf for leaf in _mobile_leaves() for host in LEAVES[leaf]["hosts"]
    }

    if EXPERIMENT:
        _run_experiment(tgen, placement)
        return

    try:
        failures = []
        handled_request = False
        if MOBILITY_HOLD_SECONDS > 0:
            failures, handled_request = _serve_move_requests(tgen, placement)
        assert not failures, failures

        if not MOBILITY_RUN_ONCE and not handled_request:
            _viz_mobility_status("running", "Moving all hosts to random destination leaves")
            _run_move(tgen, placement, sorted(placement))
    finally:
        if not MOBILITY_RUN_ONCE:
            _viz_mobility_status("ended", "Test finished")


def _run_experiment(tgen, placement):
    """Measure a scheduled workload without convergence or ping gating."""
    ring = _mobile_leaves()
    hosts = {h['host']: h for h in _monitor.hosts}
    _monitor.record('experiment', phase='warmup', settings=EXPERIMENT.as_dict())
    if _monitor.collect_bmp:
        # Only the leaf VTEPs must be synced: they carry the robot routes.
        # Spines are transit and legitimately stay in BMP "syncing" state.
        required = set(_monitor.observers)
        until = time.monotonic() + 60
        while time.monotonic() < until and not required <= _monitor.bmp_ready:
            time.sleep(.2)
        if not required <= _monitor.bmp_ready:
            _monitor.record('health', source='bmp', status='gap', detail='BMP baseline not ready before workload')
    _monitor.record('experiment', phase='started', settings=EXPERIMENT.as_dict())

    def move(host, move_id, scheduled):
        old = placement[host]
        new = ring[(ring.index(old) + 1) % len(ring)]
        observe = _monitor.move_callback({host: (old, new)}, move_id, scheduled)
        observe(host, 'started')
        try:
            _move_port(tgen, host, old, new, MOBILE_L2BR)
            placement[host] = new
            observe(host, 'attached')
            observe(host, 'announcement_started')
            proc = tgen.net[host].popen([sys.executable, str(Path(CWD) / 'announce.py'), hosts[host]['mac'], hosts[host]['ip'], MOBILE_GW])
            if proc.wait(timeout=5):
                raise RuntimeError('ARP announcement failed')
            observe(host, 'announcement_finished')
        except Exception as error:
            observe(host, 'failed', str(error))
            # Preserve the run and remaining evidence instead of stopping at the
            # first generator failure. These are not control-plane failures.

    run_schedule(EXPERIMENT, placement, move, _monitor.record)
    _monitor.record('experiment', phase='recovery', seconds=EXPERIMENT.recovery)
    time.sleep(EXPERIMENT.recovery)
    _monitor.record('experiment', phase='ended')


if __name__ == "__main__":
    args = ["-s"] + sys.argv[1:]
    sys.exit(pytest.main(args))
