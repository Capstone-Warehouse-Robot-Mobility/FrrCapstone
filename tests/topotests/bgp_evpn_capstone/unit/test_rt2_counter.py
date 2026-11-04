"""Test which decoded RT-2 records the live counter counts."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rt2_counter import count_originated, own_rd  # noqa: E402

# Type 1 RD 10.0.0.1:1000 and 10.0.0.2:1000, as bgp_decode reports them.
RD_LEAF1 = '00010a00000103e8'
RD_LEAF2 = '00010a00000203e8'


class Rt2CounterTests(unittest.TestCase):
    def test_own_rd(self):
        self.assertTrue(own_rd(RD_LEAF1, '10.0.0.1'))
        self.assertFalse(own_rd(RD_LEAF2, '10.0.0.1'))
        self.assertFalse(own_rd('00000a00000103e8', '10.0.0.1'))  # type 0 RD

    def test_counts_only_transmitted_own_routes(self):
        records = [
            dict(direction='tx', rd=RD_LEAF1, operation='advertise'),
            dict(direction='tx', rd=RD_LEAF1, operation='withdraw'),
            dict(direction='tx', rd=RD_LEAF1, operation='advertise'),
            dict(direction='rx', rd=RD_LEAF1, operation='advertise'),  # received
            dict(direction='tx', rd=RD_LEAF2, operation='advertise'),  # relayed
        ]
        counts = dict(advertise=0, withdraw=0)
        count_originated(records, '10.0.0.1', counts)
        self.assertEqual(counts, dict(advertise=2, withdraw=1))


if __name__ == '__main__':
    unittest.main()
