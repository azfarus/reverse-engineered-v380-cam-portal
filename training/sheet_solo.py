"""Sheets of boxes one teacher reports and the other does not (biopc).
Usage: python sheet_solo.py TEACHER OUTDIR"""
import json, random, sys
from collections import defaultdict
from PIL import Image, ImageDraw
sys.path.insert(0, ".")
from build_dataset import MAP, iou
per = defaultdict(dict)
for line in open(sys.argv[1]):
    r = json.loads(line); per[r["f"]][r["m"]] = r["d"]
groups = defaultdict(list)
for f, pm in per.items():
    if len(pm) < 2: continue
    for m, dets in pm.items():
        for c, s, *b in dets:
            if MAP[c] == 2: continue
            other = [d for mm, ds in pm.items() if mm != m for d in ds if MAP[d[0]] == MAP[c] and iou(d[2:], b) >= 0.3]
            if other: continue
            band = "hi" if s >= 0.5 else ("mid" if s >= 0.3 else None)
            if band: groups[(m, MAP[c], band)].append((f, s, b))
random.seed(3)
for (m, c, band), items in sorted(groups.items()):
    print(m, ["cat", "human"][c], band, len(items))
    items = random.sample(items, min(24, len(items)))
    S = 240
    sheet = Image.new("RGB", (6 * S, 4 * S))
    for i, (f, s, b) in enumerate(items):
        im = Image.open(f).convert("RGB")
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        side = max(b[2] - b[0], b[3] - b[1]) * 2.2 + 40
        box = (int(cx - side / 2), int(cy - side / 2), int(cx + side / 2), int(cy + side / 2))
        cr = im.crop(box)
        d = ImageDraw.Draw(cr)
        d.rectangle([b[0] - box[0], b[1] - box[1], b[2] - box[0], b[3] - box[1]], outline=(255, 200, 0), width=3)
        cr = cr.resize((S, S))
        ImageDraw.Draw(cr).text((4, 4), f"{s:.2f}", fill=(255, 255, 0))
        sheet.paste(cr, ((i % 6) * S, (i // 6) * S))
    sheet.save(f"{sys.argv[2]}/solo_{m}_{['cat','human'][c]}_{band}.jpg", quality=80)
