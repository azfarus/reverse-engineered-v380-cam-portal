# Camera portal

This directory runs the web portal that watches, controls, and records the
cameras. It is a small Flask application packaged as a Docker container, with
FFmpeg handling the video side. The application talks to the cameras directly
over the V380 LAN protocol; no vendor cloud is involved.

## Where to open it

Inside the tailnet, over HTTPS, at the home server's tailnet name on port
8443:

    https://<host>.<tailnet>.ts.net:8443/

The HTTPS address is published with `tailscale serve` on port 8443 and is
reachable from devices in the tailnet. The service also listens on all
interfaces, so devices on the home LAN can reach it directly on port 8099:

    http://<server-lan-ip>:8099/

There is no login of its own; anyone on the LAN or tailnet who can reach the
port can watch and control the cameras. Keep the port off the public internet.
The funnel on port 443 is left untouched for the existing sites.

The portal has no login of its own. It is reachable from the tailnet over
HTTPS and from the home LAN over HTTP, and it is not exposed on the public
internet. Treat the LAN as trusted, or add a reverse proxy with authentication
if that is not acceptable.

## Adding a camera

Open the portal and press **Add camera**. Press **Discover on LAN** and the
portal will broadcast a V380 discovery request and list every device that
answers, with its IP address, MAC address, and device ID. Pick one to fill the
form, then enter the camera password (the one configured in the V380 app) and a
name. If the camera has no password, leave that field empty. Press **Add and
start**.

Adding a camera tests the login first. If the credentials are wrong the dialog
shows the exact error and nothing is saved. Once saved, a recorder process
starts for that camera immediately and keeps running.

The **Remember this device** checkbox (on by default) stores the credentials
that worked, keyed by the camera's device ID, in `data/devices.json` (mode 600).
This has two effects. First, if the camera is removed and added again later,
the password field can be left empty and the stored credentials are used.
Second, the camera keeps the same internal ID, so its recordings continue in
the same folder instead of starting a new one. The dialog lists remembered
devices with a **Forget** button; removing a camera does not forget it, which
is what makes re-adding password-free.

Multiple cameras are supported. They all share one recording budget (see
below), and each camera gets its own subfolder.

## Viewing and controls

The page has three columns: the camera list on the left, the player with its
timeline in the middle, and the detections panel on the right. Selecting a
camera starts the live view.

The page follows the device's light or dark setting. The Auto, Light and Dark
switch in the header overrides it, and the choice is remembered in that
browser. Both themes use the same restrained palette with a single burnt-ochre
accent: cats are drawn in ochre and people in the text colour, on the timeline
and in the detections list. The two typefaces, Geist for the interface and
JetBrains Mono for times and figures, are bundled in `static/fonts/` with their
SIL Open Font License texts, so the page loads nothing from the internet and
browsers keep the fonts cached for a month.

### Live video on fast and slow connections

Live video is served as HLS in two variants made from the same stream, with
no re-encoding. The **fast** variant uses two-second segments and keeps the
delay around four to six seconds. The **smooth** variant uses six-second
segments, which is slower to start and lags further behind, but needs far
fewer requests and keeps a deeper buffer, so it plays steadily over a slow or
high-latency link such as a phone on mobile data reaching the homeserver
through Tailscale. Both playlists keep a window of recent segments (eight and
six respectively) and keep deleted segments on disk a little longer, so a
player that falls behind does not hit missing files.

The selector next to the Live button chooses between them. **Auto**, the
default, starts with the fast variant and switches to smooth when segments
keep taking most of their own duration to download or when playback stalls
three times within forty seconds; the choice is remembered for the browser
session. **Fast** and **Smooth** force one variant and are remembered on that
device. The player also retries failed requests with back-off instead of
giving up, which is what used to leave a black player on slow links.

### Timeline and recorded playback

