#!/usr/bin/env python3
"""The ionosphere nearby: live ionosonde readings (foF2, MUF(3000), hmF2) and what they mean for NVIS and DX.

  iono.py [--dry]     cron: every 15 minutes. Records the nearest live ionosonde and pushes when NVIS will not carry an upcoming HF net.

Data: KC2G (https://prop.kc2g.com/api/stations.json), which gathers ~100 ionosondes worldwide from the GIRO network (UMass Lowell).
Default station Millstone Hill, MA (MHJ45, Massachusetts); set `ionosonde = "CODE"` in config.toml for another.
There is no free history feed, so the readings are kept in the iono table (30 days) for the 24-hour chart.

NVIS rule of thumb: a frequency comes straight back down when it is below foF2; up to ~85% of foF2 is solid, 85-100% is
marginal, above foF2 it goes through (skip zone). MUF(3000) is the highest frequency for a ~3000 km hop.
"""
import json
import re
import sys
import time
import tomllib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

import db

UA = {"User-Agent": "hamai/0.1 (personal ham radio news reader)"}
API = "https://prop.kc2g.com/api/stations.json"
MAP = "https://prop.kc2g.com/renders/current/mufd-normal-now.svg"
FOF2_MAP = "https://prop.kc2g.com/renders/current/fof2-normal-now.svg"
DEFAULT, BACKUPS = "MHJ45", ["AL945", "WP937", "IF843", "AU930", "EG931", "BC840"]   # nearest first
ALSO = ["JR055", "RL052", "PQ052", "EA036"]   # Europe: Juliusruh, Chilton, Pruhonice, El Arenosillo - for transatlantic paths
FRESH_MIN = 120
NVIS_BANDS = [("160m", 1.9), ("80m", 3.75), ("60m", 5.35), ("40m", 7.2), ("30m", 10.12)]
DX_BANDS = [("40m", 7.2), ("30m", 10.12), ("20m", 14.2), ("17m", 18.1), ("15m", 21.2), ("12m", 24.9), ("10m", 28.4), ("6m", 50.1)]
TZ = ZoneInfo("America/New_York")
SCHEMA = "CREATE TABLE IF NOT EXISTS iono (station TEXT NOT NULL, measured TEXT NOT NULL, fof2 REAL, mufd REAL, hmf2 REAL, cs REAL, PRIMARY KEY (station, measured));"


