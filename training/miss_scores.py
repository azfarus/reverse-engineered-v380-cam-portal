"""Max cat/human score of two models over the frames of given missed episodes (biopc).
Usage: python miss_scores.py MISSED_JSON KEY ALL_CLIPS FRAMES_DIR PORTAL_DIR MODEL_DIR_A MODEL_DIR_B"""
import json, sys
from pathlib import Path
import cv2
sys.path.insert(0, sys.argv[5])
import detector
eps = json.load(open(sys.argv[1]))[sys.argv[2]]
clips = json.load(open(sys.argv[3])); FR = Path(sys.argv[4])
models = [detector.Model(f"{d}/model.onnx", f"{d}/model_meta.json") for d in sys.argv[6:8]]

def frames(s, e):
    out = []
    for c in clips:
        r = c.get("rate", 1.0)
        if c["t0"] <= e and s <= c["t0"] + c["dur"] * r:
            key = c.get("key") or c["cam"] + "_" + str(int(c["t0"] * 1000))
            for k in range(int(c["dur"]) + 1):
                t = c["t0"] + k * r
                p = FR / c["cam"] / f"{key}_{k:04d}.jpg"
                if s - 1 <= t <= e + 1 and p.exists():
                    out.append(p)
    return out

for s, e in eps:
    fs = frames(s, e)
    row = []
    for m in models:
        cat = hum = 0.0
        for p in fs:
            img = cv2.cvtColor(cv2.resize(cv2.imread(str(p)), (960, 540)), cv2.COLOR_BGR2RGB)
            for ci, conf, _ in m.detect(img, min_conf=0.05):
                if m.classes[ci] == "cat":
                    cat = max(cat, conf)
                else:
                    hum = max(hum, conf)
        row.append(f"cat {cat:.2f} hum {hum:.2f}")
    print(f"{int(e - s) + 1:3d}s frames {len(fs):2d} | preview {row[0]} | final {row[1]}")
