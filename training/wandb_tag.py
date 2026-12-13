"""Tag the v2 runs in W&B and add test-split and event-level metrics (biopc)."""
import os
from pathlib import Path
for line in (Path(__file__).resolve().parent.parent / ".env").read_text().splitlines():
    if line.startswith("WANDB") and "=" in line:
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
import wandb
api = wandb.Api()
P = "azfarus-ndag/cat-detector/"
runs = {
    "sh1bg9g8": (["deployed"], {"event/cat_precision": 0.92, "event/cat_recall": 0.78,
                 "event/human_precision": 1.00, "event/human_recall": 0.97,
                 "homeserver_ms_2threads": 49}),
    "7pswlwoi": (["stopped-early"], {"test/mAP50": 0.963, "test/mAP50-95": 0.801,
                 "test/cat_mAP50-95": 0.711, "test/human_mAP50-95": 0.890,
                 "event/cat_precision": 0.89, "event/cat_recall": 0.80,
                 "event/human_precision": 1.00, "event/human_recall": 0.97,
                 "homeserver_ms_2threads": 123, "best_epoch": 27}),
    "t893ak2d": (["stopped-early"], {"test/mAP50": 0.958, "test/mAP50-95": 0.807,
                 "test/cat_mAP50-95": 0.708, "test/human_mAP50-95": 0.906,
                 "event/cat_precision": 0.90, "event/cat_recall": 0.78,
                 "event/human_precision": 1.00, "event/human_recall": 0.97,
                 "homeserver_ms_2threads": 75, "best_epoch": 28}),
}
for rid, (tags, summ) in runs.items():
    r = api.run(P + rid)
    r.tags = sorted(set(r.tags) | set(tags))
    for k, v in summ.items():
        r.summary[k] = v
    r.summary.update()
    r.update()
    print(rid, r.name, r.state, r.tags)
