#!/usr/bin/env python3
"""New hams near you: new licenses, upgrades and vanity call changes in your ZIP codes, from the FCC's own
license database, for ARES and club recruiting. Owner only (it lists names and towns, which are public FCC records, but they are
not something to put on a share link).

  licensees.py [--dry]      cron: daily. Reads the FCC's seven daily amateur files (Monday..Sunday, each replaced weekly), so a
                            missed day is caught up; on Mondays pushes a short summary of the past week.
  licensees.py --show       print the last 60 days

Data: https://data.fcc.gov/download/pub/uls/daily/l_am_<day>.zip (ULS public access files, no key). Per license:
  HD = status and grant date, EN = name and mailing address, AM = operator class and the PREVIOUS class and call,
  HS = history (LIISS issued, LIMOD modified, VANGRT vanity granted, LIREN renewed, ...).
What counts:
  vanity   a vanity call was granted in the last 10 days (the old call is shown; checked first, as a vanity grant opens a fresh record)
  new      issued in the last 10 days and no history older than 30 days (a renewal or an old license being touched is not new)
  upgrade  the previous operator class is lower than the current one and the license was modified in the last 10 days
Only the town and ZIP are kept, never the street address.
"""
import io
import sys
import time
import tomllib
import zipfile
from datetime import datetime, timedelta

import requests

import db
import region

UA = {"User-Agent": "hamai/0.1 (personal ham radio news reader)"}
URL = "https://data.fcc.gov/download/pub/uls/daily/l_am_{}.zip"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
CLASSES = {"N": "Novice", "T": "Technician", "P": "Technician Plus", "G": "General", "A": "Advanced", "E": "Amateur Extra"}
RANK = {"N": 0, "T": 1, "P": 1, "G": 2, "A": 3, "E": 4}
# licensee_zips = the ZIP codes to watch, home_zips = the ones to highlight (config.toml). With none set this feature is off.
ZIPS = [str(z) for z in region.cfg().get("licensee_zips", [])]
HOME_ZIPS = {str(z) for z in region.cfg().get("home_zips", [])}
RECENT, OLD = 10, 30
SCHEMA = """CREATE TABLE IF NOT EXISTS licensees (call TEXT NOT NULL, kind TEXT NOT NULL, day TEXT NOT NULL, cls TEXT, prev_cls TEXT, prev_call TEXT,
  name TEXT, city TEXT, zip TEXT, sys_id TEXT, seen INTEGER NOT NULL, PRIMARY KEY (call, kind, day));"""