def cfg():
    try:
        return tomllib.load(open(db.ROOT / "config.toml", "rb"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def fetch():
    r = requests.get(API, headers=UA, timeout=25)
    r.raise_for_status()
    return r.json()


def age_min(t, now=None):
    try:
        ts = datetime.fromisoformat(str(t).replace("Z", "")).replace(tzinfo=ZoneInfo("UTC")).timestamp()
    except ValueError:
        return 10 ** 6
    return ((now or time.time()) - ts) / 60


def reading(x, now=None):
    s = x.get("station") or {}
    return {"code": s.get("code"), "name": s.get("name"), "lat": float(s.get("latitude") or 0), "lon": float(s.get("longitude") or 0),
            "time": x.get("time"), "age_min": round(age_min(x.get("time"), now)), "fof2": x.get("fof2"), "mufd": x.get("mufd"),
            "hmf2": x.get("hmf2"), "cs": x.get("cs")}


def pick(stations, want, now=None):
    """The wanted station if it reported in the last FRESH_MIN minutes, else the nearest fresh backup. (reading, used_backup)."""
    by = {(x.get("station") or {}).get("code"): x for x in stations}
    for k, code in enumerate([want] + [b for b in BACKUPS if b != want]):
        x = by.get(code)
        if x and x.get("fof2") and age_min(x.get("time"), now) <= FRESH_MIN:
            return reading(x, now), k > 0
    x = by.get(want)
    return (reading(x, now) if x else None), False


def nvis(fof2):
    """[{band, mhz, state}] for near-vertical paths: good under 85% of foF2, marginal up to foF2, 'skips' above it."""
    if not fof2:
        return []
    out = []
    for b, f in NVIS_BANDS:
        state = "good" if f <= 0.85 * fof2 else "marginal" if f <= fof2 else "skips"
        out.append({"band": b, "mhz": f, "state": state})
    return out


def dx(mufd):
    """Bands open for a ~3000 km hop (below MUF(3000)); the top one is the best DX band from the F layer right now."""
    if not mufd:
        return []
    return [{"band": b, "mhz": f, "open": f <= mufd} for b, f in DX_BANDS]


def summary(r):
    """One plain line, e.g. 'NVIS: 80m and 40m good, 30m marginal. Long hops open up to 10m (MUF 30.0 MHz).'"""
    if not r or not r.get("fof2"):
        return ""
    nv = nvis(r["fof2"])
    good = [x["band"] for x in nv if x["state"] == "good" and x["band"] != "160m"]
    marg = [x["band"] for x in nv if x["state"] == "marginal"]
    top = [x["band"] for x in dx(r.get("mufd")) if x["open"]]
    join = lambda xs: " and ".join(xs) if len(xs) <= 2 else ", ".join(xs[:-1]) + " and " + xs[-1]
    s = "NVIS: " + (join(good) + " good" if good else "no band solid") + (", " + join(marg) + " marginal" if marg else "") + "."
    if top:
        s += f" Long hops open up to {top[-1]} (MUF {r['mufd']:.1f} MHz)."
    return s


def record(con, r):
    con.execute(SCHEMA)
    if r and r.get("fof2"):
        con.execute("INSERT OR IGNORE INTO iono VALUES(?,?,?,?,?,?)", (r["code"], r["time"], r["fof2"], r.get("mufd"), r.get("hmf2"), r.get("cs")))
        con.execute("DELETE FROM iono WHERE measured < ?", ((datetime.now(ZoneInfo('UTC')).replace(tzinfo=None) - timedelta(days=30)).isoformat(),))
        con.commit()


def history(con, code, hours=24):
    con.execute(SCHEMA)
    since = (datetime.now(ZoneInfo('UTC')).replace(tzinfo=None) - timedelta(hours=hours)).isoformat()
    return [[r[0], r[1], r[2]] for r in con.execute("SELECT measured, fof2, mufd FROM iono WHERE station=? AND measured>=? ORDER BY measured", (code, since))]


def get(now=None):
    out = {"fetched": int(time.time()), "station": None, "backup": False, "history": [], "nvis": [], "dx": [], "summary": "", "others": [],
           "map": MAP, "fof2_map": FOF2_MAP, "errors": [],
           "credit": "Ionosonde data: GIRO (UMass Lowell) via KC2G (prop.kc2g.com)."}
    try:
        st = fetch()
    except Exception as ex:
        out["errors"].append(f"kc2g: {type(ex).__name__}")
        return out
    want = cfg().get("ionosonde", DEFAULT)
    r, backup = pick(st, want, now)
    out.update(station=r, backup=backup, nvis=nvis(r and r.get("fof2")), dx=dx(r and r.get("mufd")), summary=summary(r))
    by = {(x.get("station") or {}).get("code"): x for x in st}
    out["others"] = [reading(by[c], now) for c in ALSO if c in by and by[c].get("fof2") and age_min(by[c].get("time"), now) <= FRESH_MIN]
    try:
        con = db.connect()
        record(con, r)
        if r:
            out["history"] = history(con, r["code"])
    except Exception as ex:
        out["errors"].append(f"history: {type(ex).__name__}")
    return out


def hf_nets(now=None, ahead_min=75):
    """HF nets from local_nets.json starting within ahead_min minutes: [{name, start, mhz}] (frequency read from 'where')."""
    import local
    try:
        events = json.load(open(db.ROOT / "local_nets.json"))["events"]
    except (OSError, ValueError, KeyError):
        return []
    now = now or datetime.now(TZ)
    out = []
    for n in local.upcoming(events, now, days=2):
        m = re.search(r"\b(\d{1,2}\.\d{2,4})\s*MHz", n["where"] + " " + n["desc"])
        start = datetime.fromisoformat(n["start"])
        if m and float(m.group(1)) < 30 and timedelta(0) <= start - now <= timedelta(minutes=ahead_min):
            out.append({"name": n["name"], "start": n["start"], "mhz": float(m.group(1))})
    return out


def advice(fof2, mhz):
    """For an HF net on mhz: None when NVIS is fine, else a short warning naming the best band that still works."""
    if not fof2 or mhz <= 0.85 * fof2:
        return None
    lower = [b for b, f in reversed(NVIS_BANDS) if f <= 0.85 * fof2 and b != "160m"]
    state = "is marginal for NVIS" if mhz <= fof2 else "will skip over nearby stations (no NVIS)"
    return f"{mhz:g} MHz {state}: foF2 is {fof2:.1f} MHz" + (f". {lower[0]} should work." if lower else ". Even 80m may be weak; try 160m or VHF.")


def alerts(con, c, data, now=None):
    import watch
    r = data.get("station")
    if not r or not r.get("fof2"):
        return
    for n in hf_nets(now):
        a = advice(r["fof2"], n["mhz"])
        if a:
            when = datetime.fromisoformat(n["start"]).strftime("%-I:%M %p")
            watch.notify(c, f"iono:nvis:{n['name']}:{n['start']}", f"NVIS warning: {n['name']} at {when}", a + f" ({r['name']}, {r['age_min']} min ago)",
                         con, tags=["satellite_antenna"], kind="onair")


def main():
    d = get()
    r = d["station"]
    print(f"iono: {r['code'] if r else '-'} foF2 {r and r['fof2']} MUF {r and r['mufd']} ({r and r['age_min']} min old){' [backup]' if d['backup'] else ''}"
          f" | {d['summary']}" + (f" | errors: {d['errors']}" if d["errors"] else ""))
    if "--dry" not in sys.argv:
        alerts(db.connect(), cfg(), d)


if __name__ == "__main__":
    main()
