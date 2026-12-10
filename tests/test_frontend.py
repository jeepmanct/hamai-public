"""Static checks on static/index.html (no browser, no server).

These guard the bug classes that unit tests on the Python side cannot see:
- two global click listeners reacting to the same data-attribute (the Rate tab popup bug, 2026-11-12)
- the page calling an /api route the server does not have
- the navigation menu naming a tab that does not exist
"""
import re
import unittest

import db

HTML = (db.ROOT / "static" / "index.html").read_text()
SERVER = (db.ROOT / "app.py").read_text() + (db.ROOT / "share.py").read_text()

# Attributes deliberately handled by more than one global click listener. Each needs a guard so only one acts (reason given).
SHARED_ATTRS = {
    "data-rate": "Rate tab (rateSend) and Today's-session card both use it; the session handler returns early when tab === 'rate'",
    "data-mail": "the card ⋯ menu closer (line ~809) only collapses the menu; the real action is in its own handler",
    "data-verify": "same menu closer",
    "data-cover": "same menu closer",
}


def all_tabs():
    """Tab ids: ALLTABS plus the ones appended later (share is added to the owner's list on its own line)."""
    block = re.search(r"const ALLTABS = \[(.*?)\];\n", HTML, re.S).group(1)
    return set(re.findall(r"\['([a-z]+)',\s*[\"']", block)) | {"share"}


def click_handlers():
    """(line number, text) of every document-level click listener, split at the next top-level addEventListener."""
    out = []
    starts = [m.start() for m in re.finditer(r"^document\.addEventListener\('click'", HTML, re.M)]
    for s in starts:
        nxt = re.search(r"^(document\.addEventListener|async function |function |const [A-Za-z_]+ = )", HTML[s + 10:], re.M)
        end = s + 10 + nxt.start() if nxt else len(HTML)
        out.append((HTML.count("\n", 0, s) + 1, HTML[s:end]))
    return out


class ClickHandlers(unittest.TestCase):
    def test_found_the_listeners(self):
        self.assertGreater(len(click_handlers()), 5, "parser found too few click listeners: update click_handlers()")

    def test_no_attribute_has_two_unguarded_global_listeners(self):
        seen = {}
        for line, body in click_handlers():
            head = body[:400]    # the selector is always in the first few lines
            for sel in re.findall(r"closest\('([^']+)'\)", head):
                for attr in re.findall(r"\[(data-[a-z-]+)[\]=^$*~|]", sel):
                    seen.setdefault(attr, []).append(line)
        dupes = {a: ls for a, ls in seen.items() if len(set(ls)) > 1 and a not in SHARED_ATTRS}
        self.assertEqual(dupes, {}, f"several global click listeners match the same data attribute (lines shown); each click would run all of them. "
                                     f"Guard one and list the attribute in SHARED_ATTRS: {dupes}")

    def test_shared_attrs_still_have_a_guard(self):
        """The allow-listed rate attribute must keep its early return, or the false popup comes back."""
        self.assertIn("tab === 'rate') return;", HTML)


class ApiCalls(unittest.TestCase):
    def test_every_api_path_the_page_calls_exists_on_the_server(self):
        called = set(re.findall(r"""['"`]/api/([a-z_]+)""", HTML))
        missing = {c for c in called if f"/api/{c}" not in SERVER and f'"{c}"' not in SERVER and f"'{c}'" not in SERVER}
        self.assertEqual(missing, set(), f"index.html calls /api routes that app.py/share.py never mention: {sorted(missing)}")


class Navigation(unittest.TestCase):
    def test_nav_tabs_all_exist(self):
        tabs = all_tabs()
        nav = re.search(r"const NAVMAP = \[(.*?)\];\nfunction navGroups", HTML, re.S).group(1)
        names = set(re.findall(r"'([a-z]+)'", nav)) - {"Explore", "Models", "Learn", "Yours"}
        self.assertEqual(names - tabs, set(), "NAVMAP names tabs missing from ALLTABS")

    def test_every_tab_is_in_a_menu(self):
        tabs = all_tabs()
        nav = re.search(r"const NAVMAP = \[(.*?)\];\nfunction navGroups", HTML, re.S).group(1)
        names = set(re.findall(r"'([a-z]+)'", nav))
        self.assertEqual(tabs - names, set(), "tabs with no NAVMAP slot fall into the unsorted tail of the menu")

    def test_each_tab_has_a_renderer(self):
        tabs = all_tabs()
        body = HTML[HTML.index("async function render()"):]
        body = body[:body.index("\nconst VIEWS")]
        missing = {t for t in tabs if f"'{t}'" not in body and f'"{t}"' not in body}
        self.assertEqual(missing, set(), f"render() never mentions these tabs: {sorted(missing)}")


if __name__ == "__main__":
    unittest.main()
