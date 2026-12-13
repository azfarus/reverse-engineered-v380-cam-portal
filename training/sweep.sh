#!/bin/bash
# Replay the test clips under several pipeline settings and score them (ndagpc, CPU).
# Usage: bash sweep.sh MODEL_DIR TAG "name|ENV=V ENV2=V2" ...
R=$HOME/cat-detector-azfarus/replay
PY=$HOME/cat-detector-azfarus/venv/bin/python
M=$1; TAG=$2; shift 2
specs=()
for cfg in "$@"; do
    name=${cfg%%|*}; envs=${cfg#*|}
    out=$R/r_${TAG}_${name}.jsonl
    rm -f $out
    (cd $R/portal && env ORT_THREADS=1 $envs $PY tools/replay.py --model $M/model.onnx --meta $M/model_meta.json \
        --clips $R/all_clips.json --jobs 22 --json $out $(cat $R/test_files.txt) > $out.log 2>&1)
    specs+=("$TAG $name=$out")
done
cd $R && $PY eval_events.py teacher.jsonl,teacher_new.jsonl,teacher_new_r.jsonl all_clips.json notifications.json \
    --since 20261209 --replay "${specs[@]}" --dump $R/dump_$TAG.json
