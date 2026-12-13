"""Fuse teacher detections into YOLO labels and build the v2 dataset (biopc).

Teachers: YOLO11x and RT-DETR-x (COCO), run at 1280 px by teacher_label.py.
Classes for the student: 0 cat, 1 human (same order as the portal model).

Fusion per frame. Contact sheets showed three things: RT-DETR finds many cats
YOLO11x misses (lying cats, infrared), RT-DETR's weak person boxes are mostly
black cats, and YOLO11x also calls black cats "person" at moderate scores. So:
  * boxes of both teachers and of all classes (person, cat, dog) are grouped
    into objects (IoU >= 0.3); dog counts as cat evidence;
  * an object is a cat when either teacher says cat >= 0.5 or their mean is
    >= 0.4, and a person when the teachers' mean person score is >= 0.45 or one
    of them is >= 0.75; when both hold, the clearly stronger class wins and a
    close call is left unresolved;
  * an object with some score >= 0.3 that meets neither rule is unresolved;
  * an unresolved object takes the class of a labelled object at the same
    place within two seconds in the same clip (the same animal a moment
    earlier or later); if none exists the frame is left out of training.
With --verify (verify_labels.py output, SigLIP on each labelled crop):
  * a cat label SigLIP firmly calls something else (cat < 0.25, other > 0.5:
    almost always the black shoe pile by the mat) is removed, so that spot is
    taught as background;
  * a cat label in the grey zone (cat < 0.5, other > 0.3) makes the frame
    uncertain;
  * a small person box (< 144 px tall) SigLIP calls a cat (> 0.8) makes the
    frame uncertain (black cats are the usual cause); large person boxes are
    not checked, since a padded crop of a person holding a cat reads as cat.
Frames with no boxes at all are kept as negatives; they include the scenes
the old model flagged by mistake (railing ornaments, switch panel, shoes,
clock digits), which is the point.

Old notifications (the previous detector's alerts) are used two ways, via
their SigLIP zero-shot verdict on the stored crop (clip_notifs.py):
  * an old cat alert whose crop SigLIP confidently calls a cat (>= 0.6), on a
    frame where the teachers label no cat, may be a teacher miss (sleeping or
    half-hidden cat), so the frame is dropped instead of becoming a negative
    (SigLIP's "person" verdicts are not used: it calls shoes "a person's feet");
  * an old cat alert whose crop looks like neither (switch panel, clock digit,
    railing ornament, dark corner) on a frame the teachers leave empty is a
    hard negative: exactly what the student must learn to ignore. Those are
    written twice into train.

Split by calendar day so near-identical neighbouring frames never land on
both sides: train up to and including TRAIN_END, val up to VAL_END, test after.

Usage: python build_dataset.py TEACHER_JSONL[,MORE] FRAMES_DIR OUT_DIR --clips CLIPS_JSON --judge NOTIF_JUDGE_JSON
                              [--verify LABEL_VERIFY_JSON]
                              [--old OLD_YOLO_DIR --old-n 4000]
"""
import argparse
import json
import os
import random
import time
from collections import defaultdict
from pathlib import Path

TRAIN_END, VAL_END = "20261206", "20261208"
MAP = {0: 1, 15: 0, 16: 2}  # person->human, cat->cat, dog->tmp 2


def iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    i = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i
    return i / u if u > 0 else 0


