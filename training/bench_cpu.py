"""CPU latency of candidate ONNX detectors through detector.Model (homeserver).
Usage: ORT_THREADS=n python bench_cpu.py FRAME.jpg MODEL.onnx..."""
import os, sys, time
sys.path.insert(0, "/app")
import numpy as np
from PIL import Image
import detector
img = np.asarray(Image.open(sys.argv[1]).convert("RGB").resize((960, 540)))
for p in sys.argv[2:]:
    m = detector.Model(p, "/app/models/model_meta.json")
    for _ in range(3):
        m.detect(img)
    ts = []
    for _ in range(25):
        t = time.perf_counter(); m.detect(img); ts.append((time.perf_counter() - t) * 1000)
    ts.sort()
    print(f"{os.path.basename(p):24s} threads {os.environ.get('ORT_THREADS')}  median {ts[12]:6.1f} ms  p90 {ts[22]:6.1f} ms", flush=True)
