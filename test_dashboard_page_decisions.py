"""The decisions page's endpoints (dashboard/pages/decisions.py)."""
import unittest

from test_dashboard import SKIP

if not SKIP:
    from dashboard.pages import decisions


@unittest.skipIf(bool(SKIP), SKIP)
class Stub(unittest.TestCase):
    def test_not_connected_yet(self):
        self.assertEqual(decisions.ENDPOINTS, ())


if __name__ == "__main__":
    unittest.main()
