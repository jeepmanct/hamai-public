#!/usr/bin/env python3
"""Phone test checklist: things built here that have only been checked in desktop screenshots, as short steps to try on a real phone.

Each item can be marked worked / broke (with a note) / skipped; the answers are kept in the database (with the screen size and browser they came from) so the
failures can be read and fixed later, and a line goes into the weekly report. Owner only. Add an item by appending to ITEMS; its key must stay stable.
"""
import time

import db

ITEMS = [
    {"key": "swipe", "area": "News", "title": "Swipe a story card", "link": "#news",
     "steps": "On All news, swipe a card right (save) and another left (read later). An undo bar should appear at the bottom."},
    {"key": "menu", "area": "News", "title": "Card menu and reading level", "link": "#news",
     "steps": "Tap the ⋯ on a card. Tap 'Too hard', 'Just right' or 'Too easy' under 'Reading level for you': the choice should highlight. Tap it again to clear."},
    {"key": "verify", "area": "News", "title": "Verify this", "link": "#news",
     "steps": "In a card's ⋯ menu tap 'Verify this'. After 10-30 seconds a box with a verdict (confirmed, disputed, ...) and links should appear under the card."},
    {"key": "compare", "area": "News", "title": "Compare coverage", "link": "#news",
     "steps": "Find a card that says 'Also covered by N others'. In its ⋯ menu tap 'Compare coverage': a box should show who was first, what they agree on and where they differ."},
    {"key": "timeline", "area": "News", "title": "Timeline", "link": "#news",
     "steps": "On a card with 'Timeline (n)', tap it. A list of the follow-up stories should open, some saying 'covered by N outlets'. Do the entries look like one storyline?"},
    {"key": "nav", "area": "Navigation", "title": "Bottom bar and More menu", "link": "#today",
     "steps": "Use the bottom tab bar, then tap More. You should be able to reach Coach, Predictions, History, Self and Bands from there."},
    {"key": "session", "area": "Coach", "title": "Today's session checkboxes", "link": "#coach",
     "steps": "Open Coach. Tick a box in Today's session: the progress bar and 'N of M done' should update and the item should turn grey."},
    {"key": "rate", "area": "Coach", "title": "Rate 3 stories", "link": "#coach",
     "steps": "If today's session has 'Rate 3 stories' (it starts appearing the day after it was added), tap a 1-5 score and a difficulty on each. Chosen buttons should highlight and the count should go up. Skip this if you don't see it yet."},
    {"key": "course", "area": "Coach", "title": "Build and tick a course", "link": "#coach",
     "steps": "Type a topic (for example 'agent evals') under 'Teach me about…' and tap Build course. Open it and tick a step."},
    {"key": "gloss", "area": "Glossary", "title": "Learn-first chips and tap-to-define", "link": "#gloss",
     "steps": "In Glossary tap a 'Learn first' chip: the list should filter to that term. Then in any story summary tap an underlined word: a definition popup should appear and close when you tap elsewhere."},
    {"key": "predict", "area": "Predictions", "title": "Predictions buttons", "link": "#predictions",
     "steps": "Open Predictions. Tap 'Drop' on one forecast (you can leave it dropped): the list should refresh without the item."},
    {"key": "history", "area": "History", "title": "History search", "link": "#history",
     "steps": "Open History and type in the search box: the keyboard should stay open while results update."},
    {"key": "self", "area": "Self", "title": "Self tab tables", "link": "#self",
     "steps": "Open Self. Do the tables fit the screen (or scroll sideways inside their box)? Don't tap Apply on any proposal unless you mean to."},
    {"key": "dark", "area": "Look", "title": "Dark theme on new pages", "link": "#coach",
     "steps": "Switch the theme (the paint button in the header) to dark and look at Coach, Self and Bands: is all text readable?"},
    {"key": "pwa", "area": "Home Screen", "title": "From the Home Screen app", "link": "#today",
     "steps": "If you added the hub to your Home Screen, open it from there and tap a story link and a course link: they should open, and getting back to the hub should work."},
]
STATUSES = ("worked", "broke", "skip", "")
SCHEMA = "CREATE TABLE IF NOT EXISTS phone_checks (key TEXT PRIMARY KEY, status TEXT NOT NULL, note TEXT DEFAULT '', env TEXT DEFAULT '', ts INTEGER NOT NULL);"


def ensure(con):
    con.executescript(SCHEMA)


def state(con):
    ensure(con)
    saved = {r["key"]: r for r in con.execute("SELECT * FROM phone_checks")}
    items = []
    for it in ITEMS:
        s = saved.get(it["key"])
        items.append({**it, "status": s["status"] if s else "", "note": s["note"] if s else "", "env": s["env"] if s else "", "ts": s["ts"] if s else 0})
    n = lambda st: sum(1 for i in items if i["status"] == st)
    return {"items": items, "summary": {"total": len(items), "worked": n("worked"), "broke": n("broke"), "skip": n("skip"), "todo": sum(1 for i in items if not i["status"])}}


def record(con, key, status, note="", env="", now=None):
    ensure(con)
    if key not in {i["key"] for i in ITEMS}:
        raise ValueError("unknown item")
    if status not in STATUSES:
        raise ValueError("status must be worked, broke or skip")
    note = " ".join(str(note or "").split())[:400]
    env = " ".join(str(env or "").split())[:160]
    if not status:
        con.execute("DELETE FROM phone_checks WHERE key=?", (key,))
    else:
        con.execute("INSERT OR REPLACE INTO phone_checks(key,status,note,env,ts) VALUES(?,?,?,?,?)", (key, status, note, env, int(now or time.time())))
    con.commit()
    return state(con)


def report_line(con):
    """A weekly-report line, or '' when nothing has been tested."""
    s = state(con)["summary"]
    if s["worked"] + s["broke"] == 0:
        return ""
    return f"Phone test: {s['worked']} worked, {s['broke']} broke, {s['todo']} not tried yet."
