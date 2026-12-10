#!/usr/bin/env python3
"""Poll the Claude status page for the Claude API only (hamai's summaries and scoring call api.anthropic.com), and your
WebSDR (OpenWebRX+ /metrics.json: up/down and how many people are listening); push to ntfy when either reports trouble (and when
it clears). claude.ai, apps, Console and cloud-platform incidents are ignored.

  status.py [--dry]    cron: every 5 minutes
Statuspage-style JSON. An alert needs the problem on two
polls in a row (about 10 minutes) so brief blips stay quiet. The panel shows the same data as a strip in the header.
"""
import sys
import time
import tomllib

import requests

import db
import watch

UA = {"User-Agent": "hamai-status/0.1"}
PAGES = {   # name -> (summary url, human page, component name prefix to follow)
    "Claude API": ("https://status.claude.com/api/v2/summary.json", "https://status.claude.com", "Claude API"),
}
WEBSDR_NAME = "WebSDR"   # set websdr_url (and websdr_name) in config.toml to watch your club's WebSDR
RANK = {"none": 0, "minor": 1, "major": 2, "critical": 3}
COMPONENT = {   # component status -> (indicator, description)
    "operational": ("none", "Operational"),
    "degraded_performance": ("minor", "Degraded performance"),
    "under_maintenance": ("minor", "Under maintenance"),
    "partial_outage": ("major", "Partial outage"),
    "major_outage": ("critical", "Major outage"),
}


def parse_component(d, prefix):
    """Statuspage summary JSON -> (indicator, description, detail) for the one component whose name starts with prefix."""
    comp = next((c for c in d.get("components", []) if (c.get("name") or "").startswith(prefix)), None)
    if comp is None:
        raise ValueError(f"no component named {prefix!r}")
    ind, desc = COMPONENT.get(comp.get("status"), ("minor", str(comp.get("status"))))
    inc = [i["name"] for i in d.get("incidents", []) if i.get("status") != "resolved"
           and any(c.get("id") == comp["id"] for c in i.get("components", []))]
    for i in d.get("incidents", []):     # an incident on the API can name a worse impact than the component shows yet
        if i["name"] in inc and RANK.get(i.get("impact"), 0) > RANK[ind]:
            ind = i["impact"]
    return ind, desc, "; ".join(inc[:2])


def parse_websdr(metrics, status=None):
    """OpenWebRX metrics.json (+ status.json) -> (indicator, description, detail). Up = answers with a users count."""
    users = int(((metrics or {}).get("openwebrx") or {}).get("users", 0))
    cap = (status or {}).get("max_clients")
    spots = (((metrics or {}).get("pskreporter") or {}).get("spots") or {}).get("count")
    desc = f"Up · {users} listener{'' if users == 1 else 's'}" + (f" of {cap}" if cap else "")
    detail = ", ".join(x for x in [f"OpenWebRX {status['version']}" if status and status.get("version") else "",
                                    f"{spots:,} spots sent to PSK Reporter since restart" if spots else ""] if x)
    return "none", desc, detail


def poll_websdr(url):
    try:
        r = requests.get(url.rstrip("/") + "/metrics.json", headers=UA, timeout=15)
        r.raise_for_status()
        m = r.json()
    except requests.RequestException as ex:
        return "critical", "Not responding", f"{type(ex).__name__} from {url}"
    except ValueError:
        return "major", "Answering, but not OpenWebRX", "metrics.json was not JSON"
    try:
        st = requests.get(url.rstrip("/") + "/status.json", headers=UA, timeout=15).json()
    except Exception:
        st = None
    return parse_websdr(m, st)


def poll_statuspage(url, prefix):
    return parse_component(requests.get(url, headers=UA, timeout=20).json(), prefix)


def main():
    dry = "--dry" in sys.argv
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    con = db.connect()
    now = int(time.time())
    jobs = {n: (lambda u=u, x=x: poll_statuspage(u, x)) for n, (u, _, x) in PAGES.items()}
    pages = {n: p for n, (_, p, _) in PAGES.items()}
    wurl, wname = cfg.get("websdr_url", ""), cfg.get("websdr_name", WEBSDR_NAME)
    if wurl:
        jobs[wname] = lambda: poll_websdr(wurl)
        pages[wname] = wurl
    for name, fn in jobs.items():
        try:
            ind, desc, detail = fn()
        except Exception as ex:
            print(f"{name}: poll failed ({ex})", file=sys.stderr)
            con.execute("UPDATE status SET checked=? WHERE provider=?", (now, name))   # keep the last known state
            continue
        old = con.execute("SELECT indicator, streak FROM status WHERE provider=?", (name,)).fetchone()
        streak = (old["streak"] + 1 if old and old["indicator"] == ind else 1) if ind != "none" else 0
        con.execute("INSERT OR REPLACE INTO status VALUES(?,?,?,?,?,?,?)", (name, ind, desc, detail, pages[name], now, streak))
        con.commit()
        key = f"status:{name}"
        alerted = con.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        print(f"{name}: {ind} ({desc})")
        if dry:
            continue
        if ind != "none" and streak >= 2 and (not alerted or RANK.get(ind, 1) > RANK.get(alerted[0], 1)):
            watch.notify(cfg, f"{key}:{ind}:{now // 21600}", f"{name} status: {desc}", detail or "See the status page.", con,
                         tags=["rotating_light"])
            con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, ind))
        elif ind == "none" and alerted:
            watch.notify(cfg, f"{key}:clear:{now // 3600}", f"{name} recovered", "Answering again." if name == WEBSDR[0] else "Status page reports all systems operational.", con,
                         tags=["white_check_mark"])
            con.execute("DELETE FROM meta WHERE k=?", (key,))
        con.commit()


if __name__ == "__main__":
    main()
