#!/usr/bin/env python3
"""Can you work them from here? Beam heading, distance and a live band estimate for each DXpedition on the On the air tab.

  dxpath.py            print the estimate for the DXpeditions on the air now

How it works:
  - Where they are: the call sign's DXCC entity from cty.dat (country-files.com, AD1C; free, refreshed weekly into
    ~/.cache/hamai/cty.dat). Exact calls (=VK9NA) win over the longest matching prefix.
  - From where: qth_lat / qth_lon in config.toml.
  - Path MUF: the path is cut into hops of at most 4000 km; at the middle of each hop the nearest live ionosonde
    (KC2G / GIRO, read within the last 2 hours, at most 2000 km away) gives MUF(3000), scaled down for hops shorter than
    3000 km. The weakest hop sets the path MUF. Hops with no ionosonde nearby (mid-ocean, polar) are left out and the
    estimate is marked 'partial'; with fewer than half the hops measured there is no estimate.
  - 160m and 80m are counted closed while any part of the path is in daylight (D-layer absorption).
  - A band counts as open when it is below the path MUF. This is the F-layer ceiling only: it says nothing about
    absorption on the low bands at midday, noise, or the DXpedition's pileup.
"""
import math
import re
import time
from pathlib import Path

import requests

import region


UA = {"User-Agent": "hamai/0.1 (personal ham radio news reader)"}
CTY_URL = "https://www.country-files.com/cty/cty.dat"
CTY = Path.home() / ".cache" / "hamai" / "cty.dat"
CTY_MAX_AGE = 7 * 86400
HOME = region.HOME
HOP_KM, NEAR_KM, FRESH_MIN = 4000, 2000, 120
BANDS = [("160m", 1.83), ("80m", 3.6), ("40m", 7.1), ("30m", 10.12), ("20m", 14.1), ("17m", 18.1), ("15m", 21.1), ("12m", 24.9), ("10m", 28.3), ("6m", 50.1)]
ORDER = [b for b, _ in BANDS]
R = 6371.0


# ---- cty.dat ----
def load_cty(text=None):
    """cty.dat text -> (exact {call: entity}, prefixes {prefix: entity}); entity = {name, cont, lat, lon} (lon east-positive)."""
    if text is None:
        text = cty_text()
    exact, pref = {}, {}
    for block in text.split(";"):
        lines = block.strip().split("\n", 1)
        head = lines[0].split(":")
        if len(head) < 8:
            continue
        try:
            ent = {"name": head[0].strip(), "cont": head[3].strip(), "lat": float(head[4]), "lon": -float(head[5])}   # cty.dat uses west-positive
        except ValueError:
            continue
        body = (lines[1] if len(lines) > 1 else "") + "," + head[7].strip().lstrip("*")
        for p in body.replace("\n", "").split(","):
            p = p.strip()
            if not p:
                continue
            m = re.match(r"(=?)([A-Z0-9/]+)", p.upper())
            if not m:
                continue
            e = ent
            ll = re.search(r"<(-?[\d.]+)/(-?[\d.]+)>", p)      # per-prefix location override
            if ll:
                e = {**ent, "lat": float(ll.group(1)), "lon": -float(ll.group(2))}
            (exact if m.group(1) else pref)[m.group(2)] = e
    return exact, pref


def cty_text():
    CTY.parent.mkdir(parents=True, exist_ok=True)
    if not CTY.exists() or time.time() - CTY.stat().st_mtime > CTY_MAX_AGE:
        try:
            r = requests.get(CTY_URL, headers=UA, timeout=30)
            r.raise_for_status()
            if "Monaco" in r.text:
                CTY.write_text(r.text)
        except Exception:
            if not CTY.exists():
                raise
    return CTY.read_text(errors="replace")


SUFFIX = {"P", "M", "MM", "AM", "QRP", "A", "B", "LH", "R", "J"}


