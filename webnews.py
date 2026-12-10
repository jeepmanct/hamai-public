"""News from ham sites that publish no feed: SolarHam, the 425 DX News bulletin and the ARRL Letter (each bulletin
split into its separate stories), and FCC amateur radio documents from the Federal Register's public API.

Listed under web_sources in sources.json as {name, parser, url, kind, every}. collector.py calls fetch(); each parser
returns (title, url, ISO date, snippet) tuples. A page that yields nothing is reported as an error, so a layout change
shows up as a failing source. Only sites that serve automated readers are here; ones that refuse them stay in the
Ham links tab.
"""
import html
import re
import time
import urllib.parse as up
from datetime import datetime

import requests

import json

UA = {"User-Agent": "hamai/0.1 (personal ham radio news reader)"}
SNIP = 600


def _text(s):
    s = re.sub(r"<(script|style)\b.*?</\1>|<!--.*?-->", " ", s, flags=re.S | re.I)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s)).split())


def _date(s, fmt, clock="00:00"):
    try:
        return datetime.strptime(s, fmt).strftime("%Y-%m-%d") + f"T{clock}:00Z"
    except ValueError:
        return ""


def parse_solarham(page, url):
    """One news page holding many entries; each gets its own address from its time stamp."""
    out = []
    for block in page.split("News ENTRY START")[1:]:
        block = block.split("News ENTRY END")[0]
        m = re.search(r'<font size="5"[^>]*>(.*?)</font>.*?([A-Z][a-z]+ \d{1,2}, \d{4}) @ (\d{1,2}:\d{2}) UTC(.*)', block, re.S)
        if not m:
            continue
        title, day, clock, body = _text(m[1]), m[2], m[3].zfill(5), m[4]
        iso = _date(day, "%B %d, %Y", clock)
        if title and iso:
            body = re.split(r"Back to Home", _text(body))[0].strip()
            out.append((f"{title} ({day.split(',')[0]})", f"{url}#{re.sub(r'[^0-9]', '', iso[:16])}", iso, body[:SNIP]))
    return out


def parse_425dxn(page, url):
    """The 425eng Google Group's conversation list."""
    out = {}
    pat = r'href="\./g/425eng/c/([\w-]+)"><div class="[\w-]+"><span class="[\w-]+">(.*?)</span></div><div class="[\w-]+">(.*?)</div>'
    for tid, title, snip in re.findall(pat, page, re.S):
        title, snip = _text(title), _text(snip)
        m = re.search(r"\b(\d{1,2} [A-Z][a-z]+ \d{4})\b", snip)
        iso = _date(m[1], "%d %B %Y") if m else ""
        if title and iso and "[Calendar]" not in title:   # no date: not a bulletin; the calendar post repeats each issue
            out[tid] = (f"{title}, {m[1]}", up.urljoin(url, f"/g/425eng/c/{tid}"), iso, re.sub(r"[=*]{3,}", " ", snip)[:SNIP])
    return list(out.values())


def letter_issues(page):
    """Issue dates linked from the ARRL Letter page, newest first."""
    return sorted(set(re.findall(r"arrlletterissue\?issue=(\d{4}-\d{2}-\d{2})", page)), reverse=True)


def letter_item(day, page, url):
    body = _text(page)
    i = body.find("In this Issue")
    d = datetime.strptime(day, "%Y-%m-%d")
    return (f"The ARRL Letter, {d:%B} {d.day}, {d.year}", up.urljoin(url, f"/arrlletterissue?issue={day}"), f"{day}T00:00:00Z",
            (body[i:] if i >= 0 else body)[:SNIP])


def _lines(page):
    """Page -> plain text that keeps line breaks."""
    s = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>|</div>|</p>", "\n", s, flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", s)).replace("\xa0", " ").replace("\r", "")


