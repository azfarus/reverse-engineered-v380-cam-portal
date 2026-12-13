"""Contact sheets to eyeball teacher labels (biopc). Usage: python teacher_sheet.py TEACHER CLIPS_JSON OUTDIR MODEL"""
import json, random, sys
from collections import defaultdict
from pathlib import Path
from PIL import Image, ImageDraw
T, CJ, OUT, MODEL = sys.argv[1:5]
random.seed(1)
det = {}
for line in open(T):
    r = json.loads(line)
    if r["m"] == MODEL:
        det[r["f"]] = r["d"]
clips = {}
for m in json.load(open(CJ)):
    clips[f"{m['cam']}_{int(m['t0'] * 1000)}"] = m
def notif_types(f):
    st = Path(f).stem.rsplit("_", 1)
    m = clips.get(st[0])
    if not m: return set()
    t = m["t0"] + int(st[1])
    return {n["type"] for n in m["notifs"] if n["start"] - 1 <= t <= n["end"] + 1}
pos = [f for f, d in det.items() if any(c == 15 and s >= 0.5 for c, s, *_ in d)]
miss = [f for f, d in det.items() if "cat" in notif_types(f) and not any(c in (15, 16) and s >= 0.2 for c, s, *_ in d)]
inwin = [f for f in det if "cat" in notif_types(f)]
print("frames", len(det), "teacher cat>=0.5", len(pos), "frames in old cat windows", len(inwin), "of which teacher sees no cat/dog>=0.2", len(miss))
def sheet(files, name):
    files = random.sample(files, min(30, len(files)))
    W, H = 320, 180
    s = Image.new("RGB", (6 * W, 5 * H))
    for i, f in enumerate(files):
        im = Image.open(f).convert("RGB")
        d = ImageDraw.Draw(im)
        for c, sc, x1, y1, x2, y2 in det[f]:
            if sc >= 0.2:
                col = {15: (255, 160, 0), 0: (60, 140, 255), 16: (255, 0, 255)}[c]
                d.rectangle([x1, y1, x2, y2], outline=col, width=5)
                d.text((x1 + 4, y1 + 4), f"{sc:.2f}", fill=col)
        s.paste(im.resize((W, H)), ((i % 6) * W, (i // 6) * H))
    s.save(f"{OUT}/{name}.jpg", quality=80)
Path(OUT).mkdir(exist_ok=True)
sheet(pos, "teacher_cat")
sheet(miss, "oldcat_teacher_none")
