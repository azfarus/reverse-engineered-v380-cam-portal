#!/usr/bin/env python3
"""Replay recorded video through the detection pipeline, offline.

The live portal feeds frames from the HLS stream into detector.Pipeline.
This tool feeds frames decoded from MPEG-TS files instead, with the same
sample rate and frame size, and prints the events the pipeline would have
reported. It is how thresholds and models are compared without waiting for
real cats: run it on the same footage with two settings and compare.

Usage:
  python tools/replay.py [--model models/model.onnx] [--meta models/model_meta.json]
                         [--fps 2] [--json out.jsonl] [--jobs 4] FILE.ts [FILE.ts ...]

Wall-clock time of each frame: with --clips (the dataset clips.json files)
a clip's t0 and rate are used, so frame time is t0 + media_time * rate
(rate > 1 for old 20 fps-stamped night recordings); otherwise a file name
<t0_unix>_<dur>.ts or YYYYmmdd-HHMMSS.ts gives the start; otherwise 0. Settings such as
MIN_HITS or CROP_PASS are read from the environment exactly as in the portal.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("DETECT", "1")
import detector  # noqa: E402


def t0_of(path):
    stem = Path(path).stem
    try:
        return float(stem.split("_")[0]) if "_" in stem else time.mktime(
            time.strptime(stem, "%Y%m%d-%H%M%S"))
    except ValueError:
        return 0.0


_model = None


def _load(model, meta):
    global _model
    if _model is None:
        _model = detector.Model(model, meta)
    return _model


def replay(args):
    path, model, meta, fps, t0, rate = args
    m = _load(model, meta)
    w, h = detector.FRAME_W, detector.FRAME_H
    pipe = detector.Pipeline(m, {})
    t0 = t0_of(path) if t0 is None else t0
    cmd = ["ffmpeg", "-v", "error", "-threads", "1", "-i", path, "-vf", f"fps={fps},scale={w}:{h}",
           "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    import numpy as np
    n = w * h * 3
    k = 0
    events = {}
    tick = time.perf_counter()
    while True:
        buf = p.stdout.read(n)
        if len(buf) < n:
            break
        frame = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
        ts = t0 + k / fps * rate
        k += 1
        for kind, ev, extra in pipe.feed(ts, frame):
            events[id(ev)] = ev
    for kind, ev, extra in pipe.flush(t0 + k / fps * rate):
        events[id(ev)] = ev
    p.wait()
    out = []
    for ev in events.values():
        out.append({"start": round(ev["start_ts"], 2), "end": round(ev["end_ts"], 2),
                    "types": {c: {"peak": round(i["peak"], 3), "hits": i["hits"],
                                  "ts": round(i["best"][1], 2),
                                  "box": [round(v, 1) for v in i["best"][2]]}
                              for c, i in ev["types"].items()}})
    out.sort(key=lambda e: e["start"])
    return {"file": path, "t0": t0, "rate": rate, "frames": k, "seconds": round(time.perf_counter() - tick, 2),
            "stats": pipe.stats, "infer_ms": round(m.infer_ms, 1), "events": out}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--model", default=str(HERE / "models" / "model.onnx"))
    ap.add_argument("--meta", default=str(HERE / "models" / "model_meta.json"))
    ap.add_argument("--fps", type=float, default=detector.SAMPLE_FPS)
    ap.add_argument("--json", default=None, help="append one JSON line per file here")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--clips", default="", help="comma-separated clips.json files with t0/rate per clip")
    a = ap.parse_args()
    known = {}
    for cj in filter(None, a.clips.split(",")):
        for c in json.load(open(cj)):
            known[f"{c.get('dir', '')}/{c['clip']}".lstrip("/")] = (c["t0"], c.get("rate", 1.0))
    out = open(a.json, "a") if a.json else None
    def meta_of(f):
        parts = Path(f).parts
        return known.get("/".join(parts[-3:]), known.get("/".join(parts[-2:]), (None, 1.0)))
    jobs = [(f, a.model, a.meta, a.fps, *meta_of(f)) for f in a.files]
    it = map(replay, jobs) if a.jobs <= 1 else ProcessPoolExecutor(a.jobs).map(replay, jobs, chunksize=4)
    for r in it:
        if out:
            out.write(json.dumps(r) + "\n")
            out.flush()
        evs = ", ".join(f"{time.strftime('%H:%M:%S', time.localtime(e['start']))} "
                        f"{'+'.join(e['types'])} {int(e['end'] - e['start'])}s" for e in r["events"])
        print(f"{Path(r['file']).name}: {r['frames']} frames, {r['seconds']} s, "
              f"{r['stats']['detect_runs']} detector runs, {len(r['events'])} events {evs}", flush=True)


if __name__ == "__main__":
    main()
