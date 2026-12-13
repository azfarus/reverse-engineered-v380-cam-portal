# Training the cat and person detector

This directory holds the offline pipeline that produced the detector the portal
runs. It is not a single program. It is a sequence of small scripts, each doing
one stage, each writing files the next stage reads. They were run by hand, in
the order below, across three machines, and they are kept here so the work can
be repeated or extended rather than reconstructed from memory.

## How to read this document

The first section explains the idea behind the pipeline, because the stage list
makes little sense without it. The second lists the machines involved, since
almost every script header names one. The third walks through the stages in
order. The last one records where the data and the finished model live.

## The idea

The first version of the detector was a YOLO model trained on general photographs
from the COCO dataset, plus synthetic images made by pasting cats into camera
frames. It had never seen a single real labelled frame of the actual stairway,
and it showed: it called the black cat a person, it fired on the shoes by the
door and on the ornaments in the railing, and it sent a few hundred false
notifications over a couple of days.

The second version fixes that by teaching a small model what this one camera
actually looks like. The difficulty is that nobody wants to draw thousands of
boxes by hand, so the labels come from models instead. Two large detectors are
run over the frames offline, where there is no real-time budget to respect and a
GPU is available. Their disagreements are arbitrated per object, a vision and
language model is asked to confirm each surviving box, and the result becomes
the training set for a small model that has to run on the home server's CPU.
This is knowledge distillation: the large models are the teachers, the small one
is the student.

The student ends up better than either teacher on this camera, which sounds
backwards but is not. The teachers know eighty object classes and any scene; the
student knows two classes and one stairway, and it has been told explicitly that
the shoes and the railing ornaments are background. Specialisation beats scale
when the scene never changes.

## The machines

| Name | Role |
|---|---|
| `azfarus-homeserver` | Runs the portal and holds the recordings. Clips are extracted here, inside a one-shot container built from the portal image, so the extraction code can import the portal's own modules. |
| `biopc` | A lab machine with an RTX 3090. Everything that needs a GPU runs here: the teachers, the label verifier, the training itself and the export. |
| `ndagpc` | A second lab machine, used only for the CPU replay sweeps, so that scoring many pipeline settings did not tie up the GPU box or the home server. |

## The stages

**Collecting material.** `rates.py` measures, for every recording, how many
seconds of wall clock each second of media covers, which matters because night
footage runs at a lower frame rate. `kf_motion.py` scans keyframes for motion.
`extract_clips.py` and `extract_motion_clips.py` then cut the interesting spans
out of the recordings into clips, the first guided by the old notifications and
the second by raw motion so that the set is not limited to what the old detector
already noticed. `add_rates.py` stamps the measured rate onto each clip entry.
`frames_from_clips.py` decodes the clips into JPEG frames for labelling.

**Judging the old alerts.** `clip_notifs.py` runs SigLIP, a zero-shot image and
text model, over the thumbnails of the old notifications, which gives a cheap
first opinion on which of them were real. `judge_sheet.py` lays those verdicts
out as contact sheets so a person can scan them quickly.

**Labelling with teachers.** `teacher_label.py` runs the two large COCO
detectors, YOLO11x and RT-DETR-x, over every extracted frame at high resolution
on the GPU, and writes their raw detections to JSONL. `teacher_sheet.py` and
`sheet_solo.py` render those detections for inspection, the second showing only
the boxes one teacher reports and the other misses, which is where the
interesting disagreements are.

**Fusing and verifying.** `build_dataset.py` turns the teachers' raw detections
into YOLO labels: it matches their boxes against each other, arbitrates the
class per object rather than per frame, and assembles the dataset directory.
`verify_labels.py` then asks SigLIP about every fused label, cropped and padded,
as a second opinion, and `build_dataset.py` is run again with that verdict file
so that labels the verifier rejects are dropped. `label_sheet.py` renders the
final labels for a last look, `materialize.py` turns the symlinked dataset into
real shrunk files, and `uncertain_stats.py` and `miss_scores.py` report on the
cases the pipeline was least sure about.

**Training.** `train_v2.py` fine-tunes a YOLO11n model on the dataset and logs
to Weights and Biases under the project `cat-detector`, using its own callbacks
rather than the Ultralytics integration, which would otherwise name the project
after the output path. `run_v2.sh` is the driver that runs the build and the
training end to end; it trains both a YOLO11n and a YOLO11s variant so the two
can be compared.

**Choosing and exporting.** `bench_export.py` exports candidate checkpoints to
ONNX at several input sizes with non-maximum suppression inside the graph, and
`bench_cpu.py` times them on the home server's own CPU through the portal's
loader, which is how the deployed input size was chosen. `bench_results.txt`
holds those measurements. `export_student.py` exports the chosen model for the
portal and picks its score thresholds.

**Scoring the result.** `sweep.sh` replays the held-out test clips through the
portal's real pipeline under several settings and scores them, and
`eval_events.py` compares whole systems at the level of events rather than
frames, which is the level a person actually experiences: one notification per
visit, not one per frame. `event_sheet.py` renders a system's false alerts and
missed episodes for inspection. `wandb_tag.py` writes the test-split and
event-level numbers back onto the Weights and Biases runs.

## A caveat worth keeping in mind

The evaluation treats the fused teacher labels as ground truth, so it cannot
measure the cases where the teachers were wrong together. Inspection found real
black cats that both teachers had missed. The event-level numbers against the
old notification history are the more trustworthy of the two measurements, and
they are the ones quoted in `portal/README.md`.

## Where the data and the model live

The frames, clips, teacher label files and dataset are on `biopc` under
`~/cat-detector-data`, roughly fifteen gigabytes, and are not in this
repository. The finished model is, as `portal/models/model.onnx` with its
`model_meta.json`, which records the input size, the classes, the thresholds and
the validation scores. The training runs are in Weights and Biases under the
project `cat-detector`; the deployed model is the run named `v2_yolo11n_640`.
