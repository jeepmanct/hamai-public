#!/usr/bin/env python3
"""Email newsletters into News, read from a mailbox set aside for them.

  mailnews.py [--dry]     cron: hourly. Does nothing until inbox.toml and inbox-password.txt exist (see README).

Only senders listed in inbox.toml are read; everything else in the mailbox is ignored. The mailbox is opened read-only.
Links inside a newsletter are never stored or shown (they often carry your personal subscribe/unsubscribe codes): each
story links to the newsletter's public web page given in inbox.toml, and email addresses are removed from the text.
News is visible on share links, so do not list a paid newsletter you may not pass on.
"""
import email
import hashlib
import html
import imaplib
import re
import ssl
import sys
import time
import tomllib
from email import policy
from email.utils import parseaddr, parsedate_to_datetime

import db

CONF, PASSWORD = db.ROOT / "inbox.toml", db.ROOT / "inbox-password.txt"
DAYS, SNIP = 14, 600


def body_text(msg):
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        text = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b.*?</\1>", " ", text, flags=re.S | re.I)))
    return text


def scrub(text):
    text = re.split(r"(?i)\bunsubscribe\b|manage your (subscription|preferences)", text)[0] if len(text) > 400 else text
    text = re.sub(r"(?:https?://|www\.)\S+|\S+@\S+\.\w+", " ", text)
    return " ".join(text.split())


def item(msg, letters):
    """-> (source name, kind, entry) or None when the sender is not on the list."""
    sender = parseaddr(str(msg.get("From", "")))[1].lower()
    n = next((x for x in letters if sender == x["from"].lower()), None)
    subject = scrub(str(msg.get("Subject", "")))[:200]
    if not n or not subject:
        return None
    try:
        when = parsedate_to_datetime(str(msg["Date"])).strftime("%Y-%m-%dT%H:%M:%S%z")
    except (TypeError, ValueError):
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    uid = hashlib.sha256(str(msg.get("Message-ID") or subject + when).encode()).hexdigest()[:16]
    return n["name"], n.get("kind", "news"), (subject, f"{n['url'].split('#')[0]}#mail-{uid}", when, scrub(body_text(msg))[:SNIP])


def configured():
    return CONF.exists() and PASSWORD.exists()


def main(dry=False):
    if not configured():
        print("mail newsletters: not set up (inbox.toml and inbox-password.txt)")
        return
    import collector
    cfg = tomllib.load(open(CONF, "rb"))
    letters = [n for n in cfg.get("newsletter", []) if n.get("from") and n.get("name") and str(n.get("url", "")).startswith("https://")]
    since = time.strftime("%d-%b-%Y", time.gmtime(time.time() - DAYS * 86400))
    found = {}
    with imaplib.IMAP4_SSL(cfg.get("imap_host", "imap.mail.me.com"), ssl_context=ssl.create_default_context(), timeout=40) as box:
        box.login(cfg["username"], PASSWORD.read_text().strip())
        box.select(cfg.get("folder", "INBOX"), readonly=True)
        for n in letters:
            ok, data = box.search(None, "SINCE", since, "FROM", '"' + n["from"].replace('"', "") + '"')
            for num in data[0].split()[-20:] if ok == "OK" else []:
                ok, parts = box.fetch(num, "(BODY.PEEK[])")
                if ok != "OK" or not isinstance(parts[0], tuple):
                    continue
                got = item(email.message_from_bytes(parts[0][1], policy=policy.default), letters)
                if got:
                    found.setdefault(got[:2], []).append(got[2])
    con = db.connect()
    now = int(time.time())
    for (name, kind), entries in found.items():
        if dry:
            print(name, [e[0] for e in entries])
            continue
        added = collector.store(con, name, kind, entries, now)
        collector.record(con, name, kind, now, count=len(entries), new=added)
        print(f"{name}: {len(entries)} emails, {added} new")
    print(f"mail newsletters: {len(letters)} listed, {sum(map(len, found.values()))} emails read")


if __name__ == "__main__":
    main("--dry" in sys.argv)