def fuse(per_model):
    """per_model: {model: [[cls, score, x1, y1, x2, y2], ...]}
    -> (labels [(cls, box, score)], unresolved [box])"""
    dets = []
    for m, ds in per_model.items():
        for c, sc, *b in ds:
            if sc >= 0.10:
                dets.append((sc, m, 0 if MAP[c] in (0, 2) else 1, b))
    dets.sort(key=lambda d: -d[0])
    objs = []   # {"box": first (best) box, "s": {(model, cls): score}, "boxes": {cls: (score, box)}}
    for sc, m, c, b in dets:
        for o in objs:
            if iou(o["box"], b) >= 0.3:
                break
        else:
            o = {"box": b, "s": {}, "boxes": {}}
            objs.append(o)
        o["s"][(m, c)] = max(o["s"].get((m, c), 0), sc)
        if sc > o["boxes"].get(c, (0, None))[0]:
            o["boxes"][c] = (sc, b)
    models = list(per_model)
    labels, unresolved = [], []
    for o in objs:
        cs = [o["s"].get((m, 0), 0) for m in models]
        ps = [o["s"].get((m, 1), 0) for m in models]
        cmax, cmean = max(cs), sum(cs) / len(models)
        pmax, pmean = max(ps), sum(ps) / len(models)
        cat_ok = cmax >= 0.5 or cmean >= 0.4
        per_ok = pmean >= 0.45 or pmax >= 0.75
        if cat_ok and per_ok:
            cls = 0 if cmax >= pmax + 0.2 else (1 if pmax >= cmax + 0.2 else None)
        elif cat_ok:
            cls = None if pmax >= cmax + 0.1 else 0
        elif per_ok:
            cls = None if cmax >= 0.4 else 1
        else:
            cls = None if max(cmax, pmax) >= 0.3 else -1
        if cls is None:
            unresolved.append(o["box"])
        elif cls >= 0:
            sc, b = o["boxes"][cls]
            labels.append((cls, b, round((cmax if cls == 0 else pmax), 3)))

    def inside(a, b):           # share of box a that lies in box b
        ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
        iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
        return ix * iy / max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    # a weak box that is mostly part of a labelled object (feet, a bag) is no doubt
    unresolved = [u for u in unresolved if not any(inside(u, b) >= 0.7 for _, b, _ in labels)]
    return labels, unresolved


def resolve_all(per, clip_of):
    """Fuse every frame, then settle unresolved objects from neighbouring frames.
    per: {frame_path: {model: dets}} (frames lacking a teacher are skipped)
    clip_of: frame_path -> (clip_key, index)
    -> {frame_path: (labels, uncertain)}"""
    models = {m for d in per.values() for m in d}
    fused, idx = {}, {}
    for f, pm in per.items():
        if set(pm) != models:
            continue
        fused[f] = fuse(pm)
        idx[clip_of(f)] = f
    out = {}
    for f, (labels, unres) in fused.items():
        key, k = clip_of(f)
        labels = list(labels)
        uncertain = False
        for b in unres:
            near = set()
            for dk in (-2, -1, 1, 2):
                g = idx.get((key, k + dk))
                if g:
                    near |= {c for c, bb, _ in fused[g][0] if iou(b, bb) >= 0.2}
            if len(near) == 1:
                labels.append((near.pop(), b, 0.0))
            else:
                uncertain = True
        out[f] = (labels, uncertain)
    return out


