"""Event-level comparison of detection systems on held-out days (biopc).

Ground truth comes from the fused teacher labels (build_dataset.fuse) on the
1 fps frames of every clip: for each class, seconds with a label are joined
into episodes when they are at most GAP seconds apart. Frames the fusion calls
uncertain are "don't know" and never count against anyone.

A system is a list of alerts (start, end, classes). The old portal's alerts
are its notification rows; new systems are tools/replay.py outputs.

  precision  share of (alert, class) pairs that overlap a ground-truth
             episode of that class (with MARGIN seconds of slack)
  recall     share of ground-truth episodes that some alert of that class
             overlaps
  alerts/ep  alerts per ground-truth episode: 1.0 is ideal, the old portal's
             repeated notifications push it up

Usage: python eval_events.py TEACHER CLIPS[,CLIPS2,...] NOTIFS_JSON --since 20261209 [--replay NAME=FILE.jsonl ...]
       [--dump DIR] (writes the disagreements as JSON for contact sheets)
"""
import argparse
import json
import time
from collections import defaultdict

from build_dataset import clip_of, resolve_all

GAP, MARGIN = 4, 3
NAMES = {0: "cat", 1: "human"}


def episodes(times):
    out = []
    for t in sorted(times):
        if out and t - out[-1][1] <= GAP:
            out[-1][1] = t
        else:
            out.append([t, t])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("teacher")
    ap.add_argument("clips")
    ap.add_argument("notifs")
    ap.add_argument("--since", required=True)
    ap.add_argument("--replay", nargs="*", default=[])
    ap.add_argument("--dump", default=None)
    a = ap.parse_args()
    per = defaultdict(dict)
    for path in a.teacher.split(","):
        for line in open(path):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            per[r["f"]][r["m"]] = r["d"]
    clips = [c for cj in a.clips.split(",") for c in json.load(open(cj))
             if time.strftime("%Y%m%d", time.localtime(c["t0"])) >= a.since]
    keys = {c.get("key") or f"{c['cam']}_{int(c['t0'] * 1000)}": c for c in clips}
    pos = defaultdict(list)       # cls -> [t]
    unknown = set()
    covered = []
    per = {f: pm for f, pm in per.items() if clip_of(f)[0] in keys}
    for f, (labels, unc) in resolve_all(per, clip_of).items():
        key, k = clip_of(f)
        t = keys[key]["t0"] + k * keys[key].get("rate", 1.0)
        if unc:
            unknown.add(int(t))
        for c, _b, _s in labels:
            pos[NAMES[c]].append(t)
    for c in clips:
        covered.append((c["t0"], c["t0"] + c["dur"] * c.get("rate", 1.0)))
    gt = {cls: episodes(ts) for cls, ts in pos.items()}
    lo, hi = min(s for s, _ in covered), max(e for _, e in covered)

    def inside(t):
        return any(s <= t <= e for s, e in covered)

    systems = {}
    old = []
    for r in json.load(open(a.notifs)):
        if lo <= r["start_ts"] <= hi and inside(r["start_ts"]):
            old.append({"start": r["start_ts"], "end": r["end_ts"], "types": [r["type"]], "id": r["id"]})
    systems["old portal"] = old
    for spec in a.replay:
        name, path = spec.split("=", 1)
        evs = []
        for line in open(path):
            r = json.loads(line)
            for e in r["events"]:
                if inside(e["start"]):
                    evs.append({"start": e["start"], "end": e["end"], "types": list(e["types"]),
                                "best": {c: [i.get("ts"), i["box"], i["peak"]] for c, i in e["types"].items()}})
        # clips can overlap in time (night files were cut twice): merge
        # events that overlap into one alert so nothing is counted twice
        evs.sort(key=lambda e: e["start"])
        merged = []
        for e in evs:
            if merged and e["start"] <= merged[-1]["end"]:
                merged[-1]["end"] = max(merged[-1]["end"], e["end"])
                merged[-1]["types"] = sorted(set(merged[-1]["types"]) | set(e["types"]))
                for c, b in e.get("best", {}).items():
                    merged[-1].setdefault("best", {}).setdefault(c, b)
            else:
                merged.append(dict(e))
        systems[name] = merged

    def hit(ev, cls):
        return any(ev["start"] - MARGIN <= e and s <= ev["end"] + MARGIN for s, e in gt.get(cls, []))

    print(f"clips {len(clips)}, {sum(e - s for s, e in covered) / 3600:.1f} h; ground truth episodes:",
          {c: len(v) for c, v in gt.items()}, "uncertain seconds", len(unknown))
    dump = {}
    for name, evs in systems.items():
        row = [f"{name:24s} alerts {len(evs):5d}"]
        for cls in ("cat", "human"):
            mine = [e for e in evs if cls in e["types"]]
            tp = [e for e in mine if hit(e, cls)]
            fp = [e for e in mine if not hit(e, cls)]
            found = [g for g in gt.get(cls, []) if any(e["start"] - MARGIN <= g[1] and g[0] <= e["end"] + MARGIN
                                                       for e in mine)]
            missed = [g for g in gt.get(cls, []) if g not in found]
            n = len(gt.get(cls, [])) or 1
            row.append(f"{cls}: P {len(tp) / max(1, len(mine)):.2f} ({len(tp)}/{len(mine)}) "
                       f"R {len(found) / n:.2f} ({len(found)}/{n}) alerts/ep {len(mine) / n:.2f}")
            dump[f"{name}|{cls}|fp"] = fp
            dump[f"{name}|{cls}|missed"] = missed
        print("  ".join(row))
    if a.dump:
        json.dump(dump, open(a.dump, "w"))


if __name__ == "__main__":
    main()