Under the video is a timeline of the selected camera. Dark blue bars show
where recordings exist, and coloured marks show detection events (orange for
cats, blue for people, purple for both, grey for events marked as false
alarms). The buttons on the right zoom to one hour, six hours, one day or three
days; the mouse wheel zooms around the pointer and dragging pans. Clicking
anywhere on the timeline plays the recording from that moment, and clicking an
event in the detections panel plays it from a few seconds before it starts.

The controls above the timeline are: **Live**, previous and next event,
back and forward ten seconds, play and pause, playback speed from 0.5x to 16x,
a date and time box with **Go** to jump anywhere, **Download** to save a clip,
and **Files** for the list of raw recording files. The clock next to the
controls shows the wall-clock time of the frame on screen. Keyboard shortcuts:
Space plays or pauses, the left and right arrows step ten seconds, L returns to
live and F toggles full screen. When recorded playback reaches the present it
switches to live by itself.

Recorded playback uses an HLS video-on-demand playlist that the server builds
from the recording files on request, two hours at a time:

    GET /api/cameras/<id>/vod.m3u8?start=<unix>&hours=<0.1..6>

Each entry in the playlist is a byte range of a recording file, cut from one
keyframe to a later one (at most three keyframes, about six seconds), served
as a small MPEG-TS file at `/api/cameras/<id>/vod/<file>/<n>.ts`. Nothing is
re-encoded or remuxed, so seeking is instant and the server does almost no
work, and the browser can fetch and cache small pieces instead of one long
stream, which is what makes playback hold up on a slow connection. Every
piece carries its wall-clock time (`EXT-X-PROGRAM-DATE-TIME`), so the player
always knows exactly what time it is showing, and a stall in the camera
stream appears as a gap instead of shifting everything after it.

The keyframe positions come from a small index (`data/recindex.db`) that a
background thread fills by reading each finished recording once; the current
file is indexed on demand. The timeline itself comes from:

    GET /api/cameras/<id>/timeline?start=<unix>&end=<unix>

which returns the recorded spans and the detection events, up to eight days
per request.

**Download** saves a clip as an MP4 file named after the camera and start
time, from the clip endpoint:

    GET /api/cameras/<id>/clip.mp4?start=<unix>&end=<unix>

The older merged-range player (`/api/cameras/<id>/play`) still works for
existing links.

### Camera controls

The camera controls under the player are:

- **PTZ**: arrow buttons move the camera for the selected duration (200 ms,
  500 ms, or one second) and then always send a stop command, so the motor
  cannot run away. The square button stops immediately.
- **Light**: white LED on, off, or automatic.
- **Night**: infrared night-vision mode on, off, or automatic.
- **Mic**: enables or disables the microphone flag, and **Listen 10s** records
  the camera microphone and opens the resulting WAV file. The audio is 8 kHz
  mono G.711 A-law, decoded to normal 16-bit PCM.
- **Flip 180**: turns the picture upside down for a camera that is mounted
  upside down. The button lights up while the setting is on, and the choice is
  stored per camera in `data/cameras.json`, so it survives a restart.
- **Snapshot**: opens the current frame as a JPEG.
- **Sync clock**: sends the current server time to the camera.
- **Remove**: deletes the camera and its recordings after confirmation.

The flip setting deserves a note on where the rotation actually happens,
because it is applied in three different places for three different reasons.
Live video and recorded playback are rotated by the browser with a CSS
transform, which costs nothing at all: the recordings themselves stay exactly
as the camera sent them, byte for byte, so the recorder keeps copying the
stream without re-encoding it and the server CPU is untouched. Snapshots are
rotated by FFmpeg when the server builds them, because a single frame is cheap
to re-encode and it is better for a downloaded file to be the right way up on
its own. The detector rotates its sampled frames as it decodes them, so the
model, the saved notification images and the suppression boxes all share one
upright coordinate system.

