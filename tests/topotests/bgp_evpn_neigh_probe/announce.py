#!/usr/bin/env python3
# SPDX-License-Identifier: ISC
"""Send one ARP request and one IPv6 neighbor solicitation for the gateway,
like a host announcing itself once after a move.

Usage: announce.py IFNAME MAC IPV4 GATEWAY_IPV4 IPV6 GATEWAY_IPV6
"""

import socket
import sys


def send_arp(ifname, mac, sender, target):
    frame = (
        b"\xff" * 6
        + mac
        + b"\x08\x06"  # ARP
        + b"\x00\x01\x08\x00\x06\x04\x00\x01"  # Ethernet/IPv4, request
        + mac
        + socket.inet_aton(sender)
        + b"\x00" * 6
        + socket.inet_aton(target)
    )
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW) as sock:
        sock.bind((ifname, 0))
        sock.send(frame)


def send_ns(ifname, mac, source, target):
    index = socket.if_nametoindex(ifname)
    target_bytes = socket.inet_pton(socket.AF_INET6, target)
    solicited = socket.inet_ntop(
        socket.AF_INET6, bytes.fromhex("ff02" + "00" * 9 + "01ff") + target_bytes[13:]
    )
    # Type 135, code 0; the kernel fills in the ICMPv6 checksum. The source
    # link-layer address option is what a neighbor learns the host from.
    message = b"\x87\x00\x00\x00" + b"\x00" * 4 + target_bytes + b"\x01\x01" + mac
    with socket.socket(socket.AF_INET6, socket.SOCK_RAW, socket.IPPROTO_ICMPV6) as sock:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, index)
        sock.bind((source, 0, 0, index))
        sock.sendto(message, (solicited, 0, 0, index))


def main():
    ifname, mac, ipv4, gateway4, ipv6, gateway6 = sys.argv[1:7]
    mac = bytes.fromhex(mac.replace(":", ""))
    send_arp(ifname, mac, ipv4, gateway4)
    send_ns(ifname, mac, ipv6, gateway6)


if __name__ == "__main__":
    main()
