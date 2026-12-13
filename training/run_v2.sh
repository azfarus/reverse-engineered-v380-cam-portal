#!/bin/bash
# Build the v2 dataset from teacher labels and train the student detectors (biopc).
# Usage: bash run_v2.sh build | train
set -e
cd "$(dirname "$0")"
V=$HOME/cat-detector-data/v2
PY=$V/venv/bin/python
T=$V/teacher.jsonl,$V/teacher_new.jsonl,$V/teacher_new_r.jsonl
COMMON="--clips $V/all_clips.json --judge $V/notif_judge.json"
case "$1" in
build)
    rm -rf $V/ds_pre $V/ds
    $PY build_dataset.py $T $V/frames $V/ds_pre $COMMON
    $PY verify_labels.py $V/ds_pre/manifest.json $V/label_verify.json 2>&1 | grep -E "^(labels|done)"
    $PY build_dataset.py $T $V/frames $V/ds $COMMON --verify $V/label_verify.json \
        --old $HOME/cat-detector-data/yolo --old-n 4000
    rm -rf $V/ds_pre
    ;;
train)
    ( setsid nohup $PY train_v2.py --name v2_yolo11n_640 --model ../runs/yolo11n_cctv/weights/best.pt \
        --data $V/ds/data.yaml --epochs 40 --batch 32 \
        --notes "YOLO11n from the v1 CCTV model, fine-tuned on teacher-labelled stairway frames" \
        > train_v2n.log 2>&1 < /dev/null & )
    sleep 20
    ( setsid nohup $PY train_v2.py --name v2_yolo11s_640 --model yolo11s.pt \
        --data $V/ds/data.yaml --epochs 40 --batch 32 \
        --notes "YOLO11s from COCO, fine-tuned on teacher-labelled stairway frames" \
        > train_v2s.log 2>&1 < /dev/null & )
    ;;
esac
