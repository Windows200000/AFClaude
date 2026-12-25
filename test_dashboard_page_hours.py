"""The hours page's endpoints (dashboard/pages/hours.py)."""
import unittest

from test_dashboard import SKIP

if not SKIP:
    from dashboard.pages import hours


@unittest.skipIf(bool(SKIP), SKIP)
class Stub(unittest.TestCase):
    def test_not_connected_yet(self):
        self.assertEqual(hours.ENDPOINTS, ())


if __name__ == "__main__":
    unittest.main()
