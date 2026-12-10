"""Service credentials for ham services (QRZ.com for now), kept out of git in credentials.json (mode 600).

Set from Admin -> Service credentials. Secrets are never sent back to the browser: public() only says whether each is set.
  qrz_logbook_key  QRZ.com Logbook API key (qrz.com -> Logbook -> Settings). Read-only use here: download your log for "needed" flags.
  qrz_username / qrz_password  QRZ.com login, for callsign lookups (the XML service needs a QRZ XML subscription).
"""
import json
import os
import re
import xml.etree.ElementTree as ET

import requests

import db

PATH = db.ROOT / "credentials.json"
UA = "hamai/0.1"
FIELDS = {"qrz_logbook_key": True, "qrz_username": False, "qrz_password": True, "callsign": False}   # name -> secret?


def load():
    try:
        return json.loads(PATH.read_text())
    except (OSError, ValueError):
        return {}


def get(name):
    return load().get(name) or ""


def save(updates):
    """Blank or missing fields keep what is stored (so the form never has to show a secret); {"clear": [names]} removes some."""
    cur = load()
    for k, v in (updates or {}).items():
        if k in FIELDS and isinstance(v, str) and v.strip():
            v = v.strip()
            if len(v) > 200 or re.search(r"[\x00-\x1f]", v):
                raise ValueError(f"{k}: invalid value")
            cur[k] = v.upper() if k in ("callsign",) else v
    for k in (updates or {}).get("clear") or []:
        cur.pop(k, None)
    tmp = PATH.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cur, f, indent=1)
    os.replace(tmp, PATH)
    os.chmod(PATH, 0o600)
    return public()


def public():
    c = load()
    return {k: (bool(c.get(k)) if secret else c.get(k, "")) for k, secret in FIELDS.items()}


def test_qrz_logbook(key=None):
    """QRZ Logbook ACTION=STATUS: proves the key works without changing anything. -> {ok, detail}"""
    key = key or get("qrz_logbook_key")
    if not key:
        return {"ok": False, "detail": "No QRZ Logbook API key saved."}
    r = requests.post("https://logbook.qrz.com/api", data={"KEY": key, "ACTION": "STATUS"}, headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    p = dict(x.split("=", 1) for x in r.text.split("&") if "=" in x)
    if p.get("RESULT") == "OK":
        return {"ok": True, "detail": f"Logbook {p.get('CALLSIGN', '?')}: {p.get('COUNT', '?')} QSOs, {p.get('CONFIRMED', '?')} confirmed."}
    return {"ok": False, "detail": "QRZ said: " + (p.get("REASON") or r.text[:120])}


def test_qrz_xml(user=None, pw=None):
    """QRZ XML login: a session key back means the login (and an XML subscription) works. -> {ok, detail}"""
    user, pw = user or get("qrz_username"), pw or get("qrz_password")
    if not (user and pw):
        return {"ok": False, "detail": "No QRZ username and password saved."}
    r = requests.get("https://xmldata.qrz.com/xml/current/", params={"username": user, "password": pw, "agent": UA},
                     headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    ns = {"q": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {}
    find = (lambda t: root.findtext(f".//q:{t}", namespaces=ns)) if ns else (lambda t: root.findtext(f".//{t}"))
    if find("Key"):
        sub = find("SubExp") or ""
        return {"ok": True, "detail": "QRZ login works" + (f"; XML subscription: {sub}." if sub else ".")}
    return {"ok": False, "detail": "QRZ said: " + (find("Error") or "no session key")}
