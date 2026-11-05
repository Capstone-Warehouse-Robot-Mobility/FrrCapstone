#!/usr/bin/env python
# SPDX-License-Identifier: ISC
"""Loc-RIB EOR is per instance, including before any peer establishes."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))
from lib import topotest
from lib.topogen import Topogen, get_topogen

pytestmark = [pytest.mark.bgpd]


def build_topo(tgen):
    switch = tgen.add_switch('s1')
    for name in ('eor1', 'eor2', 'eor3'):
        switch.add_link(tgen.add_router(name))


def setup_module(mod):
    tgen = Topogen(build_topo, mod.__name__)
    tgen.start_topology()
    for number, router in enumerate(tgen.routers().values(), 1):
        config = f'''frr defaults traditional
hostname {router.name}
interface {router.name}-eth0
 ip address 192.0.2.{number}/24
router bgp {65000 + number}
 bgp router-id 192.0.2.{number}
 no bgp ebgp-requires-policy
'''
        if number == 1:
            config += ''' bmp targets test
  bmp listener 127.0.0.1 port 11019
  bmp monitor ipv4 unicast loc-rib
  bmp monitor l2vpn evpn loc-rib
 exit
'''
        else:
            config += ' neighbor 192.0.2.1 remote-as 65001\n'
        path = Path(tgen.logdir) / (router.name + '.conf')
        path.write_text(config)
        router.load_frr_config(str(path), daemons=['zebra', ('bgpd', '-M bmp')])
    tgen.start_router()


def teardown_module(mod):
    get_topogen().stop_topology()


# Run inside the exporting router's namespace. Inspect actual BMP frames so
# a readiness heuristic in a collector cannot make this regression pass.
COLLECT = r'''
import json, socket, struct, time
def receive(sock, count):
    data = b''
    while len(data) < count:
        block = sock.recv(count - len(data))
        if not block:
            raise RuntimeError('BMP connection closed')
        data += block
    return data
eors = []
with socket.create_connection(('127.0.0.1', 11019), timeout=5) as sock:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        sock.settimeout(max(.001, deadline - time.monotonic()))
        try:
            version, length, kind = struct.unpack('!BIB', receive(sock, 6))
            assert version == 3 and 6 <= length <= 1048576
            body = receive(sock, length - 6)
        except socket.timeout:
            break
        if kind != 0:
            continue
        update = body[42:]
        ipv4 = b'\xff' * 16 + bytes.fromhex('00170200000000')
        evpn = b'\xff' * 16 + bytes.fromhex('001d0200000006800f03001946')
        if update in (ipv4, evpn):
            eors.append(dict(peer_type=body[0], flags=body[1],
                             address=body[10:26].hex(),
                             family='ipv4' if update == ipv4 else 'evpn'))
print(json.dumps(eors))
'''


def collect_eors():
    tgen = get_topogen()
    assert not tgen.routers_have_failure(), tgen.errors
    process = tgen.net['eor1'].popen(
        [sys.executable, '-c', COLLECT], stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True)
    try:
        output, error = process.communicate(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode == 0, error
    return json.loads(output)


def assert_locrib_eors(records):
    locrib = [r for r in records if r['peer_type'] == 3]
    assert sorted(r['family'] for r in locrib) == ['evpn', 'ipv4'], records
    assert all(r['address'] == '00' * 16 for r in locrib), records


def test_locrib_eor_without_neighbors():
    assert_locrib_eors(collect_eors())


def test_locrib_eor_with_unestablished_neighbors():
    router = get_topogen().gears['eor1']
    for number in (2, 3):
        router.vtysh_cmd(f'''configure terminal
router bgp 65001
 neighbor 192.0.2.{number} remote-as {65000 + number}
 neighbor 192.0.2.{number} shutdown
''')
    assert_locrib_eors(collect_eors())


def test_one_locrib_eor_with_two_established_neighbors():
    router = get_topogen().gears['eor1']
    router.vtysh_cmd('''configure terminal
router bgp 65001
 no neighbor 192.0.2.2 shutdown
 no neighbor 192.0.2.3 shutdown
''')
    def established():
        neighbors = router.vtysh_cmd('show bgp neighbors json', isjson=True)
        return all(neighbors.get(f'192.0.2.{n}', {}).get('bgpState') == 'Established'
                   for n in (2, 3))
    success, result = topotest.run_and_expect(established, True, count=60, wait=.5)
    assert success, result
    assert_locrib_eors(collect_eors())


def test_pre_and_post_policy_eors_remain_per_peer():
    get_topogen().gears['eor1'].vtysh_cmd('''configure terminal
router bgp 65001
 bmp targets test
  bmp monitor ipv4 unicast pre-policy
  bmp monitor ipv4 unicast post-policy
''')
    records = collect_eors()
    assert_locrib_eors(records)
    peers = [r for r in records if r['peer_type'] == 0]
    assert len(peers) == 4, records
    assert all(r['family'] == 'ipv4' for r in peers), records
    for address in ('00' * 12 + 'c0000202', '00' * 12 + 'c0000203'):
        assert sorted(bool(r['flags'] & 64) for r in peers if r['address'] == address) == [False, True]
