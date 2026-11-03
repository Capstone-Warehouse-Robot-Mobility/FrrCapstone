"""Shared mobile-host capacity and deterministic identity allocation."""
MOBILE_LEAVES = ("leaf1", "leaf2", "leaf3", "leaf4")
BUILT_IN_HOSTS_PER_LEAF = 2
MAX_HOSTS_PER_LEAF = 16
MAX_ADDED_HOSTS = MAX_HOSTS_PER_LEAF - BUILT_IN_HOSTS_PER_LEAF
MAX_MOBILE_HOSTS = len(MOBILE_LEAVES) * MAX_HOSTS_PER_LEAF


def host_identity(leaf, number):
    """Return name, IP/prefix and MAC for a host's permanent home-leaf slot."""
    if leaf not in MOBILE_LEAVES:
        raise ValueError("Not a mobile leaf: {}".format(leaf))
    if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= MAX_HOSTS_PER_LEAF:
        raise ValueError("Host number must be between 1 and {}".format(MAX_HOSTS_PER_LEAF))
    octet = 10 + MOBILE_LEAVES.index(leaf) * MAX_HOSTS_PER_LEAF + number
    return (
        "host{}{}".format(leaf[4:], number),
        "45.0.0.{}/24".format(octet),
        "02:00:00:00:00:{:02x}".format(octet),
    )


def initial_hosts(leaf):
    """Allocate the built-in hosts with the same scheme as dynamic hosts."""
    return {
        name: (ip, mac)
        for name, ip, mac in (
            host_identity(leaf, number)
            for number in range(1, BUILT_IN_HOSTS_PER_LEAF + 1)
        )
    }