def locate(call, cty):
    """Call sign -> entity dict or None. 'KH8/W1XYZ' and 'W1XYZ/KH8' use KH8; '/P', '/MM' and similar suffixes are ignored."""
    exact, pref = cty
    call = call.upper().strip()
    if call in exact:
        return exact[call]
    parts = [p for p in call.split("/") if p and p not in SUFFIX and not p.isdigit()]
    if not parts:
        return None
    base = min(parts, key=len) if len(parts) > 1 else parts[0]   # the short part of a portable call is the prefix
    for n in range(len(base), 0, -1):
        if base[:n] in pref:
            return pref[base[:n]]
    return None


# ---- geometry ----
def gc(a, b):
    """(km, bearing from a in degrees) along the short great circle."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = 2 * math.asin(math.sqrt(math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2))
    brg = math.degrees(math.atan2(math.sin(lo2 - lo1) * math.cos(la2), math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)))
    return d * R, (brg + 360) % 360


def along(a, brg, km):
    """The point km along the great circle from a on bearing brg."""
    la, lo, t, d = math.radians(a[0]), math.radians(a[1]), math.radians(brg), km / R
    la2 = math.asin(math.sin(la) * math.cos(d) + math.cos(la) * math.sin(d) * math.cos(t))
    lo2 = lo + math.atan2(math.sin(t) * math.sin(d) * math.cos(la), math.cos(d) - math.sin(la) * math.sin(la2))
    return math.degrees(la2), (math.degrees(lo2) + 540) % 360 - 180


def control_points(a, b):
    km, brg = gc(a, b)
    n = max(1, math.ceil(km / HOP_KM))
    return [along(a, brg, km * (2 * k + 1) / (2 * n)) for k in range(n)], km / n


# ---- ionosondes ----
def sondes(stations, now=None):
    import iono
    out = []
    for x in stations:
        s = x.get("station") or {}
        if x.get("mufd") and x.get("fof2") and iono.age_min(x.get("time"), now) <= FRESH_MIN:
            try:
                out.append({"code": s.get("code"), "name": s.get("name"), "lat": float(s["latitude"]), "lon": (float(s["longitude"]) + 540) % 360 - 180,
                            "mufd": float(x["mufd"]), "fof2": float(x["fof2"])})
            except (KeyError, TypeError, ValueError):
                pass
    return out


def hop_muf(s, hop_km):
    """MUF for one hop of hop_km from a station's foF2 and MUF(3000): about foF2 straight up, MUF(3000) at 3000 km and beyond."""
    if hop_km >= 3000:
        return s["mufd"]
    return s["fof2"] + (s["mufd"] - s["fof2"]) * math.sin(math.pi / 2 * hop_km / 3000)


def their_bands(info):
    """'80-10m' / '160-6m' / '40, 20, 15m' in the NG3K note -> set of bands, or None when the note does not say."""
    m = re.search(r"\b(160|80|60|40|30|20|17|15|12|10|6)\s*-\s*(160|80|60|40|30|20|17|15|12|10|6)\s*m\b", info or "")
    if m:
        hi, lo = sorted((int(m.group(1)), int(m.group(2))), reverse=True)
        return {b for b in ORDER if lo <= int(b[:-1]) <= hi}
    m = re.findall(r"\b(160|80|40|30|20|17|15|12|10|6)(?=\s*(?:,|/|and|m\b))", info or "")
    return {x + "m" for x in m} if len(m) >= 2 and re.search(r"\d\s*m\b", info) else None


def sun_up(lat, lon, t=None):
    """True when the sun is above the horizon at (lat, lon) at unix time t (good to a degree or so)."""
    t = time.time() if t is None else t
    d = (t / 86400.0) - 10957.5                        # days since 2000-01-01 12:00 UTC
    g, q = math.radians(357.529 + 0.98560028 * d), 280.459 + 0.98564736 * d
    lam = math.radians(q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.00000036 * d)
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ra = math.degrees(math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam)))
    gmst = (280.46061837 + 360.98564736629 * d) % 360
    ha = math.radians((gmst + lon - ra + 540) % 360 - 180)
    la = math.radians(lat)
    return math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha) > 0


