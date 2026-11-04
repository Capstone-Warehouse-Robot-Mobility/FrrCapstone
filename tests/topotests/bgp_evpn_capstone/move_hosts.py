#!/usr/bin/env python
# SPDX-License-Identifier: ISC

#
# move_hosts.py
# Part of NetDEF Topology Tests
#
# Copyright (c) 2026 by the FRR Capstone Program
#

"""
move_hosts.py: Move selected hosts to random leaves, and delete added hosts.

A move carries the leaf side of the host's veth pair (eth-<host>) from the old
leaf's network namespace into the new leaf's bridge. The host keeps its MAC, IP
and eth0, so the fabric sees the same host appear behind a different VTEP.

The namespaces belong to the pytest process that built the topology, so these
functions run from test_evpn_capstone.py rather than as a standalone command.
"""

import random
from concurrent.futures import ThreadPoolExecutor


def in_parallel(func, items):
    "Run func on every item at the same time, raising the first failure."
    items = list(items)
    with ThreadPoolExecutor(max_workers=max(1, len(items))) as pool:
        list(pool.map(func, items))


def select_hosts(placement, count, rng=None):
    """Choose exactly count distinct mobile hosts for an entire request."""
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= len(placement):
        raise ValueError("Robots must be between 1 and {}".format(len(placement)))
    return (rng or random).sample(sorted(placement), count)


def plan_random_moves(placement, hosts, leaves, rng=None):
    """Choose another eligible leaf independently for each selected host."""
    rng = rng or random
    moves = {}
    for host in hosts:
        old_leaf = placement[host]
        destinations = sorted(set(leaves) - {old_leaf})
        if not destinations:
            raise ValueError("No destination leaf available for {}".format(host))
        moves[host] = (old_leaf, rng.choice(destinations))
    return moves


def _move_port(tgen, host, old_leaf, new_leaf, l2br):
    "Reattach a host's access port from old_leaf to new_leaf's bridge."
    port = "eth-{}".format(host)
    new_node = tgen.net[new_leaf]
    tgen.net[old_leaf].cmd_raises(
        "ip link set {port} netns {pid}".format(port=port, pid=new_node.pid)
    )
    new_node.cmd_raises(
        "ip link set {port} master {l2br}; "
        "ip link set {port} up".format(port=port, l2br=l2br)
    )


def _announce_host(tgen, host, gw):
    "Send host traffic so the new leaf learns the host MAC/IP and sends RT-2."
    tgen.net[host].cmd("ip neigh flush dev eth0; ping -c 2 -W 1 {}".format(gw))


def move_hosts_to_random_leaf(tgen, placement, hosts, leaves, l2br, gw, observe_factory=None):
    """Move each selected host to a random different eligible leaf.

    placement maps host name -> current leaf and is updated as ports move.
    Return a dict of host name -> (old leaf, new leaf).
    """
    moves = plan_random_moves(placement, hosts, leaves)
    observe = observe_factory(moves) if observe_factory else None

    def _move(host):
        old_leaf, new_leaf = moves[host]
        if observe:
            observe(host, "started")
        try:
            _move_port(tgen, host, old_leaf, new_leaf, l2br)
            placement[host] = new_leaf
        except Exception as error:
            if observe:
                observe(host, "failed", str(error))
            raise
        if observe:
            observe(host, "attached")

    def _announce(host):
        if observe:
            observe(host, "announcement_started")
        _announce_host(tgen, host, gw)
        if observe:
            observe(host, "announcement_finished")

    in_parallel(_move, moves)
    in_parallel(_announce, moves)
    return moves


def delete_host(tgen, host, home_leaf, leaf):
    """Delete a host from the running topology.

    home_leaf is the leaf the host was cabled to, which is where topogen and
    munet keep its link. leaf is where its access port is now.
    """
    port = "eth-{}".format(host)
    tgen.net[leaf].cmd_raises("ip link delete {}".format(port))
    del tgen.net.links["{}:eth0-{}:{}".format(host, home_leaf, port)]
    del tgen.gears[home_leaf].links[port]
    del tgen.gears[host]
    tgen.net.configured_hosts.discard(host)
    tgen.net.hosts.pop(host).delete()