def cfg():
    try:
        return tomllib.load(open(db.ROOT / "config.toml", "rb"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def zips():
    z = cfg().get("licensee_zips")
    return set(z) if isinstance(z, list) and z else set(ZIPS)


def _d(s):
    try:
        return datetime.strptime(s, "%m/%d/%Y")
    except (TypeError, ValueError):
        return None


def parse(blob):
    """One daily zip -> {sys_id: {"hd", "en", "am", "hs": [(date, code)]}} (pipe-separated .dat files)."""
    z = zipfile.ZipFile(io.BytesIO(blob))
    out = {}
    for name, key in (("HD.dat", "hd"), ("EN.dat", "en"), ("AM.dat", "am"), ("HS.dat", "hs")):
        if name not in z.namelist():
            continue
        for line in z.read(name).decode("latin-1").splitlines():
            f = line.split("|")
            if len(f) < 5:
                continue
            r = out.setdefault(f[1], {"hs": []})
            if key == "hs":
                if len(f) > 5:
                    r["hs"].append((_d(f[4]), f[5]))
            elif key == "en" and len(f) > 5 and f[5] != "L":
                continue                                      # only the licensee entity, not contacts
            else:
                r[key] = f
    return out


def events(lic, today, near):
    """[{call, kind, day, cls, prev_cls, prev_call, name, city, zip, sys_id}] for the licenses in `near` ZIPs."""
    out = []
    for sid, r in lic.items():
        hd, en, am = r.get("hd"), r.get("en"), r.get("am")
        if not hd or not en or not am or len(hd) < 8 or len(en) < 19 or len(am) < 17:
            continue
        if hd[5] != "A" or en[17] != region.STATE or en[18][:5] not in near:
            continue
        call, cls, prev_cls, prev_call = hd[4], am[5], am[16], am[15]
        recent = lambda d: d and today - d <= timedelta(days=RECENT)
        hist = [(d, c) for d, c in r["hs"] if d]
        base = {"call": call, "cls": cls, "prev_cls": prev_cls, "prev_call": prev_call, "sys_id": sid,
                "name": " ".join(x for x in (en[8], en[9], en[10]) if x).title() or en[7].title(), "city": en[16].title(), "zip": en[18][:5]}
        van = [d for d, c in hist if c == "VANGRT" and recent(d)]
        if van:                                   # a vanity grant opens a fresh license record, so check it before "new"
            out.append({**base, "kind": "vanity", "day": max(van).strftime("%Y-%m-%d")})
            continue
        issued = [d for d, c in hist if c == "LIISS" and recent(d)]
        if issued and not any(today - d > timedelta(days=OLD) for d, _ in hist):
            out.append({**base, "kind": "new", "day": max(issued).strftime("%Y-%m-%d")})
            continue
        mod = [d for d, c in hist if c in ("LIMOD", "LIREN") and recent(d)]
        if mod and prev_cls in RANK and cls in RANK and RANK[prev_cls] < RANK[cls]:
            out.append({**base, "kind": "upgrade", "day": max(mod).strftime("%Y-%m-%d")})
    return out


def fetch(day):
    r = requests.get(URL.format(day), headers=UA, timeout=60)
    r.raise_for_status()
    return r.content


def update(con, today=None, getter=fetch):
    """Read all seven daily files and store what is new. -> (events found, newly stored, errors)."""
    con.execute(SCHEMA)
    today = today or datetime.now()
    near, found, stored, errors = zips(), [], 0, []
    for d in DAYS:
        try:
            found += events(parse(getter(d)), today, near)
        except Exception as ex:
            errors.append(f"{d}: {type(ex).__name__}")
    now = int(time.time())
    for e in found:
        cur = con.execute("INSERT OR IGNORE INTO licensees VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (e["call"], e["kind"], e["day"], e["cls"], e["prev_cls"], e["prev_call"], e["name"], e["city"], e["zip"], e["sys_id"], now))
        stored += cur.rowcount
    con.execute("DELETE FROM licensees WHERE day < ?", ((today - timedelta(days=400)).strftime("%Y-%m-%d"),))
    con.commit()
    return found, stored, errors


def listing(con, days=60):
    con.execute(SCHEMA)
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    rows = [dict(r) for r in con.execute("SELECT * FROM licensees WHERE day >= ? ORDER BY day DESC, call", (since,))]
    for r in rows:
        r["class_name"] = CLASSES.get(r["cls"], r["cls"] or "")
        r["prev_class_name"] = CLASSES.get(r["prev_cls"], r["prev_cls"] or "")
        r["home"] = r["zip"] in HOME_ZIPS
        r["qrz"] = f"https://www.qrz.com/db/{r['call']}"
        r["uls"] = f"https://wireless2.fcc.gov/UlsApp/UlsSearch/license.jsp?licKey={r['sys_id']}" if r["sys_id"] else ""
    counts = {k: sum(1 for r in rows if r["kind"] == k) for k in ("new", "upgrade", "vanity")}
    return {"since": since, "rows": rows, "counts": counts, "area": region.AREA, "enabled": bool(zips()),
            "credit": "FCC Universal Licensing System daily files. Names and towns are public FCC records; street addresses are not kept."}


def weekly_push(con, c, today=None):
    import watch
    today = today or datetime.now()
    since = (today - timedelta(days=7)).strftime("%Y-%m-%d")
    rows = con.execute("SELECT call, kind, cls, city FROM licensees WHERE day >= ? ORDER BY kind, day DESC", (since,)).fetchall()
    if not rows:
        return None
    new = [r for r in rows if r["kind"] == "new"]
    up = [r for r in rows if r["kind"] == "upgrade"]
    bits = []
    if new:
        bits.append(f"{len(new)} new: " + ", ".join(f"{r['call']} ({r['city']})" for r in new[:6]) + ("…" if len(new) > 6 else ""))
    if up:
        bits.append(f"{len(up)} upgraded: " + ", ".join(f"{r['call']} to {CLASSES.get(r['cls'], r['cls'])}" for r in up[:4]) + ("…" if len(up) > 4 else ""))
    van = len(rows) - len(new) - len(up)
    if van:
        bits.append(f"{van} new vanity call{'s' if van != 1 else ''}")
    msg = "; ".join(bits) + "."
    watch.notify(c, "lic:" + today.strftime("%G-W%V"), f"New hams in {region.AREA} this week", msg, con, tags=["wave"], kind="report",
                 click=(c.get("public_url") + "#local") if c.get("public_url") else None)
    return msg


def main():
    con = db.connect()
    if "--show" in sys.argv:
        for r in listing(con)["rows"]:
            print(f"{r['day']} {r['kind']:8} {r['call']:8} {r['class_name']:14} {r['city']} {r['zip']}" + (f"  (was {r['prev_class_name'] or r['prev_call']})" if r["kind"] != "new" else ""))
        return
    if not (zips() and region.STATE):
        print("licensees: set home_state and licensee_zips in config.toml to use this")
        return
    found, stored, errors = update(con)
    print(f"licensees: {len(found)} events in the area in this week's files, {stored} new" + (f"; errors: {errors}" if errors else ""))
    if "--dry" not in sys.argv and datetime.now().weekday() == 0:
        print("licensees: pushed", weekly_push(con, cfg()))


if __name__ == "__main__":
    main()
