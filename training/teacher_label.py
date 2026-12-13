"""Run large COCO detectors over the extracted frames (biopc, GPU).

The teachers are YOLO11x and RT-DETR-x, both trained on COCO, run at 1280 px.
Only COCO person (0), cat (15) and dog (16) are kept; dog is recorded because
cats seen from above or in infrared are sometimes called dogs. Raw boxes
with score >= 0.10 are written one JSON line per frame and model, so the
fusion rule can be tuned later without running the models again.

Usage: python teacher_label.py FRAMES_DIR OUT_JSONL
"""
import json
import os
import sys
from pathlib import Path

from ultralytics import RTDETR, YOLO

FR, OUT = Path(sys.argv[1]), sys.argv[2]
files = sorted(str(p) for p in FR.rglob("*.jpg"))
done = set()
# DONE_FROM: extra label files (comma-separated) whose entries count as done
for path in [OUT] + [p for p in os.environ.get("DONE_FROM", "").split(",") if p]:
    if not os.path.exists(path):
        continue
    for line in open(path):
        try:
            r = json.loads(line)
        except ValueError:
            continue          # torn line: that frame is simply labelled again
        done.add((r["m"], r["f"]))
print("frames", len(files), "already", len(done), flush=True)
with open(OUT, "a") as out:
    only = os.environ.get("TEACHERS", "yolo11x,rtdetrx").split(",")
    for name, ctor, ck in (("yolo11x", YOLO, "yolo11x.pt"), ("rtdetrx", RTDETR, "rtdetr-x.pt")):
        if name not in only:
            continue
        model = ctor(ck)
        todo = [f for f in files if (name, f) not in done]
        print(name, "todo", len(todo), flush=True)
        for i in range(0, len(todo), 256):
            part = todo[i:i + 256]
            # this Ultralytics version runs a whole path list as one batch,
            # so feed it 8 paths at a time
            results = (r for k in range(0, len(part), 8)
                       for r in model.predict(part[k:k + 8], imgsz=1280, conf=0.10,
                                              classes=[0, 15, 16], half=True, verbose=False))
            for res in results:
                b = res.boxes
                dets = [[int(c), round(float(s), 4), *[round(float(v), 1) for v in xy]]
                        for c, s, xy in zip(b.cls.tolist(), b.conf.tolist(), b.xyxy.tolist())]
                out.write(json.dumps({"m": name, "f": res.path, "d": dets}) + "\n")
            out.flush()
            print(name, i + len(part), "/", len(todo), flush=True)
