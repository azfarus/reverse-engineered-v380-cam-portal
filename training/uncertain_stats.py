import json, sys
from collections import Counter, defaultdict
sys.path.insert(0, ".")
from build_dataset import MAP, POS, SOLO, iou
per = defaultdict(dict)
for line in open(sys.argv[1]):
    r = json.loads(line); per[r["f"]][r["m"]] = r["d"]
why = Counter(); hist = defaultdict(Counter)
for f, pm in per.items():
    if len(pm) < 2: continue
    reasons = set()
    for m, dets in pm.items():
        for c, s, *b in dets:
            if s < 0.2: continue
            other = [d for mm, ds in pm.items() if mm != m for d in ds if MAP[d[0]] == MAP[c] and iou(d[2:], b) >= 0.5]
            fused = (s + (max(d[1] for d in other) if other else 0)) / 2
            if fused >= POS or s >= SOLO: continue
            k = {0: "person", 15: "cat", 16: "dog"}[c]
            reasons.add(f"{k}:{m}" + (":both" if other else ":solo"))
            hist[k][round(s, 1)] += 1
    for r in reasons: why[r] += 1
    why["any"] += bool(reasons)
print("frames", len(per), dict(why.most_common()))
for k, h in hist.items(): print(k, sorted(h.items()))
