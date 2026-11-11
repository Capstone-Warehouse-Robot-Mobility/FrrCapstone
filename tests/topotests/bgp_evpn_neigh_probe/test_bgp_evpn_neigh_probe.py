#!/usr/bin/env python
# SPDX-License-Identifier: ISC

"""
Verify that a host which moves silently between VTEPs and announces itself
once still has its IPv4 and IPv6 addresses learned and advertised by the new
VTEP (FRR issue #14156).

Before a move, the new VTEP holds the host's IPs as remote neighbors installed
with NUD_NOARP, so the kernel ignores the host's ARP and neighbor solicitation
when they arrive. Those packets are what make the new VTEP learn the host's
MAC, so the old VTEP's MAC-IP withdrawal always arrives after them. When zebra
handles the withdrawal it must probe the host instead of deleting the entry;
otherwise the IPs are never learned again while the host stays silent.

    host1 (hbr: host1-eth0 to leaf1, host1-eth1 to leaf2)
      |                 |
    leaf1 --------- leaf2      iBGP L2VPN EVPN, L2VNI 101

The host's own bridge moves it without a link-down: disabling the bridge port
towards the old leaf keeps that leaf's FDB entry, as in a silent roam.

The tests run in order and share state. Duplicate address detection is set to
4 moves in 300 s: moves 1 to 3 must not be flagged and move 4 must be.
"""

import json
import os
import sys

import pytest

CWD = os.path.dirname(os.path.realpath(__file__))
sys.path.append(os.path.join(CWD, "../"))

# pylint: disable=C0413
from lib import topotest
from lib.topogen import Topogen, get_topogen

pytestmark = [pytest.mark.bgpd, pytest.mark.evpn]

VNI = 101
GATEWAY_MAC = "00:00:5e:00:01:01"
GATEWAY = {4: "10.10.1.1", 6: "2001:db8:1::1"}
HOST = {4: "10.10.1.10", 6: "2001:db8:1::10"}
HOST_MAC = "02:00:00:00:00:10"
VTEPS = {"leaf1": "10.0.12.1", "leaf2": "10.0.12.2"}
PORTS = {"leaf1": "host1-eth0", "leaf2": "host1-eth1"}


def build_topo(tgen):
    tgen.add_router("leaf1")
    tgen.add_router("leaf2")
    tgen.add_host("host1", HOST[4] + "/24", "via " + GATEWAY[4])

    tgen.add_link(tgen.gears["host1"], tgen.gears["leaf1"])  # host1-eth0, leaf1-eth0
    tgen.add_link(tgen.gears["host1"], tgen.gears["leaf2"])  # host1-eth1, leaf2-eth0
    tgen.add_link(tgen.gears["leaf1"], tgen.gears["leaf2"])  # leaf1-eth1, leaf2-eth1


def setup_module(mod):
    tgen = Topogen(build_topo, mod.__name__)
    tgen.start_topology()

    for name, vtep in VTEPS.items():
        leaf = tgen.gears[name]
        # Both leaves share the anycast gateway, as in a distributed EVPN fabric.
        leaf.cmd_raises(f"ip link add name br{VNI} type bridge stp_state 0")
        leaf.cmd_raises(f"ip link set dev br{VNI} address {GATEWAY_MAC}")
        leaf.cmd_raises(f"ip addr add {GATEWAY[4]}/24 dev br{VNI}")
        leaf.cmd_raises(f"ip -6 addr add {GATEWAY[6]}/64 dev br{VNI} nodad")
        leaf.cmd_raises(
            f"ip link add vxlan{VNI} type vxlan id {VNI} dstport 4789 "
            f"local {vtep} nolearning"
        )
        leaf.cmd_raises(f"ip link set dev vxlan{VNI} master br{VNI}")
        leaf.cmd_raises(f"ip link set dev {name}-eth0 master br{VNI}")
        for dev in (f"br{VNI}", f"vxlan{VNI}", f"{name}-eth0"):
            leaf.cmd_raises(f"ip link set dev {dev} up")

    host = tgen.gears["host1"]
    host.cmd_raises("ip addr flush dev host1-eth0")
    host.cmd_raises("ip link add name hbr type bridge stp_state 0")
    host.cmd_raises(f"ip link set dev hbr address {HOST_MAC}")
    # Keep the host silent apart from the announcements the tests send.
    for setting in ("accept_dad=0", "router_solicitations=0"):
        host.cmd_raises(f"sysctl -w net.ipv6.conf.hbr.{setting}")
    for port in PORTS.values():
        host.cmd_raises(f"ip link set dev {port} master hbr")
        host.cmd_raises(f"ip link set dev {port} up")
    host.cmd_raises("ip link set dev hbr up")
    host.cmd_raises(f"ip addr add {HOST[4]}/24 dev hbr")
    host.cmd_raises(f"ip -6 addr add {HOST[6]}/64 dev hbr nodad")
    # Only one path may forward, or broadcasts would loop through the fabric.
    set_port_state(host, PORTS["leaf2"], "disabled")

    for name in VTEPS:
        tgen.gears[name].load_frr_config()
    tgen.start_router()


