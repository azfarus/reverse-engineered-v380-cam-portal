"""Sheets of final dataset labels from manifest.json (biopc). Usage: python label_sheet.py DS_DIR OUTDIR"""
import json, random, sys
from PIL import Image, ImageDraw
man = json.load(open(f"{sys.argv[1]}/manifest.json"))
random.seed(5)
def sheet(items, name):
    W, H = 320, 180
    s = Image.new("RGB", (6 * W, 6 * H))
    for i, m in enumerate(random.sample(items, min(36, len(items)))):
        im = Image.open(m["f"]).convert("RGB"); d = ImageDraw.Draw(im)
        for c, b, sc in m["labels"]:
            d.rectangle(b, outline=[(255, 150, 0), (60, 140, 255)][c], width=6)
        s.paste(im.resize((W, H)), ((i % 6) * W, (i // 6) * H))
    s.save(f"{sys.argv[2]}/{name}.jpg", quality=80)
sheet([m for m in man if any(c == 0 for c, _, _ in m["labels"])], "final_cat")
sheet([m for m in man if any(c == 1 for c, _, _ in m["labels"])], "final_person")
sheet([m for m in man if not m["labels"]], "final_empty")
