"""Export COCO checkpoints at candidate input sizes to ONNX with NMS (biopc),
for CPU latency benchmarking on the homeserver. Usage: python bench_export.py OUT_DIR"""
import shutil, sys
from pathlib import Path
from ultralytics import YOLO
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
plan = [("yolo11n", (640, 640)), ("yolo11n", (384, 640)), ("yolo11n", (448, 800)), ("yolo11n", (544, 960)),
        ("yolo11s", (384, 640)), ("yolo11s", (640, 640)), ("yolov8n", (384, 640)), ("yolo26n", (384, 640))]
for name, (h, w) in plan:
    try:
        m = YOLO(f"{name}.pt")
        f = m.export(format="onnx", imgsz=(h, w), nms=True, opset=17, simplify=True, batch=1, verbose=False)
        shutil.copy(f, out / f"{name}_{h}x{w}.onnx")
        print("ok", name, h, w, flush=True)
    except Exception as e:
        print("fail", name, h, w, type(e).__name__, str(e)[:120], flush=True)
