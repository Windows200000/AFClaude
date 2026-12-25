"""The docs page's endpoints (dashboard/pages/docs.py)."""
import unittest

from test_dashboard import SKIP

if not SKIP:
    from dashboard.pages import docs


@unittest.skipIf(bool(SKIP), SKIP)
class Stub(unittest.TestCase):
    def test_not_connected_yet(self):
        self.assertEqual(docs.ENDPOINTS, ())


if __name__ == "__main__":
    unittest.main()
