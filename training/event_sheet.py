"""Contact sheet of one system's false alerts or missed episodes (biopc).
False alerts show the frame nearest the best detection with its box; misses show
the middle of the ground-truth episode with the teachers' labels.
Usage: python event_sheet.py DUMP_JSON "SYSTEM|cls|fp" ALL_CLIPS FRAMES_DIR OUT.jpg"""
import json, sys
from pathlib import Path
from PIL import Image, ImageDraw
D = json.load(open(sys.argv[1])); key = sys.argv[2]; clips = json.load(open(sys.argv[3]))
FR = Path(sys.argv[4]); OUT = sys.argv[5]
cls = key.split("|")[1]

def frame_at(t):
    best = None
    for c in clips:
        r = c.get("rate", 1.0)
        if c["t0"] <= t <= c["t0"] + c["dur"] * r:
            k = int(round((t - c["t0"]) / r))
            p = FR / c["cam"] / f"{c.get('key') or c['cam'] + '_' + str(int(c['t0'] * 1000))}_{k:04d}.jpg"
            if p.exists():
                return p
    return best

items = D[key][:36]
W, H = 320, 180
sheet = Image.new("RGB", (6 * W, 6 * H))
for i, e in enumerate(items):
    if isinstance(e, dict):
        b = e.get("best", {}).get(cls)
        t = b[0] if b and b[0] else e["start"]
        box = [v * 4 / 3 for v in b[1]] if b else None      # 960x540 -> 1280x720
        label = f"{b[2]:.2f}" if b else ""
    else:
        t, box, label = (e[0] + e[1]) / 2, None, f"miss {int(e[1] - e[0])}s"
    p = frame_at(t)
    if not p:
        continue
    im = Image.open(p).convert("RGB"); d = ImageDraw.Draw(im)
    if box:
        d.rectangle(box, outline=(255, 60, 60), width=6)
    im = im.resize((W, H)); ImageDraw.Draw(im).text((4, 4), label, fill=(255, 255, 0))
    sheet.paste(im, ((i % 6) * W, (i // 6) * H))
sheet.save(OUT, quality=80)
print(len(items), "items")