def teardown_module(mod):
    tgen = get_topogen()
    tgen.stop_topology()


def set_port_state(host, port, state):
    # The kernel can return a port to forwarding when its link changes, so
    # read the state back instead of trusting the command.
    value = {"disabled": 0, "forwarding": 3}[state]
    host.cmd_raises(f"bridge link set dev {port} state {value}")
    ports = json.loads(host.cmd_raises(f"bridge -j link show dev {port}"))
    assert ports and ports[0].get("state") == state, (
        f"{port} is {ports[0].get('state') if ports else 'missing'}, expected {state}"
    )


def move_host(host, new_leaf):
    "Break before make, without a link-down on either leaf."
    old_leaf = "leaf1" if new_leaf == "leaf2" else "leaf2"
    set_port_state(host, PORTS[old_leaf], "disabled")
    set_port_state(host, PORTS[new_leaf], "forwarding")


def announce(host):
    "Exactly one ARP request and one neighbor solicitation, for the gateway."
    host.cmd_raises(
        f"python3 {CWD}/announce.py hbr {HOST_MAC} "
        f"{HOST[4]} {GATEWAY[4]} {HOST[6]} {GATEWAY[6]}"
    )


def neighbor(router, family):
    return json.loads(
        router.vtysh_cmd(f"show evpn arp-cache vni {VNI} ip {HOST[family]} json")
    )


def expect_neighbors(router, expected, count=20, wait=0.5):
    "Wait until both of the host's IPs match `expected`; return failures."

    def _check():
        return {
            family: diff
            for family in (4, 6)
            if (diff := topotest.json_cmp(neighbor(router, family), expected))
        } or None

    _, result = topotest.run_and_expect(_check, None, count=count, wait=wait)
    return result


def learned_on(leaf, other):
    "Both IPs local and active on `leaf`, and received from it by `other`."
    result = expect_neighbors(leaf, {"type": "local", "state": "active"})
    if result:
        return f"{leaf.name} did not learn the host's IPs: {result}"
    result = expect_neighbors(other, {"type": "remote", "remoteVtep": VTEPS[leaf.name]})
    if result:
        return f"{other.name} did not receive the host's MAC-IP routes: {result}"
    return None


def gears(tgen):
    return (tgen.gears[n] for n in ("host1", "leaf1", "leaf2"))


def test_bgp_evpn_session_established():
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for name in VTEPS:
        peer = VTEPS["leaf2" if name == "leaf1" else "leaf1"]

        def _check(router=tgen.gears[name], peer=peer):
            output = router.vtysh_cmd(f"show bgp neighbor {peer} json", isjson=True)
            return topotest.json_cmp(output, {peer: {"bgpState": "Established"}})

        _, result = topotest.run_and_expect(_check, None, count=60, wait=1)
        assert result is None, f"{name}: EVPN session to {peer} is not up"


def test_host_learned_on_leaf1():
    "leaf1 learns the host; leaf2 installs its IPs as remote NOARP neighbors"
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    host, leaf1, leaf2 = gears(tgen)

    def _check():
        announce(host)
        return expect_neighbors(leaf1, {"type": "local"}, count=1)

    _, result = topotest.run_and_expect(_check, None, count=30, wait=1)
    assert result is None, f"leaf1 did not learn the host's IPs: {result}"

    result = expect_neighbors(leaf2, {"type": "remote", "remoteVtep": VTEPS["leaf1"]})
    assert result is None, f"leaf2 did not install the host's IPs as remote: {result}"

    for family in (4, 6):
        kernel = leaf2.cmd_raises(f"ip -{family} neigh show {HOST[family]} dev br{VNI}")
        assert "NOARP" in kernel, f"leaf2 kernel entry is not NOARP: {kernel!r}"


