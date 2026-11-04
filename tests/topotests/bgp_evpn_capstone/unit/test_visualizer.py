"""Test shared UI state and controls. Requires the visualizer dependencies."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import visualizer_server as server
except ModuleNotFoundError:
    server = None


@unittest.skipIf(server is None, 'Install Flask and Flask-SocketIO, or run in the lab container')
class VisualizerTests(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()
        server.topology.apply(dict(action='RESET'))
        server.cache_monitor_event(dict(action='MONITOR_START', run_id='test', enabled=True,
                                       hosts=[], observers=[]))

    def test_page_and_assets_are_served(self):
        for path in ('/mac-dad', '/static/mac_dad.js', '/static/mac_dad.css'):
            with self.client.get(path) as response:
                self.assertEqual(response.status_code, 200)

    def test_control_rejects_stale_run_and_non_boolean(self):
        self.assertEqual(self.client.post('/monitor/control', json={'enabled': 'false'}).status_code, 400)
        self.assertEqual(self.client.post('/monitor/control', json={'run_id': 'old', 'enabled': False}).status_code, 409)
        self.assertEqual(self.client.post('/monitor/control', json={'run_id': 'test', 'enabled': False}).status_code, 200)
        self.assertFalse(self.client.get('/monitor/control').json['enabled'])

    def test_late_browser_gets_latest_state_without_new_collection(self):
        entry = dict(kind='state', run_id='test', observer='leaf1', host='host11', source='mac',
                     sequence=1, state={'isDuplicate': True})
        server.cache_monitor_event(dict(action='MONITOR_BATCH', run_id='test', records=[entry]))
        snapshot = self.client.get('/monitor/snapshot').json
        self.assertEqual(snapshot['state'][0]['state']['isDuplicate'], True)
        self.assertFalse(server.cache_monitor_event(dict(action='MONITOR_BATCH', run_id='old', records=[entry])))
        self.assertEqual(len(self.client.get('/monitor/snapshot').json['records']), 1)

    def test_experiment_moves_replay_current_graph_and_lock_manual_controls(self):
        def post(event):
            self.assertEqual(self.client.post('/event', json=event).status_code, 200)
        post(dict(action='RESET', run_id='experiment', experiment={'robots': 1, 'leaves': 6}))
        for name, kind in [('leaf1', 'vtep'), ('leaf6', 'vtep'), ('robot1', 'host')]:
            post(dict(action='ADD_NODE', id=name, type=kind))
        post(dict(action='ADD_LINK', source='leaf1', target='robot1'))
        post(dict(action='MONITOR_START', run_id='experiment', enabled=True,
                  experiment={'robots': 1, 'leaves': 6}))
        post(dict(action='MONITOR_BATCH', run_id='experiment', records=[
            dict(kind='move', run_id='experiment', sequence=1, phase='attached',
                 host='robot1', new_leaf='leaf6')]))
        browser = server.socketio.test_client(server.app)
        try:
            events = [message['args'][0] for message in browser.get_received()
                      if message['name'] == 'network_event']
            links = [event for event in events if event['action'] == 'ADD_LINK']
            self.assertEqual(links, [dict(action='ADD_LINK', source='leaf6', target='robot1')])
            self.assertEqual(events[0]['action'], 'RESET')
            self.assertEqual(self.client.post('/hosts', json={'leaf': 'leaf1', 'delta': 1}).status_code, 409)
            self.assertEqual(self.client.post('/move-hosts', json={}).status_code, 409)
            post(dict(action='MONITOR_BATCH', run_id='old', records=[
                dict(kind='move', run_id='old', sequence=2, phase='attached', host='robot1', new_leaf='leaf1')]))
            self.assertEqual(list(server.topology.links), [('leaf6', 'robot1')])
            post(dict(action='MONITOR_BATCH', run_id='experiment', records=[
                dict(kind='health', run_id='experiment', status='ended')]))
            self.assertFalse(server.experiment_active())
        finally:
            browser.disconnect()


if __name__ == '__main__':
    unittest.main()
