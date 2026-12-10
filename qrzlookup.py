"""Callsign lookup through the QRZ.com XML service (needs the QRZ username and password saved in Admin, and an XML subscription).

lookup("W1AW") -> {"ok": True, "call", "name", "where", "grid", "class", "licensed", "expires", "url", "image", "qsl", "lotw", "eqsl", "mail",
                   "page"} or {"ok": False, "error"}.
Street address, e-mail and phone are deliberately left out. Results are cached for 6 hours; the QRZ session key is reused until QRZ
says it timed out. Callers must be the owner (the route checks), since each lookup uses the owner's subscription.
"""
import re
import threading
import time
import xml.etree.ElementTree as ET

import requests

import creds

URL = "https://xmldata.qrz.com/xml/current/"
CALL_RE = re.compile(r"^[A-Z0-9]{1,3}[0-9][A-Z0-9]{0,4}[A-Z](/[A-Z0-9]{1,4})?$|^[A-Z0-9]{1,4}/[A-Z0-9]{3,7}$")
TTL = 6 * 3600
LOCK = threading.Lock()
_session = {"key": "", "ts": 0}
_cache = {}


def _xml(params):
    r = requests.get(URL, params=params, headers={"User-Agent": creds.UA}, timeout=20)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    for el in root.iter():                                  # drop the namespace so tags are plain
        el.tag = el.tag.split("}")[-1]
    return root


def _login():
    user, pw = creds.get("qrz_username"), creds.get("qrz_password")
    if not (user and pw):
        raise RuntimeError("Save your QRZ username and password in Admin first.")
    root = _xml({"username": user, "password": pw, "agent": creds.UA})
    key = root.findtext(".//Key")
    if not key:
        raise RuntimeError("QRZ login failed: " + (root.findtext(".//Error") or "no session key"))
    _session.update(key=key, ts=time.time())
    return key


def _fetch(call):
    for attempt in (0, 1):
        key = _session["key"] if _session["key"] and time.time() - _session["ts"] < 20 * 3600 else _login()
        root = _xml({"s": key, "callsign": call})
        err = root.findtext(".//Error") or ""
        if "timeout" in err.lower() or "invalid session" in err.lower():
            _session["key"] = ""
            continue
        return root, err
    raise RuntimeError("QRZ session kept timing out.")


def shape(root, call):
    g = lambda t: (root.findtext(f".//Callsign/{t}") or "").strip()
    name = " ".join(x for x in (g("fname"), g("name")) if x)
    where = ", ".join(x for x in (g("addr2"), g("state"), g("country")) if x)
    return {"ok": True, "call": g("call") or call, "name": name, "where": where, "grid": g("grid"), "class": g("class"),
            "licensed": g("efdate"), "expires": g("expdate"), "url": g("url"), "image": g("image"), "qsl": g("qslmgr"),
            "lotw": g("lotw") == "1", "eqsl": g("eqsl") == "1", "mail": g("mqsl") == "1",
            "page": "https://www.qrz.com/db/" + call, "bio": bool(g("bio"))}


def lookup(call):
    call = (call or "").strip().upper()
    if not CALL_RE.match(call):
        return {"ok": False, "error": "That does not look like a callsign."}
    with LOCK:
        hit = _cache.get(call)
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
        try:
            root, err = _fetch(call)
        except Exception as ex:
            return {"ok": False, "error": str(ex) if isinstance(ex, RuntimeError) else f"Could not reach QRZ ({type(ex).__name__})."}
        if root.find(".//Callsign") is None:
            res = {"ok": False, "error": err or "No such callsign on QRZ.", "page": "https://www.qrz.com/db/" + call}
        else:
            res = shape(root, call)
        if len(_cache) > 500:
            _cache.clear()
        _cache[call] = (time.time(), res)
        return res
