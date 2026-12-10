#!/usr/bin/env python3
"""A small local model of what you read, trained on the meaning vectors every story already has (embeddings table, semantic.py). No API cost.

  taste.py [--dry]     retrained daily from enrich.py's daily hook; --dry trains and reports but saves nothing

Training examples (a story can be one only once; stronger evidence wins):
  liked      saved, thumbs-up, you rated it 4-5 in the answer key, opened and you stayed away 30 s+ (0.7), opened (0.3)
  disliked   thumbs-down, rated 1-2 or 'not about ham radio' in the answer key, shown on at least 3 different days and never opened/saved/voted (0.2: weak)
A weighted logistic regression on the 384-number vectors. It is only USED when it validates: 5-fold cross-validation must show an AUC of at least
MIN_AUC on stories it has not seen (copies of one event are kept in the same fold) (0.5 = coin flip), with at least MIN_EACH examples of each kind. rank.py then adds up to +-TASTE_MAX stars to a
story's sort position (never to the star rating shown, never to alerts). learning.py reports the AUC so you can see whether it is any good.
"""
import json
import sys
import time

import numpy as np

import db

MODEL = db.ROOT / "taste-model.json"
MIN_EACH, MIN_AUC, TASTE_MAX, LAMBDA, ITERS = 15, 0.62, 0.6, 1.0, 300
WINDOW_DAYS = 14        # stories scored for ranking


def sigmoid(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -30, 30)))


def fit(X, y, w, lam=LAMBDA, iters=ITERS):
    """Weighted L2 logistic regression by Newton steps (384 weights, a few hundred examples: instant). Returns (weights, bias)."""
    n, d = X.shape
    A = np.hstack([X, np.ones((n, 1), dtype=X.dtype)]).astype(np.float64)
    beta = np.zeros(d + 1)
    reg = np.eye(d + 1) * lam
    reg[-1, -1] = 0                                     # the bias is not penalised
    for _ in range(min(iters, 25)):
        p = sigmoid(A @ beta)
        grad = A.T @ (w * (p - y)) + reg @ beta
        H = (A.T * (w * p * (1 - p))) @ A + reg + 1e-6 * np.eye(d + 1)
        step = np.linalg.solve(H, grad)
        beta -= step
        if np.abs(step).max() < 1e-5:
            break
    return beta[:-1], beta[-1]


def auc(scores, y):
    """Probability a random liked story outranks a random disliked one (ties count half)."""
    pos, neg = scores[y == 1], scores[y == 0]
    if not len(pos) or not len(neg):
        return 0.5
    cmp = (pos[:, None] > neg[None, :]).sum() + 0.5 * (pos[:, None] == neg[None, :]).sum()
    return float(cmp / (len(pos) * len(neg)))


def event_groups(X, thr=None):
    """Label each row with an event id: rows whose meaning vectors are within rank.EVENT_SIM share one (single-link). Copies of one story reported by several
    outlets are one piece of evidence, not several: kept in different folds they let the model 'predict' a story it has effectively seen, which inflated the
    cross-validated AUC from 0.69 to 0.76 on 2026-11-10 (138 examples, 53 of them in multi-story events)."""
    import rank
    thr = rank.EVENT_SIM if thr is None else thr
    n = len(X)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    sim = X @ X.T
    for a, b in zip(*np.nonzero(np.triu(sim >= thr, 1))):
        parent[find(int(a))] = find(int(b))
    return np.array([find(i) for i in range(n)])


def cross_val_auc(X, y, w, folds=5, seed=7, groups=None):
    """AUC on held-out folds, pooled, so the number reflects stories the model never saw. With groups (event ids) all copies of an event stay in one fold."""
    rng = np.random.default_rng(seed)
    fold = np.zeros(len(y), dtype=int)
    if groups is None:
        for cls in (0, 1):                       # stratified by label
            idx = np.flatnonzero(y == cls)
            rng.shuffle(idx)
            fold[idx] = np.arange(len(idx)) % folds
    else:
        gids = list(dict.fromkeys(groups.tolist()))
        rng.shuffle(gids)
        for k, g in enumerate(gids):
            fold[groups == g] = k % folds
    held = np.zeros(len(y))
    for f in range(folds):
        tr, te = fold != f, fold == f
        b, b0 = fit(X[tr], y[tr], w[tr])
        held[te] = X[te] @ b + b0
    return auc(held, y)


