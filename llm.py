"""Minimal Claude API client (plain requests). Key from $ANTHROPIC_API_KEY or ~/hamai/api-key.txt."""
import json
import os
import re
import sqlite3
import time

import requests

import db

MODEL = os.environ.get("HAMAI_MODEL", "claude-haiku-5-5")

# USD per million tokens (input, output). Haiku 5.5 is cheaper for prompts up to 100K tokens; ours are far smaller.
# Source: Anthropic pricing as of 2026-10; update here if prices change.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}
CACHE_READ_FACTOR, CACHE_WRITE_FACTOR = 0.1, 1.25


def cost(model, tin, tout, cache_read=0, cache_write=0):
    pin, pout = PRICES.get(model, PRICES["claude-opus-5-5"])   # unknown model: assume the dearest we know
    return (tin * pin + cache_read * pin * CACHE_READ_FACTOR + cache_write * pin * CACHE_WRITE_FACTOR
            + tout * pout) / 1e6


WEB_SEARCH_USD = 0.01   # web search is billed per search on top of tokens (about $10 per 1,000 searches)
# Tried in order: the cheap model with the basic tool, then Sonnet with the newer tool (dynamic filtering). The one that works is remembered.
WEB_MODELS = [("claude-haiku-5-5", "web_search_20250305"), ("claude-sonnet-5-5", "web_search_20260209")]


USAGE_SPOOL = db.ROOT / "usage-spool.jsonl"   # usage rows that could not be written (database locked); replayed by the next log_usage
LOG_TRIES, LOG_WAIT = 4, (1, 3, 8)            # attempts, and seconds to wait between them (each attempt also waits up to 10 s for the lock itself)


def _insert(con, rows):
    con.executemany("INSERT INTO usage(ts,purpose,model,input_tokens,output_tokens,cache_read,cache_write,cost_usd) VALUES(?,?,?,?,?,?,?,?)", rows)
    con.commit()


def log_usage(purpose, model, u, extra_cost=0.0):
    """Record what a call cost. A locked database is retried; if it stays locked the row is spooled to disk instead of raised, because the
    call has already been paid for and its answer must not be thrown away over bookkeeping."""
    tin, tout = u.get("input_tokens", 0), u.get("output_tokens", 0)
    cr, cw = u.get("cache_read_input_tokens", 0) or 0, u.get("cache_creation_input_tokens", 0) or 0
    row = (int(time.time()), purpose, model, tin, tout, cr, cw, cost(model, tin, tout, cr, cw) + extra_cost)
    pending = []
    try:
        pending = [tuple(json.loads(l)) for l in USAGE_SPOOL.read_text().splitlines() if l.strip()]
    except (OSError, ValueError):
        pass
    for attempt in range(LOG_TRIES):
        con = None
        try:
            con = db.connect()
            con.execute("PRAGMA busy_timeout=10000")
            _insert(con, pending + [row])
            if pending:
                USAGE_SPOOL.unlink(missing_ok=True)
            return
        except sqlite3.OperationalError as ex:
            if "locked" not in str(ex) and "busy" not in str(ex):
                raise
            if attempt < LOG_TRIES - 1:
                time.sleep(LOG_WAIT[attempt])
        finally:
            if con is not None:
                con.close()
    with open(USAGE_SPOOL, "a") as f:   # still locked: keep the row (the old spool, if any, is untouched and stays)
        f.write(json.dumps(row) + "\n")
    print(f"llm: usage log locked after {LOG_TRIES} tries; spooled to {USAGE_SPOOL.name}")


def api_key():
    k = os.environ.get("ANTHROPIC_API_KEY")
    if k:
        return k.strip()
    f = db.ROOT / "api-key.txt"
    return f.read_text().strip() if f.exists() else None


def ask(system, user, max_tokens=4000, model=None, purpose="other", effort=None):
    model = model or MODEL
    body = {"model": model, "max_tokens": max_tokens, "system": system,
            "messages": [{"role": "user", "content": user}]}
    if effort:
        body["output_config"] = {"effort": effort}   # thinking tokens bill as output; low keeps bulk jobs cheap
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": api_key(), "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json=body, timeout=120)
    r.raise_for_status()
    j = r.json()
    log_usage(purpose, model, j.get("usage", {}))
    usage = dict(j.get("usage", {}), stop_reason=j.get("stop_reason"))   # 'max_tokens' = the answer was cut off (thinking tokens count against the limit)
    return "".join(b["text"] for b in j["content"] if b["type"] == "text"), usage


def _parse_json(text):
    m = re.search(r"[\[{].*[\]}]", text, re.S)
    if not m:
        raise ValueError("no JSON in the reply")
    return json.loads(m.group(0))


