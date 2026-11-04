"""Regression cases for clock correlation, table coverage and BMP synchronization."""
import io
import json
from pathlib import Path
import struct
import sys
import threading
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bgp_capture import correlate_moves
from bgp_decode import is_evpn_eor
from bmp_stream import decode_bmp
from evpn_monitor import EvpnMonitor, table_entry
from experiment_results import Assessment


def eor(extended=False, afi=25, safi=70):
    attr = (b'\x90\x0f\x00\x03' if extended else b'\x80\x0f\x03') + struct.pack('!HB', afi, safi)
    body = b'\x00\x00' + len(attr).to_bytes(2, 'big') + attr
    return b'\xff'*16 + struct.pack('!HB', 19+len(body), 2) + body


class BmpTests(unittest.TestCase):
    def test_structural_eor_and_view_scope(self):
        header = b'\x03' + b'\x00'*41
        for extended in (False, True):
            self.assertTrue(is_evpn_eor(eor(extended)))
            self.assertEqual(decode_bmp(0, header + eor(extended))[0]['status'], 'ready')
        self.assertFalse(is_evpn_eor(eor(afi=1, safi=1)))
        self.assertEqual(decode_bmp(3, b'\x00'*42), [])
        self.assertEqual(decode_bmp(3, header)[0]['status'], 'syncing')
        with self.assertRaises(ValueError):
            is_evpn_eor(eor()[:-1])

    def test_reconnect_and_sync_invalidate_old_readiness(self):
        monitor = EvpnMonitor.__new__(EvpnMonitor)
        monitor.by_mac, monitor.by_ip, monitor.bmp_routes = {}, {}, {}
        monitor.lock, monitor.stop_event = threading.Lock(), threading.Event()
        monitor.stop_event.set()  # EOF is intentional in this test.
        monitor.bmp_ready = set()
        monitor.record = lambda *a, **kw: None
        def feed(status, view='0000000000000000'):
            event = dict(kind='health', source='bmp', status=status, view_id=view)
            monitor._extra_reader('leaf1', SimpleNamespace(stdout=io.StringIO(json.dumps(event)+'\n')))
        feed('ready')
        self.assertEqual(monitor.bmp_ready, {'leaf1'})
        feed('connected')
        self.assertFalse(monitor.bmp_ready)
        feed('ready', '0000000000000001')
        self.assertFalse(monitor.bmp_ready)
        feed('ready')
        feed('syncing')
        self.assertFalse(monitor.bmp_ready)


class CorrelationTests(unittest.TestCase):
    def setUp(self):
        self.meta = dict(run_id='run', started_utc=5000, observers=['leaf1', 'leaf2'], vteps={'leaf1': '10.0.0.1'})
        self.points = {'leaf2': {'interfaces': ['eth-spine1']}}
        self.move = dict(kind='move', phase='announcement_started', host='robot1', move_id=1,
                         new_leaf='leaf1', mac='aa', ip='45.0.1.1', monotonic=10, wall_time=1000,
                         clock_monotonic=10, elapsed=10)
        base = dict(operation='advertise', mac='aa', ip='45.0.1.1', next_hop='10.0.0.1',
                    interface='eth-spine1', rd='rd', esi='0', ethernet_tag=0)
        self.packets = [dict(base, observer='leaf1', direction='tx', source_timestamp=1000.1),
                        dict(base, observer='leaf2', direction='rx', source_timestamp=1000.12, mobility_sequence=0)]

    def correlate(self, records=None, observations=None):
        return correlate_moves(records if records is not None else self.packets,
                               observations or [self.move], self.points, self.meta)[0][0]

    def test_event_time_ignores_wrong_run_start_and_zero_sequence_matches(self):
        result = self.correlate()
        self.assertEqual(result['status'], 'matched')
        self.assertAlmostEqual(result['propagation_ms'], 20)

    def test_clock_step_withholds_latency(self):
        end = dict(kind='experiment', monotonic=11, clock_monotonic=11, wall_time=1004)
        result = self.correlate(observations=[self.move, end])
        self.assertEqual(result['status'], 'clock_discontinuity')
        self.assertIsNone(result['propagation_ms'])

    def test_rejection_reasons_and_ambiguous_candidates(self):
        self.assertEqual(self.correlate(records=[])['reason'], 'no_source_advertisement')
        self.assertEqual(self.correlate(records=self.packets[:1])['reason'], 'no_destination_advertisement')
        self.assertEqual(self.correlate(records=self.packets + self.packets[:1])['reason'], 'ambiguous_candidates')
        self.packets[1]['rd'] = 'other'
        self.assertEqual(self.correlate()['reason'], 'route_identity_mismatch')

    def test_next_move_start_bounds_window(self):
        start = dict(kind='move', phase='started', host='robot1', monotonic=10.05,
                     clock_monotonic=10.05, wall_time=1000.05)
        self.assertEqual(self.correlate(observations=[self.move, start])['reason'], 'no_source_advertisement')


class SamplingTests(unittest.TestCase):
    def test_whole_table_extracts_all_hosts_and_missing_is_explicit(self):
        raw = dict(numMacs=2, macs={'aa': {'type': 'local'}, 'bb': {'type': 'remote', 'remoteVtep': '10.0.0.2'}})
        self.assertEqual(table_entry(raw, {'mac': 'aa'}, 'mac')['type'], 'local')
        self.assertEqual(table_entry(raw, {'mac': 'bb'}, 'mac')['remoteVtep'], '10.0.0.2')
        self.assertEqual(table_entry(raw, {'mac': 'cc'}, 'mac')['type'], 'missing')
        self.assertEqual(table_entry({}, {'mac': 'cc'}, 'mac')['availability'], 'unknown')

    def test_sparse_deadline_coverage_and_intervals_are_reported(self):
        a = Assessment(dict(run_id='test', observers=['leaf1'], vteps={'leaf2':'10.0.0.2'}, experiment={'deadline':2}))
        a.ingest(dict(kind='move', phase='started', host='robot', move_id=1, new_leaf='leaf2', elapsed=0, monotonic=0))
        a.ingest(dict(kind='move', phase='announcement_started', host='robot', move_id=1, elapsed=1, monotonic=1))
        for t in (10, 20):
            a.ingest(dict(kind='state', source='mac', host='robot', observer='leaf1', elapsed=t,
                          state=dict(availability='available', type='remote', remoteVtep='10.0.0.2')))
        result = a.summary()
        self.assertEqual(result['deadline_coverage_fraction'], 0)
        self.assertEqual(result['mac_sample_interval_p95_ms'], 10000)
        self.assertEqual(result['first_correct_sample_p95_upper_ms'], 9000)


if __name__ == '__main__':
    unittest.main()