LOW = {"160m", "80m"}    # D-layer absorption closes these along any sunlit stretch of a long path


def path(home, ent, stations, info="", now=None):
    km, brg = gc(home, (ent["lat"], ent["lon"]))
    pts, hop_km = control_points(home, (ent["lat"], ent["lon"]))
    used, mufs = [], []
    for p in pts:
        best = min(((gc(p, (s["lat"], s["lon"]))[0], s) for s in stations), key=lambda x: x[0], default=None)
        if best and best[0] <= NEAR_KM:
            mufs.append(hop_muf(best[1], hop_km))
            if best[1]["code"] not in [u["code"] for u in used]:
                used.append({"code": best[1]["code"], "name": best[1]["name"]})
    enough = len(mufs) * 2 >= len(pts)                # at least half the hops measured; otherwise say nothing about the path
    muf = min(mufs) if mufs and enough else None
    lit = any(sun_up(la, lo, now) for la, lo in pts + [home, (ent["lat"], ent["lon"])])
    tb = their_bands(info)
    bands = []
    for b, f in BANDS:
        if tb is not None and b not in tb:
            continue
        if muf is None:
            bands.append({"band": b, "open": None})
        elif b in LOW and lit and f <= muf:
            bands.append({"band": b, "open": False, "why": "daylight on the path"})
        else:
            bands.append({"band": b, "open": f <= muf})
    opened = [x["band"] for x in bands if x["open"]]
    return {"km": round(km), "bearing": round(brg), "long_path": round((brg + 180) % 360), "hops": len(pts), "muf": round(muf, 1) if muf else None,
            "coverage": "none" if muf is None else "full" if len(mufs) == len(pts) else "partial", "ionosondes": used if muf else [], "daylight": lit,
            "bands": bands, "best": opened[-1] if opened else None, "their_bands": sorted(tb, key=ORDER.index) if tb else None}


def key(d):
    return f"{d.get('call', '')}|{d.get('start', '')}"


def get(dxpeditions, home=None, now=None):
    """[dxpedition] (from onair.get) -> {"CALL|start": path estimate}. Only the ones on the air now get a band estimate (it is for the ionosphere right now)."""
    import iono
    out = {"fetched": int(time.time()), "home": list(home or HOME), "paths": {}, "errors": [],
           "credit": "Locations: cty.dat (AD1C, country-files.com). Ionosondes: GIRO via KC2G."}
    try:
        cty = load_cty()
    except Exception as ex:
        out["errors"].append(f"cty: {type(ex).__name__}")
        return out
    try:
        st = sondes(iono.fetch(), now)
    except Exception as ex:
        st = []
        out["errors"].append(f"kc2g: {type(ex).__name__}")
    home = home or HOME
    for d in dxpeditions:
        ent = locate(d.get("call", ""), cty)
        if not ent:
            continue
        p = path(home, ent, st if d.get("live") else [], d.get("info", ""), now)
        out["paths"][key(d)] = {"entity": ent["name"], "cont": ent["cont"], **p}
    return out


def home_qth():
    import iono
    c = iono.cfg()
    try:
        return float(c["qth_lat"]), float(c["qth_lon"])
    except (KeyError, TypeError, ValueError):
        return HOME


def main():
    import onair
    d = onair.get()
    res = get(d["dxpeditions"], home_qth())
    for x in d["dxpeditions"]:
        p = res["paths"].get(key(x))
        if not p:
            print(f"{x['call']:10} {x['where'][:24]:24} (not located)")
            continue
        op = ",".join(b["band"] for b in p["bands"] if b["open"]) or "-"
        print(f"{x['call']:10} {p['entity'][:24]:24} {p['km']:>6} km  {p['bearing']:>3}°  MUF {p['muf'] or '-':>5}  {p['coverage']:8} open: {op}"
              + ("" if x.get("live") else "  (not on yet)"))
    if res["errors"]:
        print("errors:", res["errors"])


if __name__ == "__main__":
    main()
