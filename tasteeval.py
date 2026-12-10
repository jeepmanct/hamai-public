#!/usr/bin/env python3
"""Does teaching the scorer this reader's taste make it agree with them more? Nothing is written to items.

Two-fold cross-validation over the hand labels (gold table): half the rated stories become prompt examples, the model scores the other
half, then the halves swap, so no story is ever scored with itself as an example.

  tasteeval.py            run the variants and print agreement (costs a few cents)
  tasteeval.py --show     print the prompt additions, then stop

Variants:  base = today's prompt;  examples = + the reader's rated stories;  rubric = importance defined around an active licensed ham operator
(enrich.IMPORTANCE_LINE);  rubric+examples = both.
Also reports the relevance check: how many of the stories you marked "not about ham radio" the model flags, and how many it wrongly flags.
"""
import sys

import db
import enrich
import llm

OLD = ' "importance": 1-5 (5 = major release or industry-shifting; 3 = notable; 1 = minor/niche),'   # the prompt before the rubric was adopted
RUBRIC = enrich.IMPORTANCE_LINE                                                                      # what production uses now


def legacy_system():
    return enrich.SYSTEM.replace(RUBRIC, OLD)
N_EXAMPLES = 12
PER_SCORE = {5: 2, 4: 4, 3: 3, 2: 3, 1: 1}
FAILED = [0]
NOT_AI = -1


def folds(labelled):
    order = sorted(labelled, key=lambda r: (r["mine"], r["category"] or "", r["id"]))
    return order[0::2], order[1::2]


def pick_examples(train):
    out, by = [], {}
    for r in train:
        by.setdefault(r["mine"], []).append(r)
    for sc, n in PER_SCORE.items():
        rs = sorted(by.get(sc, []), key=lambda r: (r["category"] or "", r["id"]))
        step = max(1, len(rs) // n) if rs else 1
        out += rs[::step][:n]
    return out[:N_EXAMPLES + 2]


def example_block(examples):
    lines = ["", "Calibration: here are stories THIS reader has already rated, on the same 1-5 scale. Use them to judge how this reader scores similar stories:"]
    lines += [f'- score {r["mine"]}: "{r["title"][:110]}" ({r["source"]}; {r["category"]})' for r in sorted(examples, key=lambda r: -r["mine"])]
    return "\n".join(lines)


def score(rows, system, leads):
    """-> ({id: importance}, {ids the model called not relevant})"""
    out, irrelevant = {}, set()
    for i in range(0, len(rows), 15):
        batch = rows[i:i + 15]
        arr = None
        for attempt in range(3):   # the model occasionally returns broken JSON; retry the batch, then give up on it
            try:
                arr, _ = llm.ask_json(system, enrich.build_prompt(batch, leads), purpose="tasteeval", effort="low")
                break
            except Exception as ex:
                print(f"  batch retry {attempt + 1}: {type(ex).__name__}", file=sys.stderr)
        if arr is None:
            FAILED[0] += len(batch)
            continue
        for o in arr:
            n = int(o["i"])
            if 0 <= n < len(batch):
                if o.get("relevant", True):
                    out[batch[n]["id"]] = int(o.get("importance") or 0) or None
                else:
                    irrelevant.add(batch[n]["id"])
    return out, irrelevant


def stats(pairs):
    pairs = [(a, b) for a, b in pairs if b]
    if not pairs:
        return "no scores"
    n = len(pairs)
    return (f"n={n}  exact {round(100 * sum(a == b for a, b in pairs) / n)}%  within 1: {round(100 * sum(abs(a - b) <= 1 for a, b in pairs) / n)}%  "
            f"you-vs-model {sum(b - a for a, b in pairs) / n:+.2f}  avg miss {sum(abs(a - b) for a, b in pairs) / n:.2f}")


def main():
    assert RUBRIC in enrich.SYSTEM, "importance line missing from enrich.SYSTEM"
    con = db.connect()
    rows = [dict(r) for r in con.execute("SELECT i.*, g.score AS mine, g.ts AS gts FROM gold g JOIN items i ON i.id=g.item_id WHERE g.score IS NOT NULL AND g.score!=0")]
    rated = [r for r in rows if r["mine"] >= 1]
    notai = [r for r in rows if r["mine"] == NOT_AI]
    if len(rated) < 20:
        raise SystemExit("need at least 20 labelled stories")
    a, b = folds(rated)
    a_test, b_test = a + notai[0::2], b + notai[1::2]
    rubric_sys = enrich.SYSTEM
    if "--show" in sys.argv:
        print(RUBRIC, "\n", example_block(pick_examples(a)))
        return
    leads = enrich.prefetch_leads(rows)
    variants = {"previous prompt (before rubric)": lambda train: legacy_system(),
                "current prompt (rubric)": lambda train: rubric_sys,
                "current again (noise check)": lambda train: rubric_sys,
                "current + examples": lambda train: rubric_sys + example_block(pick_examples(train))}
    res = {n: ({}, set()) for n in variants}
    # train on one half, test on the other half (plus half of the not-about-ham-radio stories)
    for train, test in ((a, b_test), (b, a_test)):
        for name, mk in variants.items():
            sc, ir = score(test, mk(train), leads)
            res[name][0].update(sc)
            res[name][1].update(ir)
    if FAILED[0]:
        print(f"note: {FAILED[0]} story scorings failed after retries and are left out")
    mine = {r["id"]: r["mine"] for r in rated}
    print(f"{len(rated)} rated stories, {len(notai)} marked not about ham radio\n")
    for name, (sc, ir) in res.items():
        print(f"{name:26} {stats([(mine[i], sc.get(i)) for i in mine])}")
    print("\nrelevance check (higher catch, lower wrong flags is better):")
    for name, (sc, ir) in res.items():
        caught = sum(1 for r in notai if r["id"] in ir)
        wrong = sum(1 for r in rated if r["id"] in ir)
        print(f"  {name:26} flags {caught} of {len(notai)} not-ham stories; wrongly flags {wrong} of {len(rated)} rated stories")
    # clean test: the last 40 stories you rated (the rubric was written after seeing the first batch, so those results are partly in-sample)
    late = {r["id"] for r in sorted(rated, key=lambda r: r["gts"])[-40:]}
    print(f"\nclean test on the {len(late)} stories rated last (not seen when the rubric was written):")
    for name, (sc, ir) in res.items():
        print(f"  {name:26} {stats([(mine[i], sc.get(i)) for i in mine if i in late])}")
    cats = {}
    for r in rated:
        cats.setdefault(r["category"] or "other", []).append(r["id"])
    big = [(c, ids) for c, ids in sorted(cats.items(), key=lambda x: -len(x[1])) if len(ids) >= 7]
    print("\nby category (you-vs-model, + = model higher):  " + " | ".join(f"{c} n={len(ids)}" for c, ids in big))
    for name, (sc, ir) in res.items():
        row = []
        for c, ids in big:
            p = [(mine[i], sc.get(i)) for i in ids if sc.get(i)]
            row.append(f"{sum(y - x for x, y in p) / len(p):+.2f}" if p else "n/a")
        print(f"  {name:26} " + "  ".join(row))


if __name__ == "__main__":
    main()