def test_silent_move_with_single_announcement():
    "Move 1: after a silent move and one ARP/NS, leaf2 learns and advertises"
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    host, leaf1, leaf2 = gears(tgen)
    move_host(host, "leaf2")
    # leaf2 ignores these (NOARP entries) but learns the MAC from them, which
    # makes leaf1 withdraw its MAC-IP routes. The host then stays silent, so
    # only zebra's probe on that withdrawal can get the IPs learned.
    announce(host)

    result = learned_on(leaf2, leaf1)
    assert result is None, f"{result} after a single announcement (FRR #14156)"


def test_move_back_with_single_announcement():
    "Move 2: the same works on the way back to leaf1"
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    host, leaf1, leaf2 = gears(tgen)
    move_host(host, "leaf1")
    announce(host)

    result = learned_on(leaf1, leaf2)
    assert result is None, f"{result} after moving back (FRR #14156)"


def test_no_duplicate_after_two_moves():
    "Two moves stay below the detection limit, so nothing is flagged"
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for leaf in (tgen.gears["leaf1"], tgen.gears["leaf2"]):
        for kind in ("mac", "arp-cache"):
            output = leaf.vtysh_cmd(f"show evpn {kind} vni {VNI} duplicate")
            for value in (HOST_MAC, HOST[4], HOST[6]):
                assert value not in output, (
                    f"{leaf.name} flagged {value} as duplicate:\n{output}"
                )


def test_unanswered_probe_advertises_nothing():
    "Move 3: if the host does not answer the probe, no IP is advertised"
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    host, leaf1, leaf2 = gears(tgen)
    # The host still sends its own announcement, but ignores every ARP
    # request and neighbor solicitation it receives, including the probes.
    host.cmd_raises("sysctl -w net.ipv4.conf.all.arp_ignore=8")
    host.cmd_raises(
        "ip6tables -A INPUT -p icmpv6 --icmpv6-type neighbour-solicitation -j DROP"
    )
    try:
        move_host(host, "leaf2")
        announce(host)

        # The probes fail after a few retransmits.
        def _probes_failed():
            for family in (4, 6):
                kernel = leaf2.cmd_raises(
                    f"ip -{family} neigh show {HOST[family]} dev br{VNI}"
                )
                if kernel.strip() and "FAILED" not in kernel:
                    return kernel
            return None

        _, result = topotest.run_and_expect(_probes_failed, None, count=20, wait=0.5)
        assert result is None, f"leaf2 probe did not fail: {result!r}"

        for family in (4, 6):
            assert neighbor(leaf2, family) == {}, (
                f"leaf2 kept a neighbor for {HOST[family]} without an answer: "
                f"{neighbor(leaf2, family)}"
            )
            remote = neighbor(leaf1, family)
            assert remote.get("remoteVtep") != VTEPS["leaf2"], (
                f"leaf1 received a route for {HOST[family]} the host never confirmed"
            )
    finally:
        host.cmd_raises("sysctl -w net.ipv4.conf.all.arp_ignore=0")
        host.cmd_raises(
            "ip6tables -D INPUT -p icmpv6 --icmpv6-type neighbour-solicitation -j DROP"
        )

    # Nothing is left to block learning: the host's next announcement is used.
    announce(host)
    result = learned_on(leaf2, leaf1)
    assert result is None, f"{result} once the host answered again"


def test_duplicate_detection_still_flags_fourth_move():
    "Move 4 reaches the detection limit, and the MAC is flagged as before"
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    host, leaf1, leaf2 = gears(tgen)
    move_host(host, "leaf1")
    announce(host)

    def _flagged():
        for leaf in (leaf1, leaf2):
            if HOST_MAC in leaf.vtysh_cmd(f"show evpn mac vni {VNI} duplicate"):
                return True
        return False

    _, result = topotest.run_and_expect(_flagged, True, count=20, wait=0.5)
    assert result, "Neither leaf flagged the MAC after 4 moves in 300 s"


if __name__ == "__main__":
    args = ["-s"] + sys.argv[1:]
    sys.exit(pytest.main(args))