Two consequences follow from that design. A video file downloaded with the
**Download** button is not rotated, since it is a straight copy of the stored
recording; play it in the portal, or rotate it in your own player, to see it
the right way up. And the date stamp the camera firmware burns into the corner
of the picture will appear upside down once the flip is on, because the camera
draws it before the portal ever sees the frame and the camera's own protocol
gives no way to change that from here.

## Cat and human detection

Each camera is watched by a detector that reports when a cat or a person
moves into view. Nothing is sent to the cloud; the model runs on the
homeserver CPU. The design, the measurements behind it and the alternatives
that were rejected are explained in `docs/design-v2.md`.

### How an alert is made

Frames are sampled from the camera's live stream at three per second and
scaled to 960x540. For each frame:

1. **Motion.** A background subtractor (OpenCV MOG2) looks for moving pixels.
   The burned-in clock, the "Rec" mark and the resolution label are masked out,
   so the clock ticking is never motion. When most of the picture changes at
   once (a light switched on, night mode flipping, the camera panning) the
   background is relearned and nothing is reported for a moment.
2. **Detection.** While something moves, or while an event is still open, the
   detector looks at the whole frame. An optional second look at a zoomed crop
   of a small moving blob exists (`CROP_PASS=1`) but is off by default: with
   the camera-trained model it added cost without finding more.
3. **Tracking.** Detections are linked from frame to frame. A track counts
   only after three detections over at least a second whose best scores reach
   the confirm threshold, and only if it has moved. Shoes, railing ornaments
   and the switch panel never move, so they never count.
4. **Events.** The first confirmed track opens an event, every later one of
   either class joins it, and the event closes after twenty seconds of quiet;
   another event within forty-five seconds reopens it. One event is one
   notification, listing the classes seen (cat, person or both), with a crop
   of the best detection and the whole frame with the box drawn. The phone
   webhook fires when the event opens and again only when a new class joins.

Marking a notification as a false alarm in the panel stores its box as a
suppression zone: later detections of the same class at the same place are
ignored. Marking it correct is recorded for the next round of training.

The settings are environment variables in `docker-compose.yml` (defaults in
brackets): `SAMPLE_FPS` (3), `MIN_HITS` (3), `END_GAP` (20 s), `MERGE_GAP`
(45 s), `CROP_PASS` (0, set 1 to enable the zoomed second look),
`ORT_THREADS` (2), `SAMPLER_STALL` (20 s; a frame reader that delivers
nothing for this long is restarted). Per-class thresholds live in `models/model_meta.json`, and
a per-camera `detect_confirm` override still works:

    curl -X PATCH -H 'Content-Type: application/json' \
      -d '{"detect_confirm":{"cat":0.6}}' \
      https://HOST:8443/api/cameras/<id>

`GET /api/detector` shows the live state of each camera's sampler and
pipeline (frames seen, detector runs, open event, inference time).

To test the deployed model on any image:

    curl -F image=@cat.jpg https://HOST:8443/api/detector/test

To replay recorded footage through the same pipeline offline, for example to
compare settings or a new model, run inside the container:

    docker exec cam-portal python tools/replay.py /recordings/<camera-id>/20261210-021000.ts

It prints the events the live portal would have reported.

### Training and model files

The detector is a YOLO11n model (about 2.6 million parameters) trained on
footage from the stairway camera itself. It takes a 384x640 picture, which
matches the camera's 16:9 shape without padding, and runs in about 50 ms per
frame on two homeserver cores. The reasons for each choice, and the numbers,
are in `docs/design-v2.md`.

The portal reads two files from `models/`, which is mounted read-only into
the container:

- `model.onnx` is the network, exported with the duplicate-box removal step
  (NMS) built in, so the portal only has to letterbox the frame and read the
  boxes.
- `model_meta.json` describes it: the input size (`imgsz`, height then
  width), the class names, the score a detection needs to join a track
  (`thresholds`) and the score a track needs to raise an alert (`confirm`).
  The confirm values were chosen on the validation days as the lowest score
  at which each class is right nine times out of ten.

