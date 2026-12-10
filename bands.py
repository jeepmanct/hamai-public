"""Band conditions for the Bands tab: HF band forecast, VHF openings and solar/geomagnetic numbers.

Sources (both free, no key):
  - N0NBH's HamQSL solar XML (https://www.hamqsl.com/solarxml.php): solar flux, sunspots, A/K index, X-ray,
    solar wind, calculated HF day/night conditions per band group, VHF phenomena. Credit N0NBH when shown.
  - NOAA SWPC planetary K index, 3-hourly (https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json): last 3 days.
  - NOAA SWPC space weather scales (noaa-scales.json) and K index forecast (noaa-planetary-k-index-forecast.json):
    the R / S / G levels now and the next 3 days.
The app caches the result (30 min); a failed source just leaves its part empty.
"""
import time
import xml.etree.ElementTree as ET

import requests

UA = {"User-Agent": "hamai/0.1 (personal ham radio news reader)"}
HAMQSL = "https://www.hamqsl.com/solarxml.php"
KP = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
SCALES = "https://services.swpc.noaa.gov/products/noaa-scales.json"
KP_FORECAST = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index-forecast.json"
NUMBERS = [("solarflux", "Solar flux (SFI)"), ("sunspots", "Sunspots"), ("aindex", "A index"), ("kindex", "K index"),
           ("xray", "X-ray"), ("solarwind", "Solar wind (km/s)"), ("magneticfield", "Bz (nT)"), ("protonflux", "Proton flux"),
           ("aurora", "Aurora"), ("geomagfield", "Geomagnetic field"), ("signalnoise", "Signal noise"), ("muf", "MUF")]


def parse_hamqsl(text):
    """HamQSL XML -> {updated, numbers: [[label, value]], hf: [{band, day, night}], vhf: [{name, where, state}]}."""
    sd = ET.fromstring(text.strip()).find("solardata")
    val = lambda tag: " ".join((sd.findtext(tag) or "").split())
    nums = [[label, val(tag)] for tag, label in NUMBERS if val(tag) and val(tag).lower() not in ("norpt", "no report")]
    hf = {}
    for b in sd.iter("band"):
        hf.setdefault(b.get("name"), {"band": b.get("name")})[b.get("time")] = (b.text or "").strip()
    vhf = [{"name": p.get("name"), "where": (p.get("location") or "").replace("_", " "), "state": (p.text or "").strip()}
           for p in sd.iter("phenomenon")]
    return {"updated": val("updated"), "numbers": nums, "hf": list(hf.values()), "vhf": vhf}


def parse_kp(rows):
    """NOAA rows -> [[iso time, Kp float]] for the last 3 days. Accepts the list-of-lists (header row first) or list-of-dicts shapes."""
    out = []
    for r in rows:
        if isinstance(r, dict):
            t, k = r.get("time_tag"), r.get("Kp", r.get("kp_index"))
        elif isinstance(r, list) and len(r) >= 2:
            t, k = r[0], r[1]
        else:
            continue
        try:
            out.append([str(t).replace(" ", "T")[:16], float(k)])
        except (TypeError, ValueError):
            continue   # the header row
    return out[-24:]


def parse_scales(d):
    """NOAA scales -> {now: {R, S, G}, days: [{date, g, r_minor, r_major, s}]}. Key "0" is now, "1".."3" are forecast days (UTC)."""
    cur = d.get("0") or {}
    now = {k: str((cur.get(k) or {}).get("Scale") or "0") for k in "RSG"}
    days = []
    for key in ("1", "2", "3"):
        x = d.get(key)
        if not x:
            continue
        r, s, g = (x.get(k) or {} for k in "RSG")
        days.append({"date": str(x.get("DateStamp") or ""), "g": str(g.get("Scale") or "0"), "r_minor": str(r.get("MinorProb") or ""),
                     "r_major": str(r.get("MajorProb") or ""), "s": str(s.get("Prob") or "")})
    return {"now": now, "days": days}


def parse_kp_max(rows):
    """NOAA K index forecast rows -> {date: highest estimated or predicted Kp that UTC day}."""
    out = {}
    for r in rows:
        if not isinstance(r, dict) or r.get("observed") == "observed":
            continue
        try:
            day, k = str(r["time_tag"])[:10], float(r["kp"])
        except (KeyError, TypeError, ValueError):
            continue
        out[day] = max(k, out.get(day, 0.0))
    return out


def get():
    out = {"fetched": int(time.time()), "credit": "Band and solar data: N0NBH (hamqsl.com) and NOAA SWPC.",
           "updated": "", "numbers": [], "hf": [], "vhf": [], "kp": [], "scales": {}, "errors": []}
    try:
        r = requests.get(HAMQSL, headers=UA, timeout=20)
        r.raise_for_status()
        out.update(parse_hamqsl(r.text))
    except Exception as ex:
        out["errors"].append(f"hamqsl: {type(ex).__name__}")
    try:
        r = requests.get(KP, headers=UA, timeout=20)
        r.raise_for_status()
        out["kp"] = parse_kp(r.json())
    except Exception as ex:
        out["errors"].append(f"noaa: {type(ex).__name__}")
    try:
        r = requests.get(SCALES, headers=UA, timeout=20)
        r.raise_for_status()
        out["scales"] = parse_scales(r.json())
    except Exception as ex:
        out["errors"].append(f"noaa scales: {type(ex).__name__}")
    if out["scales"]:
        try:
            r = requests.get(KP_FORECAST, headers=UA, timeout=20)
            r.raise_for_status()
            top = parse_kp_max(r.json())
            for day in out["scales"]["days"]:
                day["kp_max"] = top.get(day["date"])
        except Exception as ex:
            out["errors"].append(f"noaa forecast: {type(ex).__name__}")
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(get(), indent=1))
