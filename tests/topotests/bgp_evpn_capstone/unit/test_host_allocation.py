"""Check full population allocation without starting network namespaces."""
import ast
import importlib.util
from pathlib import Path
import unittest

BASE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("host_allocation", BASE / "host_allocation.py")
allocation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(allocation)


class HostAllocationTests(unittest.TestCase):
    def test_full_population_has_unique_identities(self):
        identities = [allocation.host_identity(leaf, n)
                      for leaf in allocation.MOBILE_LEAVES for n in range(1, 17)]
        for column in zip(*identities):
            self.assertEqual(len(set(column)), 64)
        self.assertNotIn("45.0.0.1/24", [row[1] for row in identities])
        self.assertNotIn("00:00:00:00:00:51", [row[2] for row in identities])
        for _, _, mac in identities:
            self.assertEqual(len(bytes.fromhex(mac.replace(":", ""))), 6)

    def test_ranges_and_limits(self):
        for leaf, start in zip(allocation.MOBILE_LEAVES, (11, 27, 43, 59)):
            self.assertEqual(allocation.host_identity(leaf, 1)[1], "45.0.0.%d/24" % start)
            self.assertEqual(allocation.host_identity(leaf, 16)[1], "45.0.0.%d/24" % (start + 15))
        for number in (0, 17, True, 1.5):
            with self.assertRaises(ValueError):
                allocation.host_identity("leaf1", number)
        with self.assertRaises(ValueError):
            allocation.host_identity("leaf5", 1)

    def test_dynamic_allocator_uses_same_slots_and_rejects_overflow(self):
        tree = ast.parse((BASE / "test_evpn_capstone.py").read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_plan_added_host")
        leaves = {leaf: {"hosts": allocation.initial_hosts(leaf)} for leaf in allocation.MOBILE_LEAVES}
        scope = {"LEAVES": leaves, "HOST_MACS": {}, "host_identity": allocation.host_identity}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "allocator", "exec"), scope)
        for leaf in leaves:
            for number in range(3, 17):
                name = scope["_plan_added_host"](leaf)
                self.assertEqual(leaves[leaf]["hosts"][name], allocation.host_identity(leaf, number)[1:])
            with self.assertRaises(ValueError):
                scope["_plan_added_host"](leaf)
            self.assertEqual(len(leaves[leaf]["hosts"]), 16)


if __name__ == "__main__":
    unittest.main()
