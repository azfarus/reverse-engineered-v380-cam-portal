# Camera portal

This repository holds everything for the home camera system that runs at
`cams.azfarus.lan`: the web portal that records and shows the cameras, and the
training pipeline that produced the cat and person detector the portal uses.
Until now these two halves lived only on the machines that ran them, the portal
on the home server and the training scripts in a scratch directory. This
repository is now the single place they live, and the machines are treated as
places the code is deployed to rather than places it is kept.

## How to read this document

The first section describes the layout, so you can find the part you want. The
sections after it cover the two pipelines, how to deploy the portal, and what
has deliberately been left out of the repository and why. Each directory also
has its own documentation: `portal/README.md` is the long operator's manual for
the running system, `portal/docs/design-v2.md` explains how the detection
pipeline was designed, and `training/README.md` describes the training stages in
the order they run.

## Layout

| Path | What it is |
|---|---|
| `portal/` | The web portal: the Flask application, the camera protocol client, the recorder, the detector and the browser front end. This is the whole deployable unit, including its `Dockerfile` and `docker-compose.yml`. |
| `portal/models/` | The exported detector weights the portal loads at runtime, in ONNX form. |
| `portal/docs/` | Design notes for the second version of the detection pipeline. |
| `training/` | The offline pipeline that built the dataset and trained the detector, from pulling clips off the server through to exporting the model that `portal/models/` holds. |
| `devtools/` | Small helpers used while developing: a local preview server for the front end, a recorder test, a contact-sheet generator, and browser tests driven with Puppeteer. |

## The two pipelines

**The portal** is one Python process behind Gunicorn. For each camera it runs a
reader that speaks the camera's own protocol, pipes the video into FFmpeg, and
tees it into both a live HLS stream and five-minute recording files. Nothing is
re-encoded, which is what lets the whole system run on an old four-core desktop.
Alongside that, a detector samples the live stream at a few frames a second and
raises a notification when it is confident a cat or a person is there. The full
explanation, including every environment variable and every control in the user
interface, is in `portal/README.md`.

**The training pipeline** produced the detector that the portal runs. In short,
event clips were pulled off the recordings, two large detectors were run over
their frames on a lab GPU to produce labels, a vision and language model checked
every one of those labels, the surviving labels became a dataset, and a small
YOLO11n model was fine-tuned on it and exported to ONNX. The result is a model
of about 2.6 million parameters that beats either of the large models on this
particular camera, because it has learned this one stairway. The stage by stage
account is in `training/README.md`.

## Deploying the portal

The home server runs the portal from a copy of `portal/` at
`/home/azfarus/docker/cam-portal`. The code is baked into the image at build
time rather than mounted, so a plain restart does not pick up a change: the
image has to be rebuilt.

    rsync -a --exclude data/ --exclude .env portal/ azfarus-homeserver:/home/azfarus/docker/cam-portal/
    ssh azfarus-homeserver 'cd /home/azfarus/docker/cam-portal && docker compose up -d --build'

The first command copies the code to the server without touching its runtime
state, and the second rebuilds the image and swaps the container. The rebuild
reuses cached layers for the system packages and the Python dependencies, so in
practice it takes seconds, and the cameras are offline only while the container
restarts.

Two things on the server are not in this repository and must not be overwritten.
`data/` holds the live camera list, the notification database and the saved
detection frames, and `.env` holds the local setting overrides. Both are
excluded by `.gitignore` and by the `rsync` command above.

## What is deliberately not here

The camera list, `portal/data/cameras.json`, stores each camera's password in
plain text, so the whole `data/` directory is excluded. A redacted example of
the file's shape is kept as `portal/data.example/cameras.json`, and the settings
file is documented by `portal/.env.example`. If you are setting the portal up
somewhere new, add the cameras through the web interface rather than by writing
that file by hand.

The training data is also not here, and it is large: about fifteen gigabytes of
extracted frames, clips and label files on the lab machine `biopc` under
`~/cat-detector-data`. Only the scripts are in this repository. Where a script
needs one of those files it says so in its own header comment.
