#!/usr/bin/env python3
"""Measure scorer changes against your hand labels (the Rate stories tab). Nothing is written to the items table.

  scoreeval.py            re-score every labelled story twice (feed text only / plus article opening) and compare with your labels
  scoreeval.py --dry      show how many calls and how much text it would use, without calling the model

Costs a few cents (about 50 stories, two passes, batches of 15 with the cheap model)."""
import argparse

import db
import enrich
import gold
import llm


def score(rows, leads):
    out = {}
    for i in range(0, len(rows), 15):
        batch = rows[i:i + 15]
        arr, _ = llm.ask_json(enrich.SYSTEM, enrich.build_prompt(batch, leads), purpose="scoreeval", effort="low")
        for o in arr:
            n = int(o["i"])
            if 0 <= n < len(batch):
                out[batch[n]["id"]] = int(o.get("importance") or 0) if o.get("relevant", True) else None
    return out


def agree(label, mine, ids):
    pairs = [(label[i], mine[i]) for i in ids if mine.get(i)]
    if not pairs:
        return "no scores"
    n = len(pairs)
    return (f"n={n}  exact {round(100 * sum(a == b for a, b in pairs) / n)}%  within 1: {round(100 * sum(abs(a - b) <= 1 for a, b in pairs) / n)}%"
            f"  model minus you: {sum(b - a for a, b in pairs) / n:+.2f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    con = db.connect()
    label = {r["item_id"]: r["score"] for r in con.execute("SELECT item_id, score FROM gold WHERE score>=1")}
    if len(label) < 10:
        raise SystemExit(f"only {len(label)} labelled stories; rate at least 10 in the Rate stories tab first")
    rows = [r for r in con.execute(f"SELECT * FROM items WHERE id IN ({','.join('?' * len(label))})", list(label))]
    thin = [r["id"] for r in rows if len(r["snippet"] or "") < enrich.THIN]
    leads = enrich.prefetch_leads(rows)
    print(f"{len(rows)} labelled stories; {len(thin)} have thin feed text; article text found for {len(leads)}")
    if a.dry:
        print(f"dry run: would make {2 * -(-len(rows) // 15)} model calls")
        return
    base = score(rows, {})
    plus = score(rows, leads)
    frozen = {r["item_id"]: r["haiku"] for r in con.execute("SELECT item_id, haiku FROM gold")}
    ids = list(label)
    print("\nall labelled stories")
    print("  as scored when collected :", agree(label, frozen, ids))
    print("  re-scored, feed text only:", agree(label, base, ids))
    print("  re-scored, + article text:", agree(label, plus, ids))
    if thin:
        print(f"\nthin-feed-text stories only ({len(thin)})")
        print("  feed text only :", agree(label, base, thin))
        print("  + article text :", agree(label, plus, thin))


if __name__ == "__main__":
    main()
