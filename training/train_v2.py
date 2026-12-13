"""Fine-tune the v2 cat/person detector on the domain dataset (biopc, GPU).

Starts from the previous deployed detector (runs/yolo11n_cctv best.pt) or a
COCO checkpoint, trains on build_dataset.py output, and logs every epoch to
Weights & Biases (project "cat-detector") with our own callbacks, because the
built-in Ultralytics integration names the project after the output path.

Usage: python train_v2.py --name v2_yolo11n_640 --model ../runs/yolo11n_cctv/weights/best.pt
                          --data ~/cat-detector-data/v2/ds/data.yaml [--imgsz 640 --epochs 60 --batch 32]
"""
import argparse
import os
from pathlib import Path

for line in Path(__file__).resolve().parent.parent.joinpath(".env").read_text().splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

import wandb  # noqa: E402
from ultralytics import YOLO, settings  # noqa: E402

settings.update({"wandb": False})

ap = argparse.ArgumentParser()
ap.add_argument("--name", required=True)
ap.add_argument("--model", required=True)
ap.add_argument("--data", required=True)
ap.add_argument("--imgsz", type=int, default=640)
ap.add_argument("--epochs", type=int, default=60)
ap.add_argument("--batch", type=int, default=32)
ap.add_argument("--lr0", type=float, default=0.002)
ap.add_argument("--project", default=str(Path(__file__).resolve().parent.parent / "runs"))
ap.add_argument("--notes", default="")
ap.add_argument("--fraction", type=float, default=1.0)
ap.add_argument("--cache", default="ram")
a = ap.parse_args()

cfg = dict(data=a.data, epochs=a.epochs, imgsz=a.imgsz, batch=a.batch, workers=8, patience=15,
           optimizer="AdamW", lr0=a.lr0, cos_lr=True, seed=42, cache=a.cache, save_period=5, fraction=a.fraction,
           mosaic=0.5, close_mosaic=10, scale=0.4, translate=0.1, fliplr=0.5, erasing=0.2,
           hsv_s=0.5, hsv_v=0.4, plots=True, project=a.project, name=a.name, exist_ok=True)
run = wandb.init(project="cat-detector", name=a.name, job_type="train", notes=a.notes,
                 config={**cfg, "init_model": a.model}, tags=["v2", "domain"])
print("W&B run:", run.url, flush=True)
model = YOLO(a.model)


def on_fit_epoch_end(tr):
    log = {k: float(v) for k, v in (tr.metrics or {}).items()}
    log.update({k: float(v) for k, v in tr.label_loss_items(tr.tloss, prefix="train").items()})
    for i, g in enumerate(tr.optimizer.param_groups):
        log[f"lr/pg{i}"] = g["lr"]
    wandb.log(log, step=tr.epoch + 1)


def on_train_end(tr):
    d = Path(tr.save_dir)
    imgs = {p.stem: wandb.Image(str(p)) for p in d.glob("*.png")}
    imgs.update({p.stem: wandb.Image(str(p)) for p in d.glob("val_batch*_pred.jpg")})
    wandb.log({f"plots/{k}": v for k, v in imgs.items()})
    best = d / "weights" / "best.pt"
    if best.exists():
        art = wandb.Artifact(a.name, type="model", metadata={"metrics": {k: float(v) for k, v in
                                                                         (tr.metrics or {}).items()}})
        art.add_file(str(best))
        run.log_artifact(art)


model.add_callback("on_fit_epoch_end", on_fit_epoch_end)
model.add_callback("on_train_end", on_train_end)
model.train(**cfg)
m = model.val(data=a.data, split="test", imgsz=a.imgsz, batch=16, plots=False)
wandb.summary.update({"test/mAP50": float(m.box.map50), "test/mAP50-95": float(m.box.map),
                      "test/cat_mAP50-95": float(m.box.maps[0]), "test/human_mAP50-95": float(m.box.maps[1])})
wandb.finish()
