"""Second opinion on every fused label: SigLIP zero-shot on the padded crop (biopc, GPU).

Writes {"<frame>|<x1>,<y1>,<x2>,<y2>": [p_cat, p_person, p_other, top_prompt]} for
each label in a dataset manifest; existing entries in OUT are kept, so it can run
again after more frames are labelled. build_dataset.py --verify uses it to turn
labels SigLIP strongly disagrees with into "unresolved" (frame left out).
Usage: python verify_labels.py MANIFEST_JSON OUT_JSON
"""
import json, os, sys
import torch
from PIL import Image
from transformers import AutoModel, AutoProcessor

MAN, OUT = sys.argv[1:3]
PROMPTS = {
    "cat": ["a photo of a cat", "a black cat", "a cat lying down", "a cat seen from above",
            "a night vision photo of a cat", "a blurry photo of a cat", "a cat's tail", "a kitten"],
    "person": ["a photo of a person", "a person's legs", "a person crouching", "a woman in colourful clothes",
               "a man walking", "a blurry photo of a person", "a person's arm", "a person bending over"],
    "other": ["a pile of shoes", "shoes and sandals", "a black shoe", "a door mat", "a shadow on the floor",
              "a plastic bag", "a black cloth", "an empty tiled floor", "a white wall", "a stair railing",
              "a light switch", "a wooden cabinet", "a bucket", "a broom"],
}
labels = [(k, p) for k, ps in PROMPTS.items() for p in ps]
done = json.load(open(OUT)) if os.path.exists(OUT) else {}
todo = []
for m in json.load(open(MAN)):
    for c, b, sc in m["labels"]:
        key = f"{m['f']}|{','.join(str(round(v)) for v in b)}"
        if key not in done:
            todo.append((key, m["f"], b))
print("labels to check", len(todo), "cached", len(done), flush=True)
name = "google/siglip-so400m-patch14-384"
proc = AutoProcessor.from_pretrained(name)
model = AutoModel.from_pretrained(name, torch_dtype=torch.float16).cuda().eval()
with torch.no_grad():
    ti = proc(text=[p for _, p in labels], padding="max_length", return_tensors="pt").to("cuda")
    tf = model.get_text_features(**ti); tf = getattr(tf, "pooler_output", tf)
    tf = tf / tf.norm(dim=-1, keepdim=True)
for i in range(0, len(todo), 64):
    part = todo[i:i + 64]
    crops = []
    for key, f, b in part:
        im = Image.open(f).convert("RGB")
        w, h = b[2] - b[0], b[3] - b[1]
        side = max(w, h) * 1.3 + 16
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        crops.append(im.crop((int(cx - side / 2), int(cy - side / 2), int(cx + side / 2), int(cy + side / 2))))
    with torch.no_grad():
        ii = proc(images=crops, return_tensors="pt").to("cuda")
        f = model.get_image_features(pixel_values=ii["pixel_values"].half()); f = getattr(f, "pooler_output", f)
        f = f / f.norm(dim=-1, keepdim=True)
        pr = ((f @ tf.T) * model.logit_scale.exp() + model.logit_bias).float().softmax(-1).cpu()
    for (key, _, _), p in zip(part, pr):
        agg = {k: 0.0 for k in PROMPTS}
        for (k, _), v in zip(labels, p.tolist()):
            agg[k] += v
        done[key] = [round(agg["cat"], 4), round(agg["person"], 4), round(agg["other"], 4), labels[int(p.argmax())][1]]
    if i % 1280 == 0:
        print(i + len(part), "/", len(todo), flush=True)
json.dump(done, open(OUT, "w"))
print("done", len(done))
