#!/usr/bin/env python3
"""Embedding worker. Run with .venv-embed/bin/python (it has fastembed); semantic.py starts it on demand.

Protocol: one JSON object per line on stdin -> one JSON line on stdout.
  {"texts": [...], "query": false}  ->  {"vecs": [[...384 floats...], ...]}
Prints {"ready": 1} once the model is loaded and exits after IDLE seconds without a request, which frees ~300 MB.
Model: BAAI/bge-small-en-v1.5 (ONNX, CPU, 384 dimensions, vectors come out L2-normalised).
"""
import json
import os
import select
import sys

IDLE = 300
HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    from fastembed import TextEmbedding
    model = TextEmbedding("BAAI/bge-small-en-v1.5", cache_dir=os.path.join(HERE, "models-embed"), threads=2)
    print(json.dumps({"ready": 1}), flush=True)
    while True:
        ready, _, _ = select.select([sys.stdin], [], [], IDLE)
        if not ready:
            return
        line = sys.stdin.readline()
        if not line:
            return
        req = json.loads(line)
        texts = [str(t)[:2000] for t in req["texts"]]
        gen = model.query_embed(texts) if req.get("query") else model.embed(texts, batch_size=16)
        print(json.dumps({"vecs": [[round(float(x), 5) for x in v] for v in gen]}), flush=True)


if __name__ == "__main__":
    main()
