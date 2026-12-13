"""Wall-clock seconds per media second for every recording (homeserver).

Recordings made before the FLV recorder were stamped at a fixed 20 fps, but
the camera sends 15 fps at night, so a 300 s file holds only ~200 s of media
time. Uses the portal's recording index (recindex.db) and the gap to the next
file, with the same rule as app.py: rate = gap / media duration when that is
between 1.02 and 1.6 and the file is fixed-rate, else 1.0.
"""
import json
import os
import sqlite3
import time


def seg_start(name):
    return time.mktime(time.strptime(os.path.basename(name)[:-3], "%Y%m%d-%H%M%S"))


def load_rates(db_path):
    """-> {"cam/name.ts": (start, rate)}"""
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    by_cam = {}
    for cam, name, info in c.execute("select cam, name, info from segidx"):
        try:
            j = json.loads(info)
        except ValueError:
            continue
        by_cam.setdefault(cam, []).append((seg_start(name), name, j.get("duration") or 0, j.get("fixed_rate")))
    out = {}
    for cam, rows in by_cam.items():
        rows.sort()
        for i, (st, name, dur, fixed) in enumerate(rows):
            r = 1.0
            if fixed and dur > 0 and i + 1 < len(rows):
                q = (rows[i + 1][0] - st) / dur
                r = q if 1.02 < q < 1.6 else 1.0
            out[f"{cam}/{name}"] = (st, r)
    return out


def rate_at(rates, cam, t):
    """Rate of the recording of `cam` that contains wall time t."""
    best = None
    for k, (st, r) in rates.items():
        if k.startswith(cam + "/") and st <= t and (best is None or st > best[0]):
            best = (st, r)
    return best[1] if best else 1.0
