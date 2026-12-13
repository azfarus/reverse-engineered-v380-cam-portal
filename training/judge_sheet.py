"""Contact sheets of old notification thumbnails grouped by SigLIP verdict (biopc)."""
import json, random, sys
from pathlib import Path
from PIL import Image, ImageDraw
NJ, ND, JJ, OUT = sys.argv[1:5]
rows = {r["id"]: r for r in json.load(open(NJ))}
J = json.load(open(JJ))
random.seed(2)
Path(OUT).mkdir(exist_ok=True)
groups = {}
for nid, j in J.items():
    r = rows[int(nid)]
    k = max(("cat", "human", "other"), key=lambda x: j[x])
    groups.setdefault((r["type"], k), []).append((r, j))
for (typ, k), items in sorted(groups.items()):
    print(typ, "->", k, len(items))
    items = random.sample(items, min(48, len(items)))
    S = 160
    s = Image.new("RGB", (8 * S, 6 * S))
    for i, (r, j) in enumerate(items):
        im = Image.open(Path(ND) / r["camera_id"] / r["thumb"]).convert("RGB")
        im.thumbnail((S, S))
        c = Image.new("RGB", (S, S)); c.paste(im, ((S - im.width) // 2, (S - im.height) // 2))
        ImageDraw.Draw(c).text((3, 3), f"{j[k]:.2f}", fill=(255, 255, 0))
        s.paste(c, ((i % 8) * S, (i // 8) * S))
    s.save(f"{OUT}/judge_{typ}_as_{k}.jpg", quality=80)
