"""Physical attachment replay must follow experiments without implying convergence."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from topology_state import TopologyState


class TopologyTests(unittest.TestCase):
    def setUp(self):
        self.state = TopologyState()
        self.state.apply(dict(action='RESET', run_id='run', experiment={'leaves': 6}))
        for name, kind in [('leaf1', 'vtep'), ('leaf6', 'vtep'), ('leaf7', 'vtep'), ('robot1', 'host')]:
            self.state.apply(dict(action='ADD_NODE', id=name, type=kind))
        self.state.apply(dict(action='ADD_LINK', source='leaf1', target='robot1'))

    def batch(self, phase, sequence=1, run_id='run', leaf='leaf6'):
        return self.state.monitor_events(dict(action='MONITOR_BATCH', run_id=run_id, records=[
            dict(kind='move', run_id=run_id, phase=phase, sequence=sequence, host='robot1', new_leaf=leaf)]))

    def test_only_actual_attachment_moves_the_graph(self):
        for phase in ('started', 'failed', 'skipped', 'announcement_finished'):
            self.assertEqual(self.batch(phase), [])
        for event in self.batch('attached'):
            for change in self.state.attachment_events(event['host'], event['leaf']):
                self.state.apply(change)
        self.assertEqual(list(self.state.links), [('leaf6', 'robot1')])
        replay = self.state.snapshot()
        self.assertEqual([e for e in replay if e['action'] == 'ADD_LINK'],
                         [dict(action='ADD_LINK', source='leaf6', target='robot1')])

    def test_stale_or_repeated_moves_do_not_rewind_placement(self):
        self.assertEqual(self.batch('attached', run_id='old'), [])
        self.assertEqual(len(self.batch('attached', sequence=3)), 1)
        self.assertEqual(self.batch('attached', sequence=2), [])
        self.assertEqual(self.batch('attached', sequence=3), [])

    def test_new_run_clears_old_nodes_links_and_configs(self):
        self.state.apply(dict(action='NODE_CONFIG', id='robot1', config='old'))
        self.state.apply(dict(action='RESET', run_id='new', experiment={'leaves': 2}))
        self.assertFalse(self.state.nodes or self.state.links or self.state.configs)
        self.assertEqual(self.state.snapshot()[-1]['run_id'], 'new')


if __name__ == '__main__':
    unittest.main()
