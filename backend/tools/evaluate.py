"""Usage: python tools/evaluate.py OUT.jsonl  -- confusion tables per split/condition."""
import collections
import json
import sys
import zlib

rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
rows = [r for r in rows if "error" not in r]


def split(f):
    return "tune" if zlib.crc32(f.encode()) % 2 == 0 else "holdout"


for sp in ("tune", "holdout", "all"):
    print(f"\n==================== split={sp}")
    for cond in ("original", "cropped", "social", "reshared"):
        rs = [r for r in rows if r["cond"] == cond and (sp == "all" or split(r["file"]) == sp)]
        real = [r for r in rs if r["label"] == "real"]
        ai = [r for r in rs if r["label"] == "ai"]
        cr = collections.Counter(r["cls"] for r in real)
        ca = collections.Counter(r["cls"] for r in ai)
        fp = cr["ai_generated"] / max(len(real), 1)
        tp = ca["ai_generated"] / max(len(ai), 1)
        auth = cr["authentic"] / max(len(real), 1)
        miss = ca["authentic"] / max(len(ai), 1)
        print(f"  {cond:9s} real n={len(real):3d}: authentic {auth:5.1%}  inconclusive {cr['inconclusive']/max(len(real),1):5.1%}"
              f"  manip {cr['manipulated']/max(len(real),1):5.1%}  FALSE-AI {fp:5.1%}")
        print(f"  {'':9s} ai   n={len(ai):3d}: detected  {tp:5.1%}  inconclusive {ca['inconclusive']/max(len(ai),1):5.1%}"
              f"  manip {ca['manipulated']/max(len(ai),1):5.1%}  CALLED-AUTHENTIC {miss:5.1%}")
        if sp == "all":
            g = collections.defaultdict(list)
            for r in ai:
                g[r["file"].rsplit("_", 1)[0]].append(r["cls"] == "ai_generated")
            print("            per generator: " + ", ".join(f"{k} {sum(v)/len(v):.0%}" for k, v in sorted(g.items())))
            ms = sorted(r["ms"] for r in rs)
            print(f"            latency median {ms[len(ms)//2]:.0f} ms, p95 {ms[int(len(ms)*0.95)]:.0f} ms")
