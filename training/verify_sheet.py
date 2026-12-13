import json, random, sys
from PIL import Image, ImageDraw
man = json.load(open(sys.argv[1])); V = json.load(open(sys.argv[2])); OUT = sys.argv[3]
groups = {"cat_flag": [], "person_flag": [], "cat_border": []}
n = {0: 0, 1: 0}
for m in man:
    for c, b, sc in m["labels"]:
        v = V.get(f"{m['f']}|{','.join(str(round(x)) for x in b)}")
        if not v: continue
        n[c] += 1
        if c == 0 and v[0] < 0.25 and v[2] > 0.5: groups["cat_flag"].append((m["f"], b, v))
        elif c == 0 and v[0] < 0.5 and v[2] > 0.3: groups["cat_border"].append((m["f"], b, v))
        if c == 1 and v[0] > 0.6: groups["person_flag"].append((m["f"], b, v))
print("cat labels", n[0], "person labels", n[1], {k: len(x) for k, x in groups.items()})
random.seed(7)
for g, items in groups.items():
    S = 240; sh = Image.new("RGB", (6 * S, 4 * S))
    for i, (f, b, v) in enumerate(random.sample(items, min(24, len(items)))):
        im = Image.open(f).convert("RGB")
        side = max(b[2] - b[0], b[3] - b[1]) * 2.2 + 40; cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        bx = (int(cx - side / 2), int(cy - side / 2), int(cx + side / 2), int(cy + side / 2))
        cr = im.crop(bx); d = ImageDraw.Draw(cr)
        d.rectangle([b[0] - bx[0], b[1] - bx[1], b[2] - bx[0], b[3] - bx[1]], outline=(255, 200, 0), width=3)
        cr = cr.resize((S, S)); ImageDraw.Draw(cr).text((4, 4), f"c{v[0]:.2f} p{v[1]:.2f} o{v[2]:.2f} {v[3][:22]}", fill=(255, 255, 0))
        sh.paste(cr, ((i % 6) * S, (i // 6) * S))
    sh.save(f"{OUT}/verify_{g}.jpg", quality=80)
