"""Zero-shot judge of old notification thumbnails with SigLIP (biopc, GPU).

Each old notification stored a crop of the detected box. A strong
image-text model scores the crop against prompts for a cat, a person and
the look-alikes that fooled the old detector. The result marks each old
notification as a likely real cat / real person / false flag, which decides
whether frames around it may be used as negatives.

Usage: python clip_notifs.py NOTIFICATIONS_JSON NOTIF_DIR OUT_JSON
"""
import json
import sys
from pathlib import Path

import torch
from PIL import Image
from transformers import AutoModel, AutoProcessor

NJ, ND, OUT = sys.argv[1:4]
PROMPTS = {
    "cat": ["a photo of a cat", "a cat seen from above", "a black and white night vision photo of a cat",
            "a blurry photo of a cat walking", "a cat lying on the floor"],
    "human": ["a photo of a person", "a person's legs", "a person's head and shoulders",
              "a blurry photo of a person walking", "a person's arm", "a person's feet"],
    "other": ["a light switch on a wall", "a black decorative metal pattern on a stair railing",
              "shoes and sandals on the floor", "a shadow on a wall", "a white digit on a dark background",
              "an empty dark image", "a door mat", "a plastic bag", "a plain wall", "a staircase",
              "a wooden cabinet", "a bucket"],
}
labels = [(k, p) for k, ps in PROMPTS.items() for p in ps]
name = "google/siglip-so400m-patch14-384"
proc = AutoProcessor.from_pretrained(name)
model = AutoModel.from_pretrained(name, torch_dtype=torch.float16).cuda().eval()
with torch.no_grad():
    ti = proc(text=[p for _, p in labels], padding="max_length", return_tensors="pt").to("cuda")
    tf = model.get_text_features(**ti)
    tf = tf / tf.norm(dim=-1, keepdim=True)
rows = json.load(open(NJ))
out = {}
batch = []


def flush():
    imgs = [Image.open(p).convert("RGB") for _, p in batch]
    with torch.no_grad():
        ii = proc(images=imgs, return_tensors="pt").to("cuda")
        f = model.get_image_features(pixel_values=ii["pixel_values"].half())
        f = f / f.norm(dim=-1, keepdim=True)
        logits = (f @ tf.T) * model.logit_scale.exp() + model.logit_bias
        pr = logits.float().softmax(-1).cpu()
    for (nid, _), p in zip(batch, pr):
        agg = {k: 0.0 for k in PROMPTS}
        for (k, _), v in zip(labels, p.tolist()):
            agg[k] += v
        top = labels[int(p.argmax())][1]
        out[nid] = {**{k: round(v, 4) for k, v in agg.items()}, "top": top}
    batch.clear()


for r in rows:
    if not r.get("thumb"):
        continue
    p = Path(ND) / r["camera_id"] / r["thumb"]
    if p.exists():
        batch.append((r["id"], p))
    if len(batch) == 64:
        flush()
if batch:
    flush()
json.dump(out, open(OUT, "w"))
by = {}
for r in rows:
    j = out.get(r["id"])
    if j:
        k = max(("cat", "human", "other"), key=lambda x: j[x])
        by.setdefault(r["type"], {}).setdefault(k, 0)
        by[r["type"]][k] += 1
print("old notification type -> judged as:", by)