def clip_of(f):
    key, k = Path(f).stem.rsplit("_", 1)
    return key, int(k)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("teacher")
    ap.add_argument("frames")
    ap.add_argument("out")
    ap.add_argument("--clips", nargs="+", required=True)
    ap.add_argument("--judge", required=True)
    ap.add_argument("--verify", default=None)
    ap.add_argument("--old", default=None)
    ap.add_argument("--old-n", type=int, default=4000)
    a = ap.parse_args()
    per = defaultdict(dict)
    for path in a.teacher.split(","):
        for line in open(path):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            per[r["f"]][r["m"]] = r["d"]
    models = {m for d in per.values() for m in d}
    judge = json.load(open(a.judge))
    windows = defaultdict(list)  # clip key -> [(start, end, type, verdict)]
    clipmeta = {}
    for cj in a.clips:
        for c in json.load(open(cj)):
            key = c.get("key") or f"{c['cam']}_{int(c['t0'] * 1000)}"
            clipmeta[key] = c
            for n in c["notifs"]:
                j = judge.get(str(n["id"]))
                v = max(("cat", "human", "other"), key=lambda x: j[x]) if j else None
                if v == "cat" and j["cat"] < 0.6:
                    v = None                      # not sure enough to overrule the teachers
                windows[key].append((n["start"] - 1, n["end"] + 1, n["type"], v))
    out = Path(a.out)
    stats = defaultdict(lambda: defaultdict(int))
    manifest = []
    V = json.load(open(a.verify)) if a.verify else {}
    for f, (labels, unc) in sorted(resolve_all(per, clip_of).items()):
        if V:
            keep = []
            for c, b, sc in labels:
                v = V.get(f"{f}|{','.join(str(round(round(x, 1))) for x in b)}")
                if v and c == 0 and v[0] < 0.25 and v[2] > 0.5:
                    stats["_"]["verify_removed_cat"] += 1
                    continue
                if v and c == 0 and v[0] < 0.5 and v[2] > 0.3:
                    unc = True
                    stats["_"]["verify_uncertain_cat"] += 1
                if v and c == 1 and b[3] - b[1] < 144 and v[0] > 0.8:
                    unc = True
                    stats["_"]["verify_uncertain_person"] += 1
                if V and not v:
                    stats["_"]["verify_missing"] += 1
                keep.append((c, b, sc))
            labels = keep
        stem = Path(f).stem
        key, k = stem.rsplit("_", 1)
        cm = clipmeta.get(key)
        if cm is None:
            stats["_"]["no_clip_meta"] += 1
            continue
        t0 = cm["t0"] + int(k) * cm.get("rate", 1.0)     # wall time of this frame
        kinds = {c for c, _, _ in labels}
        hard = False
        for ws, we, typ, v in windows[key]:
            if not ws <= t0 <= we:
                continue
            if v == "cat" and 0 not in kinds and not unc:
                unc = True
                stats["_"]["teacher_miss_dropped"] += 1
            if typ == "cat" and v == "other" and not kinds:
                hard = True
        day = time.strftime("%Y%m%d", time.localtime(t0))
        split = "train" if day <= TRAIN_END else ("val" if day <= VAL_END else "test")
        if unc:
            stats[split]["uncertain_dropped"] += 1
            continue
        (out / "images" / split).mkdir(parents=True, exist_ok=True)
        (out / "labels" / split).mkdir(parents=True, exist_ok=True)
        dst = out / "images" / split / Path(f).name
        if not dst.exists():
            os.symlink(f, dst)
        W, H = 1280, 720
        with open(out / "labels" / split / (stem + ".txt"), "w") as fh:
            for c, b, s in labels:
                x1, y1, x2, y2 = [max(0, v) for v in b]
                x2, y2 = min(W, x2), min(H, y2)
                fh.write(f"{c} {(x1 + x2) / 2 / W:.6f} {(y1 + y2) / 2 / H:.6f} "
                         f"{(x2 - x1) / W:.6f} {(y2 - y1) / H:.6f}\n")
        stats[split]["frames"] += 1
        stats[split]["hard_negatives"] += hard
        if hard and split == "train":
            d2 = out / "images" / split / ("dup_" + Path(f).name)
            if not d2.exists():
                os.symlink(f, d2)
            (out / "labels" / split / ("dup_" + stem + ".txt")).write_text("")
        stats[split]["cat_frames"] += 0 in kinds
        stats[split]["human_frames"] += 1 in kinds
        stats[split]["empty_frames"] += not kinds
        manifest.append({"f": f, "split": split, "hard": hard, "labels": [(c, [round(v, 1) for v in b], round(s, 3))
                                                             for c, b, s in labels]})
    if a.old:
        old = Path(a.old)
        imgs = sorted((old / "images" / "train").glob("*.jpg"))
        random.Random(0).shuffle(imgs)
        for p in imgs[: a.old_n]:
            dst = out / "images" / "train" / ("old_" + p.name)
            if not dst.exists():
                os.symlink(p, dst)
            lab = old / "labels" / "train" / (p.stem + ".txt")
            txt = lab.read_text() if lab.exists() else ""
            (out / "labels" / "train" / ("old_" + p.stem + ".txt")).write_text(txt)
            stats["train"]["old_synthetic"] += 1
    (out / "data.yaml").write_text(
        f"path: {out}\ntrain: images/train\nval: images/val\ntest: images/test\n"
        "names:\n  0: cat\n  1: human\n")
    json.dump(manifest, open(out / "manifest.json", "w"))
    for s in ("train", "val", "test", "_"):
        print(s, dict(stats[s]))


if __name__ == "__main__":
    main()
