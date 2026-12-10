"""Live spots for the Bands tab: who is on the air right now.

Sources (both free, no key):
  - POTA activator spots (https://api.pota.app/spot/activator): Parks on the Air activations, newest first.
  - DX Summit cluster (https://www.dxsummit.fi/api/v1/spots): the DX cluster, human spots worldwide.
The app caches the result for 2 minutes; a failed source just leaves its part empty.
"""
import time

import requests

UA = {"User-Agent": "hamai/0.1 (personal ham radio news reader)"}
POTA = "https://api.pota.app/spot/activator"
DXSUMMIT = "https://www.dxsummit.fi/api/v1/spots?limit=150"
BANDS = [("160m", 1800, 2000), ("80m", 3500, 4000), ("60m", 5330, 5410), ("40m", 7000, 7300), ("30m", 10100, 10150),
         ("20m", 14000, 14350), ("17m", 18068, 18168), ("15m", 21000, 21450), ("12m", 24890, 24990), ("10m", 28000, 29700),
         ("6m", 50000, 54000), ("2m", 144000, 148000), ("70cm", 420000, 450000)]
ORDER = [b for b, _, _ in BANDS]


def band(khz):
    try:
        f = float(khz)
    except (TypeError, ValueError):
        return ""
    return next((b for b, lo, hi in BANDS if lo <= f <= hi), "")


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse_pota(rows):
    out = []
    for r in rows or []:
        if not isinstance(r, dict) or r.get("invalid"):
            continue
        f = _num(r.get("frequency"))
        out.append({"call": r.get("activator") or "", "khz": f, "band": band(f), "mode": (r.get("mode") or "").upper(),
                    "ref": r.get("reference") or "", "name": r.get("name") or r.get("parkName") or "",
                    "where": r.get("locationDesc") or "", "grid": r.get("grid6") or r.get("grid4") or "",
                    "time": (r.get("spotTime") or "")[:16], "spotter": r.get("spotter") or "", "note": r.get("comments") or ""})
    out.sort(key=lambda s: s["time"], reverse=True)
    return out


def parse_dxsummit(rows):
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        f = _num(r.get("frequency"))
        out.append({"call": r.get("dx_call") or "", "khz": f, "band": band(f), "country": r.get("dx_country") or "",
                    "time": (r.get("time") or "")[:16], "spotter": (r.get("de_call") or "").removesuffix("-@"), "note": r.get("info") or ""})
    out.sort(key=lambda s: s["time"], reverse=True)
    return out


def get():
    out = {"fetched": int(time.time()), "credit": "Spots: POTA (pota.app) and DX Summit (dxsummit.fi).",
           "pota": [], "dx": [], "bands": ORDER, "errors": []}
    for key, url, parse in (("pota", POTA, parse_pota), ("dx", DXSUMMIT, parse_dxsummit)):
        try:
            r = requests.get(url, headers=UA, timeout=20)
            r.raise_for_status()
            out[key] = parse(r.json())
        except Exception as ex:
            out["errors"].append(f"{key}: {type(ex).__name__}")
    return out


if __name__ == "__main__":
    import json
    d = get()
    print(json.dumps({k: (v[:5] if isinstance(v, list) and k in ("pota", "dx") else v) for k, v in d.items()}, indent=1))
