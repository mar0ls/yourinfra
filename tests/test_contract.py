import unittest
from datetime import datetime, timedelta, timezone


class CoreContract(unittest.TestCase):
    def test_rack_overlap_respects_faces(self):
        from infra.rules import intersects
        self.assertTrue(intersects(4, 2, 'both', 5, 1, 'rear'))
        self.assertFalse(intersects(4, 2, 'front', 5, 1, 'rear'))
        self.assertFalse(intersects(4, 2, 'front', 6, 1, 'front'))

    def test_health_distinguishes_stale_from_failure(self):
        from infra.rules import health_state
        now = datetime.now(timezone.utc)
        self.assertEqual(health_state(None, None, now, 60), 'unknown')
        self.assertEqual(health_state(False, now, now, 60), 'down')
        self.assertEqual(health_state(True, now - timedelta(seconds=181), now, 60), 'stale')
