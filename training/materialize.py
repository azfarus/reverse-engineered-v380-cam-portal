"""Copy a symlinked YOLO dataset into real files, shrunk to MAXSIDE px (biopc).
Labels are normalised, so resizing keeps them valid. Training uses imgsz 640,
so nothing the trainer would see is lost, and the copy is ~4x smaller to ship.
Usage: python materialize.py SRC_DS DST_DS [MAXSIDE]"""
import os, sys, shutil
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from PIL import Image
SRC, DST = Path(sys.argv[1]), Path(sys.argv[2])
MAX = int(sys.argv[3]) if len(sys.argv) > 3 else 640

def one(p):
    rel = p.relative_to(SRC)
    out = DST / rel
    if out.exists():
        return 0
    im = Image.open(p).convert("RGB")
    s = MAX / max(im.size)
    if s < 1:
        im = im.resize((round(im.width * s), round(im.height * s)), Image.BILINEAR)
    im.save(out, quality=92)
    return 1

imgs = sorted((SRC / "images").rglob("*.jpg"))
for d in {(DST / p.relative_to(SRC)).parent for p in imgs}:
    d.mkdir(parents=True, exist_ok=True)
shutil.copytree(SRC / "labels", DST / "labels", dirs_exist_ok=True)
with ProcessPoolExecutor(12) as ex:
    n = sum(ex.map(one, imgs, chunksize=64))
(DST / "data.yaml").write_text((SRC / "data.yaml").read_text().replace(f"path: {SRC}", f"path: {DST}"))
print("images", len(imgs), "written", n)
