"""Runs on the homeserver inside a one-shot cam-portal image container.

Cuts stream-copied MPEG-TS clips (no re-encode) around every stored
notification so the footage can be shipped to biopc for teacher labelling.
Legacy recordings were stamped at a fixed 20 fps while the camera sends
15 fps at night, so their media time runs short of wall time by the file's
"rate"; seeking is done in media time (wall offset / rate) and each clip
records its rate so frame k of the clip is at wall time t0 + k * rate.

Usage: python extract_clips.py OUT_DIR RECINDEX_DB [--night-only]
"""
import glob, json, os, sqlite3, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rates import load_rates

REC = "/recordings"
DB = "/data/notifications.db"
OUT = sys.argv[1]
RATES = load_rates(sys.argv[2])
NIGHT_ONLY = "--night-only" in sys.argv
PAD, MERGE = 4.0, 4.0


def seg_start(p):
    return time.mktime(time.strptime(os.path.basename(p)[:-3], "%Y%m%d-%H%M%S"))


def main():
    db = sqlite3.connect(DB)
    meta = []
    for cam in sorted(os.listdir(REC)):
        files = sorted(glob.glob(f"{REC}/{cam}/*.ts"))
        if not files:
            continue
        segs = [(seg_start(p), p) for p in files]
        rows = db.execute("select id,type,start_ts,end_ts,peak,frames from notifications "
                          "where camera_id=? and start_ts>=? order by start_ts",
                          (cam, segs[0][0])).fetchall()
        wins = []
        for nid, typ, s, e, peak, fr in rows:
            s, e = s - PAD, e + PAD
            n = {"id": nid, "type": typ, "start": s + PAD, "end": e - PAD, "peak": peak}
            if wins and s - wins[-1]["end"] < MERGE:
                wins[-1]["end"] = max(wins[-1]["end"], e)
                wins[-1]["notifs"].append(n)
            else:
                wins.append({"start": s, "end": e, "notifs": [n]})
        os.makedirs(f"{OUT}/{cam}", exist_ok=True)
        for w in wins:
            for i, (st, p) in enumerate(segs):
                en = segs[i + 1][0] if i + 1 < len(segs) else st + 300
                a, b = max(w["start"], st), min(w["end"], en)
                if b - a < 1:
                    continue
                r = RATES.get(f"{cam}/{os.path.basename(p)}", (0, 1.0))[1]
                if NIGHT_ONLY and r <= 1.0:
                    continue
                off = max(0.0, int((a - st) / r // 2) * 2.0)  # media seconds; GOP 2 s, seek snaps here
                dur = (b - st) / r - off                         # media seconds
                t0 = st + off * r
                name = f"{OUT}/{cam}/{int(t0)}_{int(round(dur))}.ts"
                if not os.path.exists(name):
                    subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{off:.2f}", "-i", p,
                                    "-t", f"{dur:.2f}", "-c", "copy", "-y", name], check=False)
                meta.append({"cam": cam, "clip": os.path.relpath(name, OUT), "t0": t0, "dur": dur,
                             "rate": round(r, 4), "key": f"{cam}_{int(t0 * 1000)}", "notifs": w["notifs"]})
        print(cam, len(wins), "windows", flush=True)
    with open(f"{OUT}/clips.json", "w") as f:
        json.dump(meta, f)


main()