def complete_items(text):
    """The whole objects of a JSON array that was cut off mid-way (reply hit max_tokens), or None if there are none. Only for callers where a partial list is fine."""
    start = text.find("[")
    if start < 0:
        return None
    dec, pos, out = json.JSONDecoder(), start + 1, []
    while True:
        while pos < len(text) and text[pos] in " \t\r\n,":
            pos += 1
        try:
            obj, pos = dec.raw_decode(text, pos)
        except ValueError:
            break
        out.append(obj)
    return out or None


def ask_json(system, user, partial=False, **kw):
    """ask() and parse the JSON in the reply. A reply that does not parse is retried once: with twice the token room (up to 8000) when it was cut off at
    max_tokens, which is the usual cause (effort='low' thinking tokens share the limit), otherwise as is. partial=True keeps the complete items of a cut-off
    array instead of retrying, for callers that only need whatever was found (never for jobs that expect an answer for every input)."""
    text, usage = ask(system, user, **kw)
    try:
        return _parse_json(text), usage
    except ValueError:
        cut = usage.get("stop_reason") == "max_tokens"
        if partial and cut:
            items = complete_items(text)
            if items is not None:
                return items, usage
        if cut:
            kw = dict(kw, max_tokens=min(8000, kw.get("max_tokens", 4000) * 2))
        text, usage = ask(system, user, **kw)
        return _parse_json(text), usage


_calls = {}   # kind -> recent call timestamps (in-memory, per process)


def month_start():
    t = time.localtime()
    return int(time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1)))


def guard(kind, per_hour):
    """Gate for user-triggered AI calls: needs a key, an hourly rate limit, and the monthly budget not exhausted."""
    import tomllib
    if not api_key():
        raise PermissionError("No API key configured.")
    now = time.time()
    recent = [t for t in _calls.get(kind, []) if t > now - 3600]
    if len(recent) >= per_hour:
        raise PermissionError(f"Rate limit: {per_hour} {kind} requests per hour.")
    con = db.connect()
    try:
        budget = tomllib.load(open(db.ROOT / "config.toml", "rb")).get("monthly_budget_usd")
        if budget and con.execute("SELECT COALESCE(sum(cost_usd),0) FROM usage WHERE ts>=?",
                                  (month_start(),)).fetchone()[0] >= budget:
            raise PermissionError("Monthly API budget reached.")
    finally:
        con.close()
    recent.append(now)
    _calls[kind] = recent


def ask_web(system, user, max_searches=6, purpose="web", max_tokens=4000):
    """One question answered with Anthropic's server-side web search tool. Returns (text, urls_seen, searches_used).
    Resumes pause_turn up to 4 times. Search errors come back inside the result block (HTTP 200), not as exceptions."""
    con = db.connect()
    pref = con.execute("SELECT v FROM meta WHERE k='web_model'").fetchone()
    con.close()
    order = list(WEB_MODELS)
    if pref:
        order.sort(key=lambda m: m[0] != pref[0])
    last_err = None
    for model, tool_type in order:
        tool = {"type": tool_type, "name": "web_search", "max_uses": max_searches}
        messages = [{"role": "user", "content": user}]
        text_parts, urls, searches = [], [], 0
        try:
            for _ in range(5):
                r = requests.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={"x-api-key": api_key(), "anthropic-version": "2023-06-01", "content-type": "application/json"},
                    json={"model": model, "max_tokens": max_tokens, "system": system, "tools": [tool], "messages": messages}, timeout=180)
                if r.status_code == 400:
                    raise ValueError(r.text[:200])
                r.raise_for_status()
                j = r.json()
                n = ((j.get("usage") or {}).get("server_tool_use") or {}).get("web_search_requests", 0)
                searches += n
                log_usage(purpose, model, j.get("usage", {}), extra_cost=n * WEB_SEARCH_USD)
                for b in j["content"]:
                    if b["type"] == "text":
                        text_parts.append(b["text"])
                    elif b["type"] == "web_search_tool_result" and isinstance(b.get("content"), list):
                        urls += [x["url"] for x in b["content"] if x.get("url")]
                if j.get("stop_reason") != "pause_turn":
                    break
                messages = messages + [{"role": "assistant", "content": j["content"]}]
            c2 = db.connect()
            c2.execute("INSERT OR REPLACE INTO meta VALUES('web_model', ?)", (model,))
            c2.commit()
            c2.close()
            return "".join(text_parts), urls, searches
        except (ValueError, requests.HTTPError) as ex:   # this model/tool pairing was refused: try the next
            last_err = ex
    raise RuntimeError(f"web search unavailable: {last_err}")
