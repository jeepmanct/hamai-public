"""Guards against a tab that works for the owner but 404s on a share link (the Builders / Agent tools bug)."""
import unittest

import app
import share


class ShareRoutes(unittest.TestCase):
    def test_every_share_api_is_publicly_routable(self):
        missing = sorted(k for k in app.SHARE_API if not k.startswith("_") and k not in share.PUBLIC_API)
        self.assertEqual(missing, [], "in app.SHARE_API but missing from share.PUBLIC_API (share links get a 404)")

    def test_every_gated_api_is_routable(self):
        missing = sorted(k for k, v in share.API_TABS.items() if v is not None and k not in share.PUBLIC_API)
        self.assertEqual(missing, [])

    def test_every_gated_api_has_a_handler(self):
        missing = sorted(k for k in share.PUBLIC_API if k not in app.SHARE_API)
        self.assertEqual(missing, [], "in PUBLIC_API but no handler in app.SHARE_API")

    def test_link_tabs_all_have_usage_counters(self):
        self.assertEqual(sorted(set(share.TAB_NAMES) - share.TABS_OK), [])

    def test_tab_limited_link_reaches_its_own_api(self):
        for tab, api in (("bands", "bands"), ("policy", "policy")):
            self.assertTrue(share.link_allows({"tabs": [tab]}, api), tab)
            self.assertFalse(share.link_allows({"tabs": ["news"]}, api), tab)


if __name__ == "__main__":
    unittest.main()
