"""Live count of RT-2 advertisements and withdrawals sent by each leaf.

One tshark per leaf watches the uplink to the first spine. Packets are
reassembled and decoded with the same code as the offline capture
(bgp_capture.rt2_from_lines / bgp_decode.decode_update). Only routes the leaf
sends with its own RD are counted, so each route a leaf originates is counted
once, not again for every spine that relays it.

Counts are taken out per sample, so they are messages per sample interval.
"""
import ipaddress
import logging
import re
import subprocess
import threading

from bgp_capture import capture_point, rt2_from_lines, tshark_command

try:
    from lib.topolog import logger  # topotest log, when run inside a topotest
except ImportError:
    logger = logging.getLogger(__name__)

READY_TIMEOUT_SECONDS = 10

OPERATIONS = ('advertise', 'withdraw')


def own_rd(rd_hex, router_id):
    "True if an RD (hex) is type 1 (IPv4:number) with this router-id."
    return rd_hex[:4] == '0001' and rd_hex[4:12] == ipaddress.IPv4Address(router_id).packed.hex()


def count_originated(records, router_id, counts):
    "Add each transmitted RT-2 with this leaf's RD to counts[operation]."
    for record in records:
        if record['direction'] == 'tx' and own_rd(record['rd'], router_id):
            counts[record['operation']] += 1


class Rt2Counter:
    def __init__(self, tgen, uplinks):
        """uplinks maps leaf -> (router-id, interface to capture on)."""
        self.tgen, self.uplinks = tgen, uplinks
        self.lock = threading.Lock()
        self.counts = {}
        self.errors = {}
        self.processes = []
        self.stderr = {}
        self.stderr_readers = {}

    def start(self):
        for leaf, (router_id, interface) in self.uplinks.items():
            node = self.tgen.net[leaf]
            point = capture_point(node, [interface])
            process = node.popen(tshark_command(interface, live=True), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
            self.processes.append((leaf, process))
            self.counts[leaf] = dict.fromkeys(OPERATIONS, 0)
            self.errors[leaf] = 0
            self.stderr[leaf] = []
            ready = threading.Event()
            stderr_reader = threading.Thread(target=self._read_stderr, args=(leaf, process, ready),
                                             daemon=True)
            stderr_reader.start()
            self.stderr_readers[leaf] = stderr_reader
            threading.Thread(target=self._read, args=(leaf, router_id, point, process),
                             daemon=True).start()
            # Wait until tshark is capturing, so the first UPDATEs are not missed.
            if not ready.wait(READY_TIMEOUT_SECONDS):
                logger.warning("RT-2 counter: tshark on %s %s not capturing after %ss: %s",
                               leaf, interface, READY_TIMEOUT_SECONDS, ' '.join(self.stderr[leaf]))

    def _read_stderr(self, leaf, process, ready):
        "Keep tshark's status lines; 'Capturing on' means it is ready."
        for line in process.stderr:
            self.stderr[leaf].append(line.strip())
            if line.startswith('Capturing on'):
                ready.set()

    def _read(self, leaf, router_id, point, process):
        streams = {}
        lines = iter(process.stdout)
        while True:
            try:
                records = rt2_from_lines(lines, leaf, point, streams)
                for record in records:
                    with self.lock:
                        count_originated([record], router_id, self.counts[leaf])
                return  # tshark exited
            except ValueError:
                # One undecodable UPDATE should not stop the live count.
                with self.lock:
                    self.errors[leaf] += 1

    def take(self):
        "Return and reset the counts since the last call."
        with self.lock:
            per_router = {leaf: dict(c) for leaf, c in self.counts.items()}
            for c in self.counts.values():
                for op in OPERATIONS:
                    c[op] = 0
        totals = {op: sum(c[op] for c in per_router.values()) for op in OPERATIONS}
        return dict(totals, per_router=per_router)

    def stop(self):
        for leaf, process in self.processes:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            # Let the reader take tshark's final summary line before parsing it.
            self.stderr_readers[leaf].join(timeout=5)
            # tshark reports "N packets dropped" on exit; drops mean counts are low.
            dropped = [int(n) for n in re.findall(r'(\d+) packets? dropped', ' '.join(self.stderr[leaf]))]
            if any(dropped):
                logger.warning("RT-2 counter: tshark on %s dropped %d packets; counts are too low",
                               leaf, sum(dropped))
            if self.errors[leaf]:
                logger.warning("RT-2 counter: %d undecodable UPDATEs on %s", self.errors[leaf], leaf)
