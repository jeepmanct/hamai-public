#!/usr/bin/env python3
"""Paywall awareness for story cards (list in paywalls.json, edit by hand).

  is_paywalled(url, source)  True when the link is on a listed site (or comes from a listed Google-News-style source)
  annotate(items)            sets i["paywall"]; when the story has a free sibling in its dedupe group, sets i["free"] = {title,url,source}
  penalty(i)                 sorting nudge for Top: a locked story with no free copy sorts below an equal free one
"""
import json
import time
from urllib.parse import urlparse

import db

PATH = db.ROOT / "paywalls.json"
_cache = {"mtime": 0, "hosts": set(), "sources": set()}


def _load():
    try:
        m = PATH.stat().st_mtime
        if m != _cache["mtime"]:
            d = json.loads(PATH.read_text())
            _cache.update(mtime=m, hosts={h.lower() for h in d.get("hosts", [])}, sources=set(d.get("sources", [])))
    except (OSError, ValueError):
        pass
    return _cache


def is_paywalled(url, source=""):
    c = _load()
    if source in c["sources"]:
        return True
    host = (urlparse(url or "").hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in c["hosts"])


def annotate(items):
    """items: card dicts with url, source and also=[{title,url,source}]. Adds paywall (bool) and free (a free sibling or None)."""
    for i in items:
        i["paywall"] = is_paywalled(i.get("url"), i.get("source"))
        i["free"] = None
        if i["paywall"]:
            for a in i.get("also") or []:
                if not is_paywalled(a.get("url"), a.get("source")):
                    i["free"] = {"title": a["title"], "url": a["url"], "source": a["source"]}
                    break
    return items


PENALTY = 0.75     # about three quarters of a star: breaks ties toward free links without hiding big stories


def penalty(i):
    return PENALTY if i.get("paywall") and not i.get("free") else 0.0
