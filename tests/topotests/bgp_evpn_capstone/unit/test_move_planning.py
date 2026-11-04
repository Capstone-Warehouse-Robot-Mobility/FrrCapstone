"""Run without namespaces: python3 -m unittest discover -s .../unit."""
import importlib.util
from pathlib import Path
import random
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "move_hosts", Path(__file__).resolve().parents[1] / "move_hosts.py"
)
moves = importlib.util.module_from_spec(spec)
spec.loader.exec_module(moves)


class MovePlanningTests(unittest.TestCase):
    def setUp(self):
        self.leaves = ["leaf1", "leaf2", "leaf3", "leaf4"]
        self.placement = {"host%d" % n: self.leaves[n % 4] for n in range(8)}

    def test_exact_cohort_and_invalid_counts(self):
        for count in (1, 2, 4, 8):
            selected = moves.select_hosts(self.placement, count, random.Random(7))
            self.assertEqual(len(set(selected)), count)
            self.assertTrue(set(selected) <= self.placement.keys())
        for count in (0, -1, 9, 1.5, True):
            with self.assertRaises(ValueError):
                moves.select_hosts(self.placement, count)

    def test_destinations_exclude_current_and_controller_leaf(self):
        destinations = set()
        for seed in range(30):
            plan = moves.plan_random_moves(
                self.placement, ["host0"], self.leaves, random.Random(seed)
            )
            old, new = plan["host0"]
            self.assertNotEqual(old, new)
            self.assertIn(new, self.leaves)
            destinations.add(new)
        self.assertEqual(destinations, {"leaf2", "leaf3", "leaf4"})

    def test_only_selected_hosts_move_and_announce(self):
        before = dict(self.placement)
        selected = moves.select_hosts(before, 2, random.Random(3))
        with patch.object(moves, "_move_port") as port, patch.object(moves, "_announce_host") as announce:
            result = moves.move_hosts_to_random_leaf(
                None, self.placement, selected, self.leaves, "br1000", "45.0.0.1"
            )
        self.assertEqual(set(result), set(selected))
        self.assertEqual(port.call_count, 2)
        self.assertEqual(announce.call_count, 2)
        for host, old in before.items():
            if host in selected:
                self.assertNotEqual(self.placement[host], old)
            else:
                self.assertEqual(self.placement[host], old)

    def test_monitor_observes_actual_random_destinations(self):
        observed, events = {}, []

        def factory(plan):
            observed.update(plan)
            return lambda host, phase: events.append((host, phase))

        with patch.object(moves, "_move_port"), patch.object(moves, "_announce_host"):
            result = moves.move_hosts_to_random_leaf(
                None, self.placement, ["host0"], self.leaves, "br1000", "45.0.0.1",
                observe_factory=factory,
            )
        self.assertEqual(observed, result)
        self.assertEqual(self.placement["host0"], observed["host0"][1])
        self.assertEqual(events, [("host0", phase) for phase in (
            "started", "attached", "announcement_started", "announcement_finished"
        )])

    def test_no_alternative_leaf_rejected(self):
        with self.assertRaises(ValueError):
            moves.plan_random_moves({"host": "leaf1"}, ["host"], ["leaf1"])


if __name__ == "__main__":
    unittest.main()