def examples(con, now=None):
    """-> {item_id: (label 1/0, weight)}."""
    now = now or int(time.time())
    out = {}

    def put(i, lab, wt):
        if i not in out or wt > out[i][1]:
            out[i] = (lab, wt)
    for r in con.execute("SELECT item_id, score FROM gold WHERE score IS NOT NULL AND score!=0"):
        if r["score"] >= 4:
            put(r["item_id"], 1, 1.0)
        elif r["score"] <= 2:                     # includes -1 = not about ham radio
            put(r["item_id"], 0, 1.0)
    for r in con.execute("SELECT item_id, vote FROM feedback"):
        put(r["item_id"], 1 if r["vote"] > 0 else 0, 1.0)
    for r in con.execute("SELECT id FROM items WHERE saved=1"):
        put(r["id"], 1, 1.0)
    try:
        import signals
        opened = signals.per_item(con, 0)
        for i, d in opened.items():
            if d["dwell"] >= signals.READ_SECS:
                put(i, 1, 0.7)
            elif d["opens"]:
                put(i, 1, 0.3)
        explicit = set(out)
        for i, d in opened.items():
            if d["shown"] >= 3 and not d["opens"] and i not in explicit:
                put(i, 0, 0.2)
    except Exception:
        pass
    return out


def load_vectors(con, ids):
    ids = list(ids)
    got = {}
    for k in range(0, len(ids), 400):
        part = ids[k:k + 400]
        for r in con.execute(f"SELECT item_id, vec FROM embeddings WHERE item_id IN ({','.join('?' * len(part))})", part):
            got[r["item_id"]] = np.frombuffer(r["vec"], dtype=np.float32)
    return got


def train(con, now=None):
    """-> dict(status, n_pos, n_neg, auc, weights, bias): trained on everything, validated by cross-validation."""
    ex = examples(con, now)
    vec = load_vectors(con, ex)
    ids = [i for i in ex if i in vec]
    y = np.array([ex[i][0] for i in ids])
    res = {"n_pos": int((y == 1).sum()), "n_neg": int((y == 0).sum()), "auc": None, "status": "not enough examples yet"}
    if res["n_pos"] < MIN_EACH or res["n_neg"] < MIN_EACH:
        return res
    X = np.stack([vec[i] for i in ids])
    w = np.array([ex[i][1] for i in ids])
    groups = event_groups(X)
    size = np.array([(groups == g).sum() for g in groups])
    w = w / size * (len(w) / (w / size).sum())      # one event counts once, however many outlets reported it (total weight unchanged)
    res["auc"] = cross_val_auc(X, y, w, groups=groups)
    b, b0 = fit(X, y, w)
    res.update(weights=b.tolist(), bias=float(b0), status="ok" if res["auc"] >= MIN_AUC else f"not predictive enough yet (AUC {res['auc']:.2f}, need {MIN_AUC})")
    return res


def save(res, now=None):
    MODEL.write_text(json.dumps({"ts": int(now or time.time()), "auc": res["auc"], "n_pos": res["n_pos"], "n_neg": res["n_neg"],
                                 "status": res["status"], "weights": res.get("weights"), "bias": res.get("bias")}))


def state():
    """The saved model's summary (without weights), or None."""
    try:
        m = json.loads(MODEL.read_text())
        return {k: m[k] for k in ("ts", "auc", "n_pos", "n_neg", "status")}
    except (OSError, ValueError, KeyError):
        return None


def predict(con, ids):
    """{item_id: probability you would like it} from the saved model, only when it validated; {} otherwise."""
    try:
        m = json.loads(MODEL.read_text())
    except (OSError, ValueError):
        return {}
    if m.get("status") != "ok" or not m.get("weights"):
        return {}
    vec = load_vectors(con, ids)
    if not vec:
        return {}
    keys = list(vec)
    p = sigmoid(np.stack([vec[i] for i in keys]) @ np.array(m["weights"]) + m["bias"])
    return {i: float(v) for i, v in zip(keys, p)}


def adjust(con, since, now=None):
    """{item_id: (stars to add to the sort position, reason)} for stories since `since`, from the saved model; {} unless it validated."""
    try:
        m = json.loads(MODEL.read_text())
    except (OSError, ValueError):
        return {}
    if m.get("status") != "ok" or not m.get("weights") or (m.get("auc") or 0) < MIN_AUC:
        return {}
    ids = [r["id"] for r in con.execute("SELECT id FROM items WHERE published>=? AND enriched=2", (since,))]
    vec = load_vectors(con, ids)
    if not vec:
        return {}
    keys = list(vec)
    p = sigmoid(np.stack([vec[i] for i in keys]) @ np.array(m["weights"]) + m["bias"])
    p = p - np.median(p)                                 # centred on a typical story: half the stories go up, half down
    scale = TASTE_MAX / max(float(np.abs(p).max()), 1e-9)
    out = {}
    for i, v in zip(keys, p):
        adj = round(float(v) * scale, 2)
        if abs(adj) >= 0.05:
            out[i] = (adj, "similar to what you read" if adj > 0 else "unlike what you read")
    return out


def main():
    dry = "--dry" in sys.argv
    res = train(db.connect())
    print(f"{res['n_pos']} liked, {res['n_neg']} disliked examples; AUC {res['auc'] if res['auc'] is None else round(res['auc'], 2)}; {res['status']}")
    if not dry:
        save(res)


if __name__ == "__main__":
    main()
