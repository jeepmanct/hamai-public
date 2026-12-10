#!/usr/bin/env python3
"""Evening read-later email: everything you tapped 🕒 on during the day, best first, in one message. Sending clears the queue
(the stories stay in the hub; search finds them). Nothing is sent when the queue is empty.

  later_digest.py            cron: 18:30 daily (via jobrun)
  later_digest.py --out x.eml  build and save instead of sending (the queue is left alone)
"""
import argparse
import datetime as dt
import html
import sys
import tomllib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

import db
import digest


def queue(con, limit=25):
    return con.execute("SELECT id,title,url,summary,snippet,source FROM items WHERE later=1 "
                       "ORDER BY importance+COALESCE(boost,0) DESC, published DESC LIMIT ?", (limit,)).fetchall()


def build(cfg, rows):
    today = dt.datetime.now(digest.LOCAL).strftime("%A, %B %-d")
    n = len(rows)
    msg = EmailMessage()
    msg["Subject"] = f"Read later: {n} saved for tonight · {today}"
    msg["From"] = f'HamAI <{digest.GOES_CFG["sender"]}>'
    msg["To"] = ", ".join(cfg["recipients"])
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="hamai.local")
    text = [f"You put {n} {'story' if n == 1 else 'stories'} aside today:\n"]
    body = [f'<p style="margin:0 0 14px;color:#344054">You put {n} {"story" if n == 1 else "stories"} aside today.</p>']
    for r in rows:
        blurb = r["summary"] or (r["snippet"] or "")[:200]
        text.append(f"{r['title']}\n  {blurb}\n  {r['source']}\n  {r['url']}\n")
        body.append(f'<p style="margin:0 0 16px"><a href="{html.escape(r["url"])}" style="font-weight:600;color:#1a1d23;text-decoration:none">'
                    f'{html.escape(r["title"])}</a><br><span style="color:#344054">{html.escape(blurb)}</span><br>'
                    f'<span style="color:#667085;font-size:12px">{html.escape(r["source"])}</span></p>')
    msg.set_content("\n".join(text))
    msg.add_alternative('<div style="font:15px/1.45 -apple-system,Segoe UI,sans-serif;max-width:620px;margin:auto">' + "".join(body) + "</div>",
                        subtype="html")
    return msg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    a = ap.parse_args()
    cfg = tomllib.load(open(db.ROOT / "config.toml", "rb"))
    digest.GOES_CFG = tomllib.load(open(digest.MAIL_DIR / "mail.conf", "rb"))
    con = db.connect()
    rows = queue(con)
    if not rows:
        print("read-later queue is empty; nothing sent")
        return
    msg = build(cfg, rows)
    if a.out:
        open(a.out, "wb").write(bytes(msg))
        print("saved", a.out)
        return
    digest.send(msg)
    con.executemany("UPDATE items SET later=0 WHERE id=?", [(r["id"],) for r in rows])
    con.commit()
    print(f"sent {len(rows)} read-later stories to {msg['To']}")


if __name__ == "__main__":
    sys.exit(main())
