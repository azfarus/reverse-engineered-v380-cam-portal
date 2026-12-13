"""Runs on the homeserver (one-shot container, nice 19).

Decodes only keyframes (one every 2 s) of every recording at 320x180 gray
and stores a per-keyframe change score. Cheap way to find motion episodes,
including ones the current detector never reported.
Usage: python kf_motion.py OUT_JSONL
"""
import glob, json, os, subprocess, sys
import numpy as np

REC = "/recordings"
OUT = sys.argv[1]
W, H = 320, 180
mask = np.ones((H, W), bool)
mask[: int(0.09 * H), int(0.66 * W):] = False   # clock overlay
mask[int(0.92 * H):, int(0.92 * W):] = False    # "Rec" overlay
mask[: int(0.10 * H), : int(0.10 * W)] = False  # "1080P" overlay (room cam)
done = set()
if os.path.exists(OUT):
    for line in open(OUT):
        done.add(json.loads(line)["file"])
with open(OUT, "a") as out:
    for p in sorted(glob.glob(f"{REC}/*/*.ts"))[:-4]:
        rel = os.path.relpath(p, REC)
        if rel in done:
            continue
        r = subprocess.run(["ffmpeg", "-v", "error", "-threads", "1", "-skip_frame", "nokey", "-i", p,
                            "-vsync", "0", "-vf", f"scale={W}:{H},format=gray", "-f", "rawvideo", "-"],
                           capture_output=True)
        n = len(r.stdout) // (W * H)
        if n < 2:
            continue
        fr = np.frombuffer(r.stdout[: n * W * H], np.uint8).reshape(n, H, W).astype(np.int16)
        d = np.abs(np.diff(fr, axis=0)) > 25
        score = (d & mask).sum(axis=(1, 2)) / mask.sum()
        bright = fr.mean(axis=(1, 2))
        out.write(json.dumps({"file": rel, "n": n, "score": [round(float(x), 4) for x in score],
                              "bright": [round(float(x), 1) for x in bright]}) + "\n")
        out.flush()
