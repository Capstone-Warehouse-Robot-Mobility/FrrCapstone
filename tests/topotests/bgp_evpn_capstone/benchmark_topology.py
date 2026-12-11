"""Generate repeatable robot populations without changing checked-in configs."""
from ipaddress import IPv4Address
import os
import math


def leaves_for(settings):
    """Robot leaves leaf1..leafN, then one controller leaf per plane.

    With planes > 1 the robot leaves are split into equal consecutive groups (leaf1..leafN/P
    is plane 0, and so on) and every leaf carries a 'plane' index. Robot k belongs to plane
    (k-1) % planes and starts on a leaf of that plane. The controller host is attached to the
    first controller leaf; the other planes' controller leaves list it in 'legs' (one extra
    interface on the controller per plane). With one plane the result is unchanged apart
    from the 'plane' key."""
    planes = getattr(settings, 'planes', 1)
    per_plane = settings.leaves // planes
    leaves = {}
    for number in range(1, settings.leaves + 1):
        leaves[f'leaf{number}'] = dict(lo=f'10.0.0.{number}', l2vni=1000, l2br='br1000', svi='45.0.0.1/16',
                                       gw='45.0.0.1', hosts={}, plane=(number - 1) // per_plane)
    for plane in range(planes):
        number = settings.leaves + 1 + plane
        leaves[f'leaf{number}'] = dict(lo=f'10.0.0.{number}', l2vni=2000, l2br='br2000', svi='20.0.0.1/24',
                                       gw='20.0.0.1', hosts={}, plane=plane)
        if plane:
            leaves[f'leaf{number}']['legs'] = ['controller']
    for index in range(settings.robots):
        number = index + 1
        ip = str(IPv4Address(int(IPv4Address('45.0.1.0')) + number))
        mac = '02:00:00:' + ':'.join(f'{v:02x}' for v in number.to_bytes(3, 'big'))
        plane, slot = index % planes, index // planes
        leaves[f'leaf{plane * per_plane + slot % per_plane + 1}']['hosts'][f'robot{number}'] = (ip + '/16', mac)
    leaves[f'leaf{settings.leaves+1}']['hosts']['controller'] = ('20.0.0.51/24', '00:00:00:00:00:51')
    return leaves


def plane_count(leaves):
    """Number of planes in a leaves dict (1 when no leaf names a plane)."""
    return 1 + max((spec.get('plane', 0) for spec in leaves.values()), default=0)


def spine_plane(name, spine_count, planes):
    """spine1..spineS are split into equal consecutive groups, one per plane."""
    return (int(name.removeprefix('spine')) - 1) // max(1, spine_count // planes)


PLANE_SCENARIOS = ('plane-down', 'plane-failover')


def check_scenarios_for_planes(scenarios, planes):
    """The injected-churn scenarios assume one plane, except the plane ones, which need several."""
    if planes > 1 and set(scenarios) - set(PLANE_SCENARIOS):
        raise RuntimeError('With planes, the only injected scenarios are plane-down and plane-failover; got: '
                           + ', '.join(sorted(set(scenarios) - set(PLANE_SCENARIOS))))
    for name in PLANE_SCENARIOS:
        if planes == 1 and name in scenarios:
            raise RuntimeError(name + ' needs planes > 1')


# Shared backup spine (Experiment.backup_spine): one router cabled to every leaf of every plane.
BACKUP = 'backup'
BACKUP_LO = '10.0.0.200'


def backup_peers(name, leaves, backup):
    """The routers `name` peers with over the backup spine's links ([] without a backup)."""
    if not backup:
        return []
    if name == BACKUP:
        return list(leaves)
    return [BACKUP] if name in leaves else []


def plane_vnis(leaves):
    """Every VNI whose route target carries a plane number: each leaf's L2VNI and the L3VNI."""
    return sorted({spec['l2vni'] for spec in leaves.values()} | {500})


def plane_peers(name, leaves, spines):
    """The routers `name` is cabled to and peers with: only routers of its own plane."""
    planes = plane_count(leaves)
    if name in leaves:
        plane = leaves[name].get('plane', 0)
        return [s for s in spines if spine_plane(s, len(spines), planes) == plane]
    plane = spine_plane(name, len(spines), planes)
    return [l for l, spec in leaves.items() if spec.get('plane', 0) == plane]


def neighbor_stale_seconds(settings):
    """Keep idle robots' neighbors for the whole run, plus setup and teardown.

    Once the host-wide neighbor table reaches gc_thresh1, Linux removes entries
    unused for gc_stale_time, and Zebra then withdraws their MAC+IP routes.
    Capped so that the kernel's conversion to jiffies cannot overflow.
    """
    return min(2000000, math.ceil(settings.cycles * settings.interval + settings.recovery) + 3600)


def park_port_up_commands(port):
    """First step of parking an access port: bring it up unable to learn or flood.

    A port must be up to be disabled, but the kernel enables it in a deferred link
    event. Disabling it before that event lets the event return it to forwarding,
    so wait for ports_not_enabled to be empty, then run park_port_disable_commands.
    Without flooding, the waiting ports cannot form a loop between leaves.
    """
    # iproute2 5.15 has no broadcast flood option, so that flag is set through sysfs.
    return [f'bridge link set dev {port} learning off flood off mcast_flood off',
            f'echo 0 > /sys/class/net/{port}/brport/broadcast_flood',
            f'ip link set dev {port} up']


def park_port_disable_commands(port):
    """Final step of parking an access port, once the kernel has enabled it.

    Never use `ip link ... type bridge_slave` on a parked port: it silently returns
    a disabled port to forwarding, connecting the robot to several leaves and
    creating a broadcast loop through the fabric.
    """
    return [f'bridge link set dev {port} learning on flood on mcast_flood on',
            f'echo 1 > /sys/class/net/{port}/brport/broadcast_flood',
            f'bridge link set dev {port} state 0']


def ports_not_enabled(links, ports):
    """Return the ports the kernel has not finished enabling (`bridge -d -j link show`)."""
    state = {link.get('ifname'): link.get('state') for link in links}
    return [port for port in ports if state.get(port) != 'forwarding']


def isolation_errors(links, homes, leaf):
    """Compare `bridge -d -j link show` with where each robot should be attached.

    The kernel can return a disabled port to forwarding (carrier or link recovery,
    bridge restart, `ip link` slave changes), so this reads the actual state.
    """
    ports = {link.get('ifname'): link for link in links}
    errors = []
    for host, home in homes.items():
        port = 'eth-' + host
        link = ports.get(port)
        expected = 'forwarding' if home == leaf else 'disabled'
        if link is None:
            errors.append(f'{leaf}/{port} is not a bridge port')
        elif link.get('state') != expected:
            errors.append(f"{leaf}/{port} is {link.get('state')}, expected {expected}")
        elif not link.get('learning'):
            errors.append(f'{leaf}/{port} has learning off')
    return errors


MIRROR_BUFFER_BYTES = 64 * 1024 * 1024


def backup_router_config(leaves):
    """The shared backup spine. Underlay: peers with every leaf, but sends every route with its AS
    prepended twice, so a leaf uses it only when its own plane's spines are gone. EVPN: activated,
    but leaves send it nothing (EVPN-NONE, see router_config) until the controller switches a
    plane's leaves to EVPN-LOCAL. It then sends each leaf only routes with that leaf's plane's
    route targets, so even an active backup keeps the planes apart."""
    planes = plane_count(leaves)
    lines = ['frr defaults datacenter', f'hostname {BACKUP}', 'log timestamp precision 6',
             'no log commands', 'interface lo', f' ip address {BACKUP_LO}/32', '!',
             'router bgp 65000', f' bgp router-id {BACKUP_LO}', ' no bgp default ipv4-unicast']
    for p in range(planes):
        lines += [f' neighbor plane{p + 1} peer-group', f' neighbor plane{p + 1} remote-as external',
                  f' neighbor plane{p + 1} capability extended-nexthop']
    lines += [f' neighbor eth-{leaf} interface peer-group plane{spec.get("plane", 0) + 1}'
              for leaf, spec in leaves.items()]
    lines += [' address-family ipv4 unicast']
    for p in range(planes):
        lines += [f'  neighbor plane{p + 1} activate', f'  neighbor plane{p + 1} route-map UNDERLAY-STANDBY out']
    lines += [' exit-address-family', ' address-family l2vpn evpn']
    for p in range(planes):
        lines += [f'  neighbor plane{p + 1} activate', f'  neighbor plane{p + 1} route-map PLANE{p + 1}-EVPN out']
    lines += [' exit-address-family', '!', 'route-map UNDERLAY-STANDBY permit 10',
              ' set as-path prepend 65000 65000', 'exit']
    for p in range(planes):
        lines += [f'bgp extcommunity-list standard PLANE{p + 1} permit rt {vni}:{p + 1}' for vni in plane_vnis(leaves)]
        lines += [f'route-map PLANE{p + 1}-EVPN permit 10', f' match extcommunity PLANE{p + 1}', 'exit']
    return '\n'.join(lines) + '\n'


# A leaf's outbound EVPN policy toward the backup spine: nothing while its plane's spines are up,
# its own routes (empty AS path) while the backup stands in. Routes it learned from other leaves
# would only be dropped by the backup (its own AS is in their path), so they are never sent.
STANDBY_OFF, STANDBY_ON = 'EVPN-NONE', 'EVPN-LOCAL'


def router_config(name, leaves, spines, bmp=False, mirror=False, backup=False):
    if name == BACKUP:
        return backup_router_config(leaves)
    leaf = name in leaves
    lo = leaves[name]['lo'] if leaf else spines[name]
    asn = 65010 + int(name[4:]) if leaf else 65000
    lines = ['frr defaults datacenter', f'hostname {name}', 'log timestamp precision 6',
             'no log commands', 'interface lo', f' ip address {lo}/32', '!']
    if leaf and os.environ.get('CAPSTONE_EVPN_DEBUG') == '1':
        # Diagnostic runs only: zebra's EVPN MAC/neighbor decisions and the
        # bgpd-zebra exchange. Logging adds load, so keep it off for measurements.
        # An absolute path: some builds cannot open the relative log file topotests passes.
        lines = lines[:4] + [f'log file /tmp/frr-debug-{name}.log debugging',
                             'debug zebra vxlan', 'debug zebra kernel', 'debug bgp zebra'] + lines[4:]
    if leaf:
        lines += ['vrf VRF500', ' vni 500', 'exit-vrf']
    lines += [f'router bgp {asn}', f' bgp router-id {lo}', ' no bgp default ipv4-unicast',
              ' neighbor fabric peer-group', ' neighbor fabric remote-as external',
              ' neighbor fabric capability extended-nexthop']
    lines += [f' neighbor eth-{peer} interface peer-group fabric' for peer in plane_peers(name, leaves, spines)]
    standby = leaf and backup
    if standby:
        lines += [' neighbor standby peer-group', ' neighbor standby remote-as external',
                  ' neighbor standby capability extended-nexthop', f' neighbor eth-{BACKUP} interface peer-group standby']
    # One plane: the original route targets. Several planes: each plane gets its own, so a
    # route that ever leaked into another plane would still not be imported there.
    planes = plane_count(leaves)
    tag = (lambda vni: f'{vni}:{vni}') if planes == 1 else (
        lambda vni: f'{vni}:{(leaves[name] if leaf else {}).get("plane", 0) + 1}')
    if bmp:
        lines += [' bmp targets capstone', '  bmp listener 127.0.0.1 port 11019',
                  '  bmp monitor l2vpn evpn loc-rib'] + (['  bmp mirror'] if mirror else []) + [' exit']
        if mirror:
            # FRR's default is unbounded; a stalled collector would then grow bgpd's
            # memory. Past the limit FRR drops old copies and reports the loss.
            lines.append(f' bmp mirror buffer-limit {MIRROR_BUFFER_BYTES}')
    lines += [' address-family ipv4 unicast', f'  network {lo}/32', '  neighbor fabric activate']
    lines += ['  neighbor standby activate'] if standby else []
    lines += [' exit-address-family', ' address-family l2vpn evpn', '  neighbor fabric activate']
    lines += ['  neighbor standby activate', f'  neighbor standby route-map {STANDBY_OFF} out'] if standby else []
    if leaf:
        vni = leaves[name]['l2vni']
        lines += ['  advertise-all-vni', f'  vni {vni}', f'   rd {lo}:{vni}',
                  f'   route-target import {tag(vni)}', f'   route-target export {tag(vni)}', '  exit-vni']
        freeze = os.environ.get('CAPSTONE_DAD_FREEZE')
        if os.environ.get('CAPSTONE_DAD_OFF') == '1':
            # Duplicate-address detection off entirely (FRR enables it by default: 5 moves in 180 s).
            lines += ['  no dup-addr-detection']
        elif freeze:
            # After advertise-all-vni, which these commands require.
            # Duplicate-address detection with freeze: a flagged MAC/IP is held for
            # this many seconds ('permanent' holds it until cleared by hand).
            lines += ['  dup-addr-detection max-moves {} time {}'.format(
                          os.environ.get('CAPSTONE_DAD_MOVES', '5'), os.environ.get('CAPSTONE_DAD_TIME', '180')),
                      '  dup-addr-detection freeze ' + freeze]
    lines += [' exit-address-family', '!']
    if leaf:
        lines += [f'router bgp {asn} vrf VRF500', f' bgp router-id {lo}',
                  ' address-family ipv4 unicast', '  redistribute connected', ' exit-address-family',
                  ' address-family l2vpn evpn', f'  rd {lo}:500', f'  route-target import {tag(500)}',
                  f'  route-target export {tag(500)}', '  advertise ipv4 unicast', ' exit-address-family', '!']
    if standby:
        lines += ['bgp as-path access-list LOCAL seq 5 permit ^$', f'route-map {STANDBY_OFF} deny 10', 'exit',
                  f'route-map {STANDBY_ON} permit 10', ' match as-path LOCAL', 'exit']
    return '\n'.join(lines) + '\n'


def mobile_homes(leaves):
    """Original attachment for each robot sharing the mobile L2VNI."""
    return {host: leaf for leaf, spec in leaves.items() if spec['l2vni'] == 1000
            for host in spec['hosts']}