Older models are kept beside it: `models/v1/` holds the original model and
`models/v2_preview/` the early checkpoint that ran for a few hours on
10 December 2026. To roll back, copy one of them over the two files and
restart the container with `docker compose restart`.

The training pipeline lives on the lab machine biopc, not here, because it
needs a GPU:

- Code: `~/Documents/SAZ/azfarus/cat-detector/v2/` on biopc. The main
  scripts are `teacher_label.py` (big models label the frames),
  `build_dataset.py` (turns their labels into a training set),
  `train_v2.py` (trains and logs to W&B), `export_student.py` (writes the two
  model files) and `eval_events.py` (scores whole events, not single frames).
- Data: `~/cat-detector-data/v2/` on biopc: 57,223 frames cut from clips
  around old notifications and around unexplained motion, the teachers'
  labels, and the final dataset in `ds/`.
- Training runs: the W&B project `azfarus-ndag/cat-detector` on
  forge.coreweave.com. The deployed model is run `sh1bg9g8`
  (`v2_yolo11n_640`).

To retrain after collecting more footage, the steps on biopc are, in order:
cut clips and frames, label them with the teachers, build the dataset, train,
and export. The last three are:

    cd ~/Documents/SAZ/azfarus/cat-detector/v2
    bash run_v2.sh build
    bash run_v2.sh train
    ~/cat-detector-data/v2/venv/bin/python export_student.py \
        ../runs/v2_yolo11n_640/weights/best.pt ~/cat-detector-data/v2/ds/data.yaml /tmp/new_model \
        --name v2_yolo11n_640

The first command rebuilds the dataset from the teacher labels, the second
starts a YOLO11n and a YOLO11s run in the background (progress appears in
W&B), and the third
writes `model.onnx` and `model_meta.json` into `/tmp/new_model`, ready to be
copied into `models/` here. Before switching, replay a day of recordings
through the new model with `tools/replay.py` and compare the events it would
have raised with those of the current model.

### Android notifications

Two extension points are ready:

1. **Push webhook.** Set `NOTIFY_WEBHOOK` (and optionally
   `NOTIFY_WEBHOOK_TOKEN`) in `.env` and run `docker compose up -d`. Each new
   notification POSTs a short text message with `Title`, `Tags` and `Priority`
   headers, which is directly compatible with an ntfy topic, for example
   `NOTIFY_WEBHOOK=https://ntfy.sh/your-secret-topic`. The ntfy Android app then
   shows the alert.
2. **Polling API.** `GET /api/notifications?after_id=N&limit=100` returns a
   global feed ordered by ascending id, including `camera_name`, `type`,
   `start_ts`, `end_ts`, `peak`, `frames`, `status` and `thumb_url`. An Android
   app can poll it, or a future FCM sender can consume the same rows.

Per-camera feeds are at `GET /api/cameras/<id>/notifications`, newest first.
They accept `limit` (up to 200), `before_id` (to fetch the next, older page),
`type=cat` or `type=human`, and `unread=1`; the detections panel uses these to
scroll back through the whole history forty items at a time. Other endpoints:

    GET  /api/cameras/<id>/notifications/stats      totals and unread counts
    POST /api/cameras/<id>/notifications/read_all   mark everything read
    POST /api/notifications/<id>/read               mark one read
    POST /api/notifications/<id>/feedback           {"label": "false" | "true" | null}
    GET  /api/notifications/<id>/thumb.jpg          crop of the detected object
    GET  /api/notifications/<id>/frame.jpg          whole frame with the box drawn

Marking a detection as a false alarm (the cross button in the panel) does more
than hide it: the box is stored as a suppression zone for that camera and
class, and later detections that overlap it closely are ignored. Marking it
correct (the tick) records that too, which is useful for future training.

## Recording and the per-camera budget

Each camera is recorded continuously into its own folder:

    /mnt/storage/drive01/cam-portal/recordings/<camera-id>/

