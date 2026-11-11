#!/usr/bin/env python
# SPDX-License-Identifier: ISC

"""
Verify that the moved-host probe for FRR issue #14156 leaves multihomed hosts
to the existing handling.

host1 starts single-homed on leaf3, then moves silently onto an Ethernet
segment shared by leaf1 and leaf2 and announces itself once. leaf1 and leaf2
hold the host's IPs as remote NOARP neighbors from leaf3, so leaf3's MAC-IP
withdrawal reaches them while the host's MAC is local on the segment. That is
the case zebra_evpn_neigh_probe_moved_host() skips (mac->es is set), so no
probe may be sent. The resulting IP state is logged for comparison.

                    spine1
               /      |       \\
           leaf1    leaf2    leaf3          eBGP, L2VNI 1000
              \\     /          |
            hostbond1 (ES 1)    |
                \\  /            |
     host1:    bond0 ---- hbr ---- host1-eth2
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
from lib.topolog import logger

pytestmark = [pytest.mark.bgpd, pytest.mark.evpn]

VLAN = 1000
GATEWAY_MAC = "00:00:5e:00:01:01"
GATEWAY = {4: "45.0.0.1", 6: "2001:db8:45::1"}
HOST = {4: "45.0.0.10", 6: "2001:db8:45::10"}
HOST_MAC = "02:00:00:00:00:10"
ES_SYS_MAC = "44:38:39:ff:ff:01"
ESI = "03:44:38:39:ff:ff:01:00:00:01"
VTEPS = {"leaf1": "10.0.0.1", "leaf2": "10.0.0.2", "leaf3": "10.0.0.3"}
ES_LEAVES = ("leaf1", "leaf2")
PROBE_LOG = "probing the host instead"


def build_topo(tgen):
    tgen.add_router("spine1")
    for name in VTEPS:
        tgen.add_router(name)
    tgen.add_host("host1", HOST[4] + "/24", "via " + GATEWAY[4])

    for name in VTEPS:  # spine1-ethN, leafN-eth0
        tgen.add_link(tgen.gears["spine1"], tgen.gears[name])
    for name in VTEPS:  # host1-eth0..2, leafN-eth1
        tgen.add_link(tgen.gears["host1"], tgen.gears[name])


def config_bond(node, bond, members, system_mac=None):
    node.cmd_raises(
        f"ip link add dev {bond} type bond mode 802.3ad lacp_rate 1 miimon 100 min_links 1"
    )
    if system_mac:
        node.cmd_raises(f"ip link set dev {bond} type bond ad_actor_system {system_mac}")
    for member in members:
        node.cmd_raises(f"ip link set dev {member} down")
        node.cmd_raises(f"ip link set dev {member} master {bond}")
        node.cmd_raises(f"ip link set dev {member} up")
    node.cmd_raises(f"ip link set dev {bond} up")


def add_bridge_port(node, port):
    node.cmd_raises(f"ip link set dev {port} master bridge")
    node.cmd_raises(f"bridge vlan del vid 1 dev {port}")
    node.cmd_raises(f"bridge vlan add vid {VLAN} dev {port} pvid untagged")
    node.cmd_raises(f"ip link set dev {port} up")


def config_leaf(leaf, name):
    leaf.cmd_raises("ip link add dev bridge type bridge stp_state 0 vlan_filtering 1")
    leaf.cmd_raises("ip link set dev bridge type bridge mcast_snooping 0")
    leaf.cmd_raises("ip link set dev bridge up")
    leaf.cmd_raises(f"bridge vlan add vid {VLAN} dev bridge self")

    leaf.cmd_raises(
        f"ip link add dev vx-{VLAN} type vxlan id {VLAN} dstport 4789 "
        f"local {VTEPS[name]} nolearning"
    )
    add_bridge_port(leaf, f"vx-{VLAN}")
    leaf.cmd_raises(f"bridge link set dev vx-{VLAN} learning off")

    if name in ES_LEAVES:
        config_bond(leaf, "hostbond1", [f"{name}-eth1"], ES_SYS_MAC)
        add_bridge_port(leaf, "hostbond1")
    else:
        add_bridge_port(leaf, f"{name}-eth1")

    # Anycast gateway, the same on every leaf.
    leaf.cmd_raises(f"ip link add link bridge name vlan{VLAN} type vlan id {VLAN}")
    leaf.cmd_raises(f"ip link set dev vlan{VLAN} address {GATEWAY_MAC}")
    leaf.cmd_raises(f"ip addr add {GATEWAY[4]}/24 dev vlan{VLAN}")
    leaf.cmd_raises(f"ip -6 addr add {GATEWAY[6]}/64 dev vlan{VLAN} nodad")
    leaf.cmd_raises(f"ip link set dev vlan{VLAN} up")


def config_host(host):
    host.cmd_raises("ip addr flush dev host1-eth0")
    config_bond(host, "bond0", ["host1-eth0", "host1-eth1"])
    host.cmd_raises("ip link add name hbr type bridge stp_state 0")
    host.cmd_raises(f"ip link set dev hbr address {HOST_MAC}")
    for setting in ("accept_dad=0", "router_solicitations=0"):
        host.cmd_raises(f"sysctl -w net.ipv6.conf.hbr.{setting}")
    for port in ("bond0", "host1-eth2"):
        host.cmd_raises(f"ip link set dev {port} master hbr")
        host.cmd_raises(f"ip link set dev {port} up")
    host.cmd_raises("ip link set dev hbr up")
    host.cmd_raises(f"ip addr add {HOST[4]}/24 dev hbr")
    host.cmd_raises(f"ip -6 addr add {HOST[6]}/64 dev hbr nodad")
    # Start single-homed on leaf3; only one path may forward.
    set_port_state(host, "bond0", "disabled")


def setup_module(mod):
    tgen = Topogen(build_topo, mod.__name__)
    tgen.start_topology()

    tgen.gears["spine1"].cmd_raises("sysctl -w net.ipv4.ip_forward=1")
    for name in VTEPS:
        config_leaf(tgen.gears[name], name)
    config_host(tgen.gears["host1"])

    for name in ("spine1",) + tuple(VTEPS):
        tgen.gears[name].load_frr_config(os.path.join(CWD, "mh", name + ".conf"))
    tgen.start_router()


def teardown_module(mod):
    tgen = get_topogen()
    tgen.stop_topology()


def set_port_state(host, port, state):
    value = {"disabled": 0, "forwarding": 3}[state]
    host.cmd_raises(f"bridge link set dev {port} state {value}")
    ports = json.loads(host.cmd_raises(f"bridge -j link show dev {port}"))
    assert ports and ports[0].get("state") == state, (
        f"{port} is {ports[0].get('state') if ports else 'missing'}, expected {state}"
    )


def announce(host):
    "Exactly one ARP request and one neighbor solicitation, for the gateway."
    host.cmd_raises(
        f"python3 {CWD}/announce.py hbr {HOST_MAC} "
        f"{HOST[4]} {GATEWAY[4]} {HOST[6]} {GATEWAY[6]}"
    )


def neighbor(router, family):
    return json.loads(
        router.vtysh_cmd(f"show evpn arp-cache vni {VLAN} ip {HOST[family]} json")
    )


def mac_entry(router):
    output = json.loads(router.vtysh_cmd(f"show evpn mac vni {VLAN} mac {HOST_MAC} json"))
    return output.get(HOST_MAC, {})


def zebra_log(tgen, name):
    with open(os.path.join(tgen.logdir, name, "zebra.log")) as log:
        return log.read().splitlines()


def expect(check, count=30, wait=1):
    _, result = topotest.run_and_expect(check, None, count=count, wait=wait)
    return result


def test_bgp_sessions_established():
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for n, name in enumerate(VTEPS, 1):
        peer = f"10.1.{n}.1"

        def _check(router=tgen.gears[name], peer=peer):
            output = router.vtysh_cmd(f"show bgp neighbor {peer} json", isjson=True)
            return topotest.json_cmp(output, {peer: {"bgpState": "Established"}})

        assert expect(_check, count=60) is None, f"{name}: session to spine1 is not up"


def test_es_up():
    "leaf1 and leaf2 share ES 1 and leaf3 sees both as its VTEPs"
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    def _check():
        for name in VTEPS:
            es = json.loads(tgen.gears[name].vtysh_cmd(f"show bgp l2vpn evpn es {ESI} json"))
            vteps = {v.get("vtep_ip") for v in es.get("vteps", [])}
            wanted = {VTEPS[n] for n in ES_LEAVES} - ({VTEPS[name]} if name in ES_LEAVES else set())
            if not wanted <= vteps:
                return f"{name}: ES {ESI} VTEPs {sorted(vteps)}, expected {sorted(wanted)}"
            if name in ES_LEAVES and "local" not in es.get("type", []):
                return f"{name}: ES {ESI} is not local: {es.get('type')}"
        return None

    result = expect(_check, count=90)
    assert result is None, result


def test_host_learned_on_leaf3():
    "leaf3 learns the host; the ES leaves install its IPs as remote NOARP"
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    host, leaf3 = tgen.gears["host1"], tgen.gears["leaf3"]

    def _learned():
        announce(host)
        for family in (4, 6):
            diff = topotest.json_cmp(neighbor(leaf3, family), {"type": "local"})
            if diff:
                return diff
        return None

    assert expect(_learned) is None, "leaf3 did not learn the host's IPs"

    for name in ES_LEAVES:
        leaf = tgen.gears[name]

        def _remote(leaf=leaf):
            for family in (4, 6):
                diff = topotest.json_cmp(
                    neighbor(leaf, family), {"type": "remote", "remoteVtep": VTEPS["leaf3"]}
                )
                if diff:
                    return diff
            return None

        assert expect(_remote) is None, f"{name} did not install the host's IPs as remote"
        for family in (4, 6):
            kernel = leaf.cmd_raises(f"ip -{family} neigh show {HOST[family]} dev vlan{VLAN}")
            assert "NOARP" in kernel, f"{name} kernel entry is not NOARP: {kernel!r}"


def test_move_onto_es_does_not_probe():
    "After moving onto the ES, the withdrawal is handled without a probe"
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    host, leaf3 = tgen.gears["host1"], tgen.gears["leaf3"]
    start = {name: len(zebra_log(tgen, name)) for name in ES_LEAVES}

    set_port_state(host, "host1-eth2", "disabled")
    set_port_state(host, "bond0", "forwarding")
    announce(host)

    # The move is complete once leaf3 sees the MAC behind the ES.
    def _moved():
        return topotest.json_cmp(mac_entry(leaf3), {"type": "remote", "esi": ESI})

    assert expect(_moved, count=20) is None, (
        f"leaf3 did not see the host's MAC on ES {ESI}: {mac_entry(leaf3)}"
    )

    # leaf3 withdraws its MAC-IP routes; give zebra time to handle them.
    def _withdrawn():
        for name in ES_LEAVES:
            for family in (4, 6):
                if neighbor(tgen.gears[name], family).get("remoteVtep") == VTEPS["leaf3"]:
                    return f"{name} still has {HOST[family]} from leaf3"
        return None

    assert expect(_withdrawn, count=20) is None, "leaf3's MAC-IP withdrawal was not handled"

    for name in ES_LEAVES:
        probes = [line for line in zebra_log(tgen, name)[start[name]:] if PROBE_LOG in line]
        assert not probes, f"{name} probed a host on an Ethernet segment:\n" + "\n".join(probes)

    # Not asserted: whether the ES leaves learn the IPs depends on the
    # existing multihoming handling, which this change does not touch.
    for name in VTEPS:
        leaf = tgen.gears[name]
        state = {family: neighbor(leaf, family) for family in (4, 6)}
        logger.info(
            "%s after the move: MAC %s; IPv4 %s; IPv6 %s",
            name,
            mac_entry(leaf),
            {k: state[4].get(k) for k in ("type", "state", "remoteVtep", "remoteEs")},
            {k: state[6].get(k) for k in ("type", "state", "remoteVtep", "remoteEs")},
        )


if __name__ == "__main__":
    args = ["-s"] + sys.argv[1:]
    sys.exit(pytest.main(args))