def split_425(page, url, iso, issue):
    """One bulletin page -> one entry per prefix paragraph ("D4     - Ivo is now active ...")."""
    text = _lines(page)
    start = text.find("4 2 5  D X")
    if start < 0:
        start = max(0, text.find("DX  INFORMATION"))
    items, cur = [], None
    for line in text[start:].split("\n"):
        m = re.match(r"([A-Z0-9]{1,4}(?:/[A-Z0-9]{1,4})?) +- +(\S.*)", line)
        if m:
            cur = [m[1], [m[2]]]
            items.append(cur)
        elif cur and line.startswith("    ") and line.strip():
            cur[1].append(line.strip())
        elif line.strip():
            if items and re.match(r"\S.*(--->|===)", line):
                break   # the sections after the news (contest announcements, QSL notes) are not stories
            cur = None
    out, seen = [], {}
    for prefix, parts in items:
        body = ""
        for part in parts:   # the bulletin is justified: rejoin words hyphenated across lines, then squeeze the spacing
            body = body[:-1] + part if re.search(r"[a-z]-$", body) and part[:1].islower() else f"{body} {part}"
        body = " ".join(re.sub(r"\[425DXN[^\]]*\]", "", body).split()).replace(" ,", ",")
        first = re.split(r"(?<=[a-z0-9)]\.) (?=[A-Z])", body)[0]
        if len(first) > 130:
            first = first[:130].rsplit(" ", 1)[0] + "..."
        seen[prefix] = seen.get(prefix, 0) + 1
        anchor = prefix.replace("/", "-") + (f"-{seen[prefix]}" if seen[prefix] > 1 else "")
        out.append((f"DX {prefix}: {first}", f"{url}#{anchor}", iso, f"425 DX News {issue}. {body}"[:SNIP]))
    return out


def split_letter(page, url, iso):
    """One ARRL Letter issue -> one entry per headline."""
    heads = list(re.finditer(r'<h1[^>]*class="last-child"[^>]*>(.*?)</h1>', page, re.S))
    out = []
    for i, m in enumerate(heads):
        title = _text(m[1])
        if not title or re.match(r"(In this Issue|Upcoming |Save the Date)", title, re.I):
            continue
        body = _text(page[m.end():heads[i + 1].start() if i + 1 < len(heads) else m.end() + 6000])
        if len(body) < 120:
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60]
        out.append((title, f"{url}#{slug}", iso, body[:SNIP]))
    return out


AMATEUR = re.compile(r"amateur (radio|service|station|licens|operator)|\bpart 97\b|ham radio", re.I)


def parse_fedreg(raw, every=False):
    """Federal Register API reply -> entries. every: the query already limits to Part 97, so keep all; else the title or
    abstract has to mention the amateur service (the search matches anywhere in a long document)."""
    out = []
    for r in json.loads(raw).get("results") or []:
        title, link, day = r.get("title") or "", r.get("html_url") or "", r.get("publication_date") or ""
        about = r.get("abstract") or ""
        if title and link and day and (every or AMATEUR.search(f"{title} {about}")):
            out.append((f"FCC {r.get('type') or 'document'}: {title}", link, f"{day}T00:00:00Z", about[:SNIP]))
    return out


FEDREG = ("https://www.federalregister.gov/api/v1/documents.json?order=newest&per_page=20"
          "&conditions%5Bagencies%5D%5B%5D=federal-communications-commission")


def _get(url):
    r = requests.get(url, headers=UA, timeout=25)
    r.raise_for_status()
    return r.text


def fetch(src):
    """-> (entries, error text). Never raises: one broken site must not stop the collection run."""
    url, parser = src["url"], src.get("parser")
    try:
        if parser == "solarham":
            out = parse_solarham(_get(url), url)
        elif parser == "425dxn":
            out = []
            for title, link, iso, snip in parse_425dxn(_get(url), url)[:2]:
                time.sleep(2)
                num = re.search(r"#\d+", title)
                out += split_425(_get(link), link, iso, num[0] if num else "") or [(title, link, iso, snip)]
        elif parser == "arrl_letter":
            out = []
            for day in letter_issues(_get(url))[:2]:
                time.sleep(5)   # arrl.org asks for 5 seconds between requests (robots.txt Crawl-delay)
                link = up.urljoin(url, f"/arrlletterissue?issue={day}")
                page = _get(link)
                out += split_letter(page, link, f"{day}T00:00:00Z") or [letter_item(day, page, url)]
        elif parser == "fedreg":
            seen = {}
            for e in (parse_fedreg(_get(FEDREG + "&conditions%5Bcfr%5D%5Btitle%5D=47&conditions%5Bcfr%5D%5Bpart%5D=97"), every=True)
                      + parse_fedreg(_get(FEDREG + "&conditions%5Bterm%5D=%22amateur+radio%22"))):
                seen[e[1]] = e
            return list(seen.values()), ""   # months can pass with nothing: an empty answer is not a fault
        else:
            return [], f"unknown parser {parser}"
    except Exception as ex:
        return [], str(ex)[:120]
    return out, "" if out else "no stories found on the page (layout changed?)"