When the portal stops a recorder (a restart, a camera removal or a
`docker compose` update), it stops the camera reader first and lets FFmpeg
finish on its own, so the file being written is closed properly. Stopping
FFmpeg directly used to cut the last few seconds and leave a half-written frame
at the end of the file, and browsers stopped playback when they reached it.
Files cut that way before 10 December 2026 are still playable: the recording
index ends such a file just before its broken last frame, and the player skips
ahead if it ever meets a frame it cannot decode.

This is a bind mount of `/recordings` inside the container and lives on the
second hard disk (`/dev/sdb1`, mounted at `/mnt/storage/drive01`). Each camera
has its own **32 GiB** budget, so two cameras can hold 64 GiB in total. A
background task runs every thirty seconds, measures each camera folder
separately, and deletes that camera's oldest segments until it is back under 97
percent of its own budget. Segments newer than about two minutes are never
deleted because the newest one is still being written. The budget per camera is
set by `RECORDINGS_QUOTA_GB` in `.env`.

Everything the camera system writes lives under
`/mnt/storage/drive01/cam-portal/`: recordings, the live HLS segments, the
notifications database, thumbnails and logs. Nothing is written to the root
disk. The recordings and HLS folders are marked `chattr +C` (no copy-on-write)
so btrfs does not rewrite neighbouring extents and the writes stay in one
physical area of the disk.

Segments are five minutes long and named with their start time in local time,
for example `20261122-221256.ts`. The MPEG-TS format is used because it
survives abrupt power loss well and each segment starts with a keyframe.

The recorder gives every frame the capture time the camera itself puts in the
stream. The camera sends 20 frames per second by day but only 15 in infrared
night mode, and its stream occasionally pauses for a few seconds. Recordings
made before December 2026 assumed a fixed 20 frames per second, so night
footage played a third too fast and a five-minute night file held only about
three and a half minutes of video time; stalls were silently squeezed out.
The recorder now packs the camera's own timestamps into the stream it hands to
FFmpeg (as FLV), so files play at the right speed and stalls stay as gaps.
Older files are still handled correctly in playback: the index notices that
they were stamped at a fixed rate and stretches them to the time they really
cover, so the timeline and the clock on screen stay right.

The **Files** button lists segments with their size and time. **Play**
remuxes a single segment to fragmented MP4, and **Download** gives the
original `.ts` file.

The recording clock matches the camera overlay. The container runs with
`TZ=Asia/Dhaka`, and each login carries the current local time, which is how
the camera keeps its burned-in timestamp correct. The portal also re-syncs the
camera clock every thirty minutes.

## Operations

The container is defined in `docker-compose.yml` and uses host networking so it
can reach the cameras and answer V380 discovery broadcasts.

Start, stop, or rebuild:

    cd /home/azfarus/docker/cam-portal
    docker compose up -d --build
    docker compose logs -f
    docker compose down

Camera settings and passwords are stored in `data/cameras.json` (mode 600). Logs
from the stream and FFmpeg processes are appended to `data/log-<id>.log`.

The systemd unit `cam-portal.service` starts the container after the HDD mount
is available, which matters because the recordings must land on the disk and
not on the root filesystem. It is enabled at boot:

    systemctl status cam-portal.service

The container itself also has `restart: unless-stopped`, so a crash or a Docker
restart brings the portal back.

To change the live-over-HTTPS binding:

    tailscale serve --https=8443 off
    tailscale serve --bg --https=8443 http://127.0.0.1:8099

## Troubleshooting

If a camera shows offline, check `data/log-<id>.log`. The most common causes are
a changed camera password, a new DHCP address (press Discover again), or the
phone app holding the camera's single stream session. If the video does not
start but the camera is online, the HLS playlist takes a few seconds to appear
after a restart.

If recordings stop growing, confirm the disk is mounted:

    mountpoint /mnt/storage/drive01
    df -h /mnt/storage/drive01

If the portal is unreachable over HTTPS, confirm the Tailscale proxy:

    tailscale serve status
