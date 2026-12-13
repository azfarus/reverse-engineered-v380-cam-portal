"""Export a trained student for the portal and pick its thresholds (biopc).

Writes OUT_DIR/model.onnx (in-graph NMS, opset 17, static 16:9 input) and
OUT_DIR/model_meta.json. Thresholds come from the validation days:
  * "thresholds" (a detection may join a track): 0.25 for both classes;
  * "confirm" (a track's top-3 mean must reach it): the lowest confidence at
    which the class reaches PREC precision on validation, kept within 0.35-0.75.
Usage: python export_student.py BEST_PT DATA_YAML OUT_DIR [--imgsz 384,640] [--prec 0.9]
"""
import argparse, json, shutil
from pathlib import Path
import numpy as np
from ultralytics import YOLO

ap = argparse.ArgumentParser()
ap.add_argument("pt"); ap.add_argument("data"); ap.add_argument("out")
ap.add_argument("--imgsz", default="384,640")
ap.add_argument("--prec", type=float, default=0.9)
ap.add_argument("--name", default=None, help="model name for the meta file (default: run directory)")
a = ap.parse_args()
h, w = map(int, a.imgsz.split(","))
out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
m = YOLO(a.pt)
r = m.val(data=a.data, split="val", imgsz=640, batch=16, plots=False, verbose=False, workers=4)
px = np.linspace(0, 1, 1000)
confirm = {}
for i, name in enumerate(["cat", "human"]):
    p = r.box.p_curve[i]
    ok = np.where(p >= a.prec)[0]
    c = float(px[ok[0]]) if len(ok) else 0.75
    confirm[name] = round(min(0.75, max(0.35, c)), 2)
    rc = float(r.box.r_curve[i][int(c * 999)])
    print(f"{name}: precision {a.prec} reached at conf {c:.2f} (recall there {rc:.2f}) -> confirm {confirm[name]}")
f = m.export(format="onnx", imgsz=(h, w), nms=True, opset=17, simplify=True, batch=1, verbose=False)
shutil.copy(f, out / "model.onnx")
meta = {"model": a.name or Path(a.pt).parent.parent.name, "imgsz": [h, w], "frame_width": 960, "frame_height": 540,
        "classes": ["cat", "human"], "thresholds": {"cat": 0.25, "human": 0.25}, "confirm": confirm,
        "val": {"mAP50": round(float(r.box.map50), 4), "mAP50-95": round(float(r.box.map), 4)},
        "notes": "v2: trained on teacher-labelled stairway footage; whole-frame detection inside the event pipeline"}
(out / "model_meta.json").write_text(json.dumps(meta, indent=2) + "\n")
print(json.dumps(meta))
