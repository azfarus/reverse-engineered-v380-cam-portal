"""Runs on the homeserver in a one-shot cam-portal image container.

Finds motion episodes from kf_motion.jsonl that no old notification covered
and cuts them as stream-copied clips, like extract_clips.py. They serve two
purposes: on the held-out days they let the evaluation see detections the old
portal missed (otherwise recall would only be measured where the old portal
already fired), and on training days they add ordinary motion (shadows,
light changes, cats the old model ignored) to the dataset.

Usage: python extract_motion_clips.py KF_JSONL OLD_CLIPS_JSON RECINDEX_DB OUT_DIR --test-since 20261209 [--train-n 400]
"""
import argparse, json, os, random, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rates import load_rates

REC = "/recordings"
THR, GAP, PAD, MAXLEN = 0.003, 6.0, 4.0, 60.0


def seg_start(name):
    return time.mktime(time.strptime(os.path.basename(name)[:-3], "%Y%m%d-%H%M%S"))


ap = argparse.ArgumentParser()
ap.add_argument("kf")
ap.add_argument("old", help="comma-separated clips.json files already cut")
ap.add_argument("db")
ap.add_argument("out")
ap.add_argument("--test-since", required=True)
ap.add_argument("--train-n", type=int, default=400)
a = ap.parse_args()
RATES = load_rates(a.db)
old = [c for p in a.old.split(",") for c in json.load(open(p))]
busy = sorted((c["t0"] - PAD, c["t0"] + c["dur"] * c.get("rate", 1.0) + PAD) for c in old)
rows = [json.loads(l) for l in open(a.kf)]
by_cam = {}
for r in rows:
    by_cam.setdefault(r["file"].split("/")[0], []).append(r)
eps = []
for cam, rs in by_cam.items():
    rs.sort(key=lambda r: r["file"])
    starts = [seg_start(r["file"]) for r in rs]
    for i, r in enumerate(rs):
        st = starts[i]
        wall = (starts[i + 1] - st) if i + 1 < len(rs) and starts[i + 1] - st < 400 else 300.0
        step = wall / max(1, r["n"])
        hot = [st + (k + 1) * step for k, s in enumerate(r["score"]) if s >= THR]
        for t in hot:
            if eps and eps[-1]["cam"] == cam and eps[-1]["file"] == r["file"] and t - eps[-1]["end"] <= GAP:
                eps[-1]["end"] = t
            else:
                eps.append({"cam": cam, "file": r["file"], "seg": st, "wall": wall, "start": t - step, "end": t})
free = []
for e in eps:
    s, t = e["start"] - PAD, min(e["end"] + PAD, e["start"] - PAD + MAXLEN)
    if any(bs < t and s < be for bs, be in busy):
        continue
    e["s"], e["t"] = max(s, e["seg"]), min(t, e["seg"] + e["wall"])
    free.append(e)
test = [e for e in free if time.strftime("%Y%m%d", time.localtime(e["s"])) >= a.test_since]
train = [e for e in free if time.strftime("%Y%m%d", time.localtime(e["s"])) < a.test_since]
random.Random(0).shuffle(train)
pick = test + train[: a.train_n]
print("episodes", len(eps), "without old alert", len(free), "test", len(test), "picked", len(pick), flush=True)
meta = []
for e in pick:
    p = f"{REC}/{e['file']}"
    if not os.path.exists(p):
        continue
    # legacy night files hold less media time than wall time: seek in media time
    r = RATES.get(e["file"], (0, 1.0))[1]
    off = max(0.0, int((e["s"] - e["seg"]) / r // 2) * 2.0)
    dur = (e["t"] - e["seg"]) / r - off
    if dur < 2:
        continue
    os.makedirs(f"{a.out}/{e['cam']}", exist_ok=True)
    name = f"{a.out}/{e['cam']}/{int(e['seg'] + off)}_{int(round(dur))}.ts"
    if not os.path.exists(name):
        subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{off:.2f}", "-i", p, "-t", f"{dur:.2f}",
                        "-c", "copy", "-y", name], check=False)
    meta.append({"cam": e["cam"], "clip": os.path.relpath(name, a.out), "t0": e["seg"] + off * r, "dur": dur,
                 "rate": round(r, 4), "key": f"{e['cam']}_{int((e['seg'] + off * r) * 1000)}",
                 "notifs": [], "src": "motion"})
json.dump(meta, open(f"{a.out}/clips.json", "w"))
print("clips", len(meta), "media hours", round(sum(m["dur"] for m in meta) / 3600, 2))
