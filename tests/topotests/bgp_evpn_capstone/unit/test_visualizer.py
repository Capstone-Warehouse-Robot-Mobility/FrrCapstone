"""Test the visualizer pages. Requires the visualizer dependencies."""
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

    def test_main_pages_are_served(self):
        for path in ('/', '/route-chart', '/health'):
            with self.client.get(path) as response:
                self.assertEqual(response.status_code, 200, path)

    def test_monitor_and_experiment_pages_are_deactivated(self):
        for path in ('/mac-dad', '/experiments', '/experiments/runs', '/monitor/snapshot'):
            with self.client.get(path) as response:
                self.assertEqual(response.status_code, 404, path)
        with self.client.post('/experiments/run', json={}) as response:
            self.assertIn(response.status_code, (404, 405))

    def test_monitor_events_are_not_broadcast(self):
        response = self.client.post('/event', json={'action': 'MONITOR_BATCH', 'records': []})
        self.assertEqual(response.json['status'], 'ignored')


if __name__ == '__main__':
    unittest.main()
