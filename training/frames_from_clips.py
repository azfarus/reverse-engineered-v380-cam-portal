"""Decode the shipped event clips into JPEG frames for labelling (biopc).

Each clip is MPEG-TS cut from the portal recordings around a stored
notification (see extract_clips.py). Frames are taken at FPS per second at
full camera resolution. File names keep the camera id, the clip start time
in milliseconds and the frame index, so a frame can be traced back to its
notification and to its wall-clock time.

Usage: python frames_from_clips.py CLIPS_DIR OUT_DIR [FPS]
"""
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

CLIPS, OUT = sys.argv[1], sys.argv[2]
FPS = float(sys.argv[3]) if len(sys.argv) > 3 else 1.0
meta = json.load(open(os.path.join(CLIPS, "clips.json")))


def one(m):
    src = os.path.join(CLIPS, m["clip"])
    stem = m.get("key") or f"{m['cam']}_{int(m['t0'] * 1000)}"
    d = os.path.join(OUT, m["cam"])
    os.makedirs(d, exist_ok=True)
    if os.path.exists(os.path.join(d, f"{stem}_0000.jpg")):
        return 0
    r = subprocess.run(["ffmpeg", "-v", "error", "-threads", "1", "-i", src, "-vf", f"fps={FPS}",
                        "-q:v", "2", "-start_number", "0", os.path.join(d, f"{stem}_%04d.jpg")],
                       capture_output=True)
    return r.returncode


with ThreadPoolExecutor(16) as ex:
    bad = sum(1 for rc in ex.map(one, meta) if rc)
n = sum(len(fs) for _, _, fs in os.walk(OUT))
print("clips", len(meta), "failed", bad, "frames", n)
