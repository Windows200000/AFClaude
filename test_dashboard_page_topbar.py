"""The topbar page's endpoints (dashboard/pages/topbar.py)."""
import unittest

from test_dashboard import SKIP

if not SKIP:
    from dashboard.pages import topbar


@unittest.skipIf(bool(SKIP), SKIP)
class Stub(unittest.TestCase):
    def test_not_connected_yet(self):
        self.assertEqual(topbar.ENDPOINTS, ())


if __name__ == "__main__":
    unittest.main()
