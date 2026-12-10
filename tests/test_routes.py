"""Route exposure guard: every /api route in app.py must be deliberately classified, and nothing owner-only may be reachable from a share link.

Adding a route to app.py without listing it here fails this test on purpose: decide whether it is public (also add it to share.PUBLIC_API) or owner-only.
"""
import re
import unittest

import db
import share

# first path segment after /api/ -> public on share links (these are exactly share.PUBLIC_API)
PUBLIC = {"audio", "bands", "briefing", "dxpaths", "similar", "newsletter", "software", "field", "follows", "glossary", "iono", "items", "lesson", "local", "onair", "policy", "predictions", "research", "gear", "sources", "spots", "start", "stats", "status", "thread", "timeline", "today", "topic", "trends", "whatsnew"}
# owner-only (listed so a new route cannot appear unnoticed)
OWNER = {"checkup", "dxwatch", "licensees", "swmine", "tracked", "topics", "topicpage", "add_url", "addsource", "admin", "agent", "ask", "coach", "course", "creds", "handbook", "qrz", "rate", "coverage", "discover", "email_story", "explain", "export", "feedinfo", "follow", "gold", "health", "history",
         "jobs", "later", "learning", "levelfb", "missed", "note", "notes", "notifs", "phonecheck", "prediction", "pulse", "read", "reader", "recap",
         "save", "searches", "self", "session", "share", "shortcut", "signal", "source_tune", "tabview", "topic_overview", "verify", "visit", "vote", "widget"}


def routes():
    src = (db.ROOT / "app.py").read_text()
    out = set()
    for m in re.finditer(r'"/api/([a-z_]+)(?:/[a-z_./]+)?"', src):
        out.add(m.group(1))
    return out


class RouteExposure(unittest.TestCase):
    def test_share_public_set_is_exactly_what_we_expect(self):
        self.assertEqual(share.PUBLIC_API, PUBLIC, "share.PUBLIC_API changed: a new public route needs a deliberate decision")

    def test_no_owner_only_route_is_public(self):
        self.assertEqual(share.PUBLIC_API & OWNER, set())

    def test_every_route_in_app_is_classified(self):
        unknown = routes() - PUBLIC - OWNER
        self.assertEqual(unknown, set(), f"classify these new /api routes as PUBLIC or OWNER in tests/test_routes.py: {sorted(unknown)}")

    def test_new_owner_endpoints_are_not_registered_as_share_handlers(self):
        for name in ("coach", "course", "session", "verify", "coverage", "prediction", "history", "self", "rsi", "phonecheck", "levelfb", "recap", "paper"):
            self.assertNotIn(name, share.PUBLIC_API)


if __name__ == "__main__":
    unittest.main()
