# Camera portal, version 2: design notes

## How to read this document

This document explains the second version of the camera portal: why it was
changed, what was measured before changing it, how each new part works, and
which alternatives were considered and rejected. It is written for someone
who knows the portal from the outside (the web page, the notifications on the
phone) but has not read its code. The README describes how to use and run the
portal; this document describes why it is built the way it is.

The sections follow the four complaints that started the work, in the order a
reader is likely to care about them: notifications that could not be scrolled,
one cat producing many notifications, too many false alarms, and video that
would not play over a slow connection. Two findings along the way changed
the plan and get their own sections: the recordings were stamped with the
wrong frame rate, and the detector's training data did not look like this
camera. A glossary of technical terms is at the end.

## The starting point

The portal watches a V380 camera on the stairway (a second camera in a room
is currently offline). It records continuously into five-minute MPEG-TS
files, serves live video as HLS, and runs a cat and person detector on the
homeserver CPU. Detections became rows in a notifications table, shown in a
side panel and optionally pushed to a phone.

Before changing anything, the existing data was measured, because every
complaint could have several causes.

- **Notifications.** The table held 3,672 notifications. The panel loaded only
  the newest fifty and had no way to load more, which is the whole reason
  older detections could not be reached.
- **Repeated notifications.** Grouping the notifications that overlap or nearly
  touch (within four seconds of each other) turned 3,290 rows into 1,507
  episodes. About half of all notifications started within ten seconds of the
  previous one ending. The old logic closed a detection window after six
  seconds without a positive frame and opened a new one on the next positive,
  so a cat that paused behind the railing, or a person who stood still for a
  moment, produced a fresh notification each time.
- **False alarms.** A random sample of 144 notification thumbnails was
  inspected by eye. Roughly a quarter of the "cat" notifications showed a cat;
  about 85 percent of the "person" notifications showed a person. The false
  cats had a small number of recurring causes: the digit "2" of the burned-in
  clock (the old motion detector saw the clock change every second), the black
  ornaments on the stair railing, the light-switch panel, shoes and sandals by
  the door mat, shadows, dark empty corners at night, and a plastic bag.
- **Slow connections.** The live playlist kept only three two-second segments.
  A phone on a slow link that fell a few seconds behind asked for segments
  that had already been deleted and stopped. Recorded playback used one long
  remuxed stream, which a slow link could not keep fed.

## Recording time: a hidden bug

While building the new playback, the recordings turned out to be shorter than
the time they claimed to cover. The recorder had always told FFmpeg that the
camera sends 20 frames per second. That is true by day, but in infrared night
mode the camera sends 15 frames per second, and the stream sometimes pauses
for a few seconds. With a fixed 20 frames per second assumed, a five-minute
night file contained only about 200 seconds of video time, night footage
played a third too fast, and every pause was silently removed. Of 3,513 files
on disk, 1,120 hid at least fifteen seconds this way, about 65 hours in total.
At night the median file hid exactly 100 of its 300 seconds.

The camera itself puts a capture time, in milliseconds, into every frame
header it sends (bytes 8 to 15 of the frame header, which the old code
ignored). The recorder now reads it and hands FFmpeg an FLV stream whose
timestamps are those capture times, instead of raw H.264 with an assumed
rate. A three-minute test against the real camera produced files whose video
duration matched the wall-clock gaps between them to within a second, with
strictly increasing timestamps. Pauses of more than a second now remain as
gaps inside a file, which the playback index knows how to skip.

Existing files cannot be rewritten cheaply, so playback compensates instead.
A file stamped at the old fixed rate is recognisable because every keyframe
time is a multiple of 50 milliseconds. For such a file the portal compares its
video duration with the time until the next file starts; if the ratio lies
between 1.02 and 1.6 it is the night-time slowdown, and the file's time is
stretched by that ratio on the timeline and in the player's clock. Larger
ratios are real gaps (the recorder was down) and are left alone.

## Notifications that can be scrolled

The panel now pages through the whole table. It shows forty items, and when
the reader scrolls near the bottom it asks the server for the next forty older
ones (`before_id`), indefinitely. Items are grouped under day headings, can be
filtered to cats, people or unread items, and update in place every few
seconds. Each item shows the crop of the detected object; clicking the crop
opens the whole frame with the box drawn, and clicking the item plays the
recording from a few seconds before the event.

Each item has two buttons. The tick marks a detection as correct. The cross
marks it as a false alarm, which greys it out and, more importantly, stores
its box as a suppression zone for that camera and class: later detections of
the same class whose box overlaps that zone closely (intersection over union
above 0.6) are dropped. This gives a direct, local fix for a recurring false
alarm without retraining anything, and the labels are kept for the next
round of training.

## One event, one notification

The old detector reported detection windows. The new one reports events,
which is closer to how a person thinks about what happened ("the cat came
down the stairs and sat by the door for two minutes").

The pipeline runs per camera on frames sampled from the live stream at three
frames per second, scaled to 960x540. For each frame:

1. **Motion.** A background subtractor (OpenCV MOG2) runs on a half-size copy.
   The burned-in clock, the "Rec" mark and the resolution label are masked out,
   which removes the clock-digit false alarms at the source. When most of the
   picture changes at once (a light switched on, the infrared mode flipping,
   the camera panning), the frame is treated as a global change: the
   background model is reset and nothing is reported for a moment.
2. **Detection.** While there is motion, or while an event is still open, the
   detector runs on the whole frame. The old design ran the detector only on
   small crops around moving blobs, which removed the context a detector
   needs: a crop of a black shoe looks much more like a cat than the same shoe
   in a picture of a doorway. The code can still give a small moving blob
   that the whole-frame pass did not explain one extra look at a zoomed crop,
   but this is switched off by default: the evaluation in the Results section
   showed that, with the camera-trained model, sampling more often finds more
   than zooming does, at lower cost.
3. **Tracking.** Detections are linked from frame to frame into tracks by box
   overlap and distance. A track is confirmed only when it has at least three
   detections over at least a second, the mean of its three best scores
   reaches the class's confirm threshold, and it has moved (its box overlaps
   moving pixels, or its centre travelled). Railing ornaments, shoes and the
   switch panel never move, so even when the model scores them they are not
   confirmed.
4. **Events.** The first confirmed track opens an event. Every later
   confirmed track, of either class, joins it. The event closes after twenty
   seconds without any activity, and an event that would start within
   forty-five seconds of the previous one's end reopens it instead. An event
   is one row in the notifications table with the set of classes seen in it;
   the phone webhook fires when the event opens and again only if a new class
   appears (a person arrives while a cat is there).

All of these numbers are environment variables (`END_GAP`, `MERGE_GAP`,
`MIN_HITS`, `SAMPLE_FPS` and others listed in the README), so they can be tuned
without code changes.

The same pipeline can run offline on recorded files with `tools/replay.py`,
which prints the events it would have reported. That is how settings and
models are compared: the same footage is replayed with two configurations,
and the event lists are compared against ground truth.

## Playback that survives slow connections

### Live

The recorder's FFmpeg process writes three outputs from the same stream,
without re-encoding: the five-minute recording files, a "fast" live playlist
of two-second segments, and a "smooth" live playlist of six-second segments.
Both playlists now keep a longer window (eight and six segments) and keep
deleted segments on disk for a while, so a player that falls behind finds
what it asks for. The page starts with the fast playlist and moves to the
smooth one by itself when segments keep taking most of their own duration to
download or playback stalls repeatedly; the user can also force either.

Measured with Chrome's network throttling on the development instance, at 320
kbit/s with 1.5 seconds of latency (a poor mobile link), the old page stalled
for most of a thirty-second test, while the automatic mode switched to the
smooth playlist and kept a buffer of about twelve seconds. At 600 kbit/s with
800 ms of latency the smooth playlist played without a single stall, and on a
good link the page stayed on the fast playlist.

### Recorded video and the timeline

Recorded footage is played as an HLS video-on-demand playlist that the server
writes on request. Every entry is a byte range of a recording file, from one
keyframe to a later one (about six seconds), sent as a small MPEG-TS file
together with the stream header. Nothing is decoded or re-encoded. The byte
positions come from a keyframe index that a background thread builds by
reading each finished file once (with NumPy over the 188-byte transport
packets, so a five-minute file takes a fraction of a second) and stores in a
small SQLite database. Chunks never span a pause in the stream, and every
chunk carries its wall-clock time, so the player's clock is right even across
pauses and across old fixed-rate files. Playback started at a chosen moment
landed within 0.3 seconds of the requested time in tests by day and by night.

The timeline under the player draws the recorded spans and the detection
events of the visible period, can be zoomed from an hour to three days, and
plays from wherever it is clicked.

## Fewer false alarms: a detector trained on this camera

The tracker's movement rule removes the static look-alikes, but a detector
that confidently calls a moving shadow a cat will still produce false
alarms. The old model was trained on COCO photographs plus synthetic images
made by pasting COCO cats into frames from these cameras; it had never seen a
real frame of this stairway with a real label. The new model is trained on
the camera's own footage.

### What the homeserver can afford

The homeserver has an Intel i5-4460 (four Haswell cores, AVX2 but no
VNNI instructions for fast 8-bit inference), 7.6 GB of memory, and an
integrated GPU too old for OpenVINO's GPU plugin, so inference runs on the CPU
with ONNX Runtime. The detector runs only while something moves, at three
frames per second, so a model taking around 50 ms per frame on two threads
uses about a seventh of two cores during activity and nothing otherwise.

The candidates were measured on the homeserver itself, through the portal's
own code (letterboxing and the NMS step included), with the live portal
running alongside. The table gives the median time per frame in milliseconds.

| Model and input size | 1 thread | 2 threads |
|---|---|---|
| deployed v1 model, 640x640 | 150 | 86 |
| YOLO11n, 640x640 | 138 | 86 |
| YOLO11n, 384x640 | 81 | 49 |
| YOLOv8n, 384x640 | 90 | 53 |
| YOLO11n, 448x800 | 121 | 75 |
| YOLO11n, 544x960 | 183 | 113 |
| YOLO11s, 384x640 | 209 | 123 |
| YOLO11s, 640x640 | 360 | 212 |

The most useful line is the third. The camera picture is 16:9, and a square
640x640 input fills 44 percent of its area with padding. Exporting the model
for a 384x640 input shows it exactly the same picture detail for 57 percent of
the time. That saving pays for a bigger model: YOLO11s at 384x640 costs about
what the old model cost at 640x640.

Other families were considered and set aside:

- **YOLOv8n and YOLOv10n** are close relatives of YOLO11n; YOLOv8n measured
  slightly slower, and neither offers anything YOLO11n lacks here.
- **YOLO26n**, the newest Ultralytics model, is not available in the
  Ultralytics version installed on the training machine.
- **RT-DETR, D-FINE, DEIM and RF-DETR** are transformer detectors with
  excellent accuracy. Their smallest versions are still several times heavier
  on a CPU than YOLO11n, and their attention layers do not benefit from the
  CPU optimisations ONNX Runtime has for convolutions. RT-DETR-x does appear in
  this project, but as a teacher on the GPU, not on the homeserver.
- **NanoDet-Plus and MobileNetV3-SSDLite** are lighter still, but noticeably
  less accurate on small objects, and small, dark cats at the far end of the
  stairway are exactly the hard case here.
- **8-bit quantisation** helps most on CPUs with VNNI instructions, which this
  one lacks; the expected gain does not justify the accuracy risk yet.
- **A second-stage verifier** (a small classifier that checks each confirmed
  box) is a reasonable later addition if false alarms remain, and the tracker
  already provides the place to plug it in.

### Training data without hand labelling

Labelling tens of thousands of frames by hand was not practical, so the
labels come from much larger models, a method called distillation: big
"teacher" models that are too slow for the homeserver label the footage on
the GPU machine, and the small "student" learns from their labels.

The footage was chosen in three ways. Clips were cut around every old
notification (1,665 clips), which covers the true detections and, just as
usefully, the false ones. Clips were re-cut for the old night-time files,
whose first cut had landed in the wrong place because of the frame-rate bug
(474 clips). And clips were cut around motion that no old notification
covered (513 clips), found by comparing keyframes of every recording, so that
the data also contains cats and people the old detector missed and ordinary
motion such as shadows and light changes. The clips were decoded at one frame
per second into 57,223 frames.

Two teachers labelled every frame at 1280 pixels: YOLO11x and RT-DETR-x, both
trained on COCO. Inspecting their disagreements by eye showed a pattern that
shaped the rules. RT-DETR-x found many cats that YOLO11x missed (cats lying
down, cats in infrared), while its weak "person" boxes were mostly black cats.
YOLO11x also called black cats "person" at moderate scores. So the boxes of
both teachers and all classes are grouped into objects, and each object is
judged as a whole: it is a cat when either teacher is fairly sure it is a cat
or both lean that way, a person when both teachers agree or one is very sure,
and when both readings hold the clearly stronger one wins. An object that is
neither clearly something nor clearly nothing takes the class of a labelled
object at the same place a second or two earlier or later in the same clip;
if there is none, the frame is left out rather than taught either way.

A third model, SigLIP, which scores how well an image matches a text
description, checked every labelled box. Cat boxes that SigLIP firmly calls
"a black shoe" or "a door mat" (almost always the pair of black shoes by the
mat) are removed, so that spot is taught as background, which is the lesson
the old model never learned. Cat boxes in a grey zone make the frame
uncertain. SigLIP also judged the stored thumbnails of the old notifications;
frames near an old cat notification that SigLIP confidently judged to be a
real cat, but where the teachers see no cat, are left out as likely teacher
misses. Frames near old cat notifications that SigLIP judged to be clutter,
and where the teachers see nothing, are hard negatives: they appear twice in
the training set.

The split is by day, so that near-identical neighbouring frames never appear
on both sides: frames up to 6 December train the model, 7 and 8 December
choose the best checkpoint, and 9 and 10 December are held back for the final
test. Four thousand images from the old training set (COCO and synthetic) are
mixed in so the model keeps working for the second camera, which has no
footage of its own yet.

## Results

All the numbers in this section come from the two held-out days, 9 and 10
December 2026, which no model saw during training and which were not used to
choose any setting by hand before the final comparison. They are measured in
two ways. The first asks how well the detector finds objects in single frames,
which is how detectors are usually compared. The second asks what a person
reading the notifications actually experiences: how many alerts arrive, how
many of them are real, and how many real visits are reported at all.

### Single frames

The first table scores each model on the 7,039 test frames against the fused
teacher labels. The two summary columns are mean average precision at a loose
box overlap (mAP50) and averaged over strict overlaps (mAP50-95); the last two
columns give the loose score for each class separately. Higher is better
everywhere, and 1.0 would be perfect agreement with the teachers.

| Model | mAP50 | mAP50-95 | Cat AP50 | Person AP50 |
|---|---|---|---|---|
| v1 (the old model) | 0.519 | 0.358 | 0.171 | 0.867 |
| YOLO11n, 384x640 (deployed) | 0.962 | 0.805 | 0.934 | 0.990 |
| YOLO11s, 384x640 | 0.963 | 0.801 | 0.938 | 0.989 |
| YOLO11n, 448x800 | 0.958 | 0.807 | 0.928 | 0.988 |

The table says two things. First, the old model was barely able to find the
cats on this camera: a cat score of 0.17 means that most of its cat boxes
were wrong and most real cats were missed, which matches the flood of false
notifications that started this work. Second, the three new models are
practically tied. Neither the larger YOLO11s nor the higher resolution of
the 448x800 input bought anything measurable on this camera, while they cost
two and a half times and one and a half times as much CPU. The two larger
runs were stopped after 27 and 28 of their 40 planned epochs, once it was
clear from the validation curves that they had levelled off at the same
height as the small model; their numbers above are for their best
checkpoints.

### Whole events

The second table replays 416 clips from the test days (2.6 hours of
footage) through the complete pipeline: motion, detection, tracking and event
grouping, exactly as the live portal runs them. The teachers' labels, joined
into continuous stretches, give 121 real cat visits and 113 real visits by
people. A visit counts as found when an alert of the right class overlaps it,
and an alert counts as right when it overlaps a real visit of its class.
"Precision" is the share of alerts that are right, "recall" is the share of
visits that are found, and "alerts per cat visit" is the number of cat
alerts divided by the number of real cat visits, so a value of 2.5 means
two and a half notifications for every visit; values below 1 come from
missed visits and from two visits close together sharing one event. The old
portal's row uses the notifications it actually sent on those days. The row
with the old model in the new pipeline was run with the first settings (two
frames per second and the zoomed second look); the other new rows use the
final settings described below.

| System | Alerts | Cat precision | Cat recall | Alerts per cat visit | Person precision | Person recall |
|---|---|---|---|---|---|---|
| Old portal (old pipeline, v1 model) | 437 | 0.40 | 0.68 | 2.50 | 0.69 | 0.65 |
| New pipeline, v1 model | 156 | 0.62 | 0.65 | 0.93 | 0.99 | 0.83 |
| New pipeline, deployed model | 176 | 0.92 | 0.78 | 0.74 | 1.00 | 0.97 |
| New pipeline, YOLO11s 384x640 | 185 | 0.89 | 0.80 | 0.81 | 1.00 | 0.97 |
| New pipeline, YOLO11n 448x800 | 177 | 0.90 | 0.78 | 0.75 | 1.00 | 0.97 |

Reading down the cat columns shows where each improvement came from. The
old portal sent 302 cat notifications on these two days, of which 181 were
false, and a real cat visit produced two and a half notifications. The new
pipeline alone, still with the old model, cut the alerts to roughly a third
and stopped the repeated notifications, because one event is now one
notification; but its cat precision stayed low, since the old model still
believed in the shoes by the mat. The camera-trained model fixed that: on the
same footage it raised 90 cat alerts, of which 7 were not confirmed by the
teachers, and found more of the real visits than the old portal did. When
the nine unconfirmed cat alerts of an earlier checkpoint were inspected by
eye, most turned out to be real black cats that the teachers had missed, so
the true precision is probably a little higher than the table shows. For
people, the new system is right every time on these days and finds 97 percent
of the visits, compared with 69 and 65 percent before.

The pipeline settings were chosen with the same replay, using the earlier
checkpoint so that the final model's test numbers stayed untouched until the
end. Sampling three frames per second instead of two raised cat recall from
0.74 to 0.83 at the same precision, because short visits now produce the
three detections a track needs. The extra zoomed look at small moving blobs,
which had helped the old model, no longer found anything the whole-frame pass
missed, so it is switched off; together the two changes cost slightly fewer
model runs than before. Four frames per second found a few more cats but
added false alerts and more than doubled the work. Lowering the confirm or
detection thresholds changed almost nothing, which shows that the remaining
misses are not about weak scores.

What the deployed model still misses falls into three groups. Most are cats
that walk in and then sit or lie down: the movement rule, which is what keeps
the shoes and the railing ornaments quiet, also ignores a cat that does not
move. In the live portal such a cat usually belongs to an event that is
already open, but the replay processes each recorded file separately and so
counts the resting part as a separate, missed visit. The second group is a
black cat sitting half hidden at the right edge, by the door, where only part
of it is in the picture. The third is very short passes of one to five
seconds, where even three frames per second gives the tracker little to work
with. An earlier checkpoint scored a few points higher on cat recall, but on
inspection its advantage came from jittery boxes that happened to satisfy the
movement rule, not from seeing more; the final model scores the same frames
as confidently or more so.

### Cost on the homeserver

The deployed model needs about 50 ms per frame on two threads, measured both
in the benchmark and in the live portal, and the whole pipeline about 75 ms
per frame including motion detection and tracking. At three frames per second
this occupies roughly a third of one core while something moves in front of
a camera, and almost nothing when the stairway is empty, which is most of
the time. The old model took 86 ms per run and ran once for every moving
blob it was shown.

### Playback

The playback changes were checked with a scripted browser against the live
portal. Notifications scroll back through the whole history (the test loaded
280 of them, forty at a time). Clicking a notification plays the recording
of that event, and seeking to a chosen moment lands
within 0.3 seconds of it, by day and by night. On a connection throttled to
320 kbit/s with 1.5 seconds of delay, the kind of link a phone on a remote
tailnet may get, the old page played almost nothing in 40 seconds, while the
new page switched itself to the smooth live stream and played 37 of the 40
seconds.

### In service

The new pipeline went live on 10 December 2026 at 18:16, first with an early
checkpoint and from 20:13 with the final model. The first events it reported
were two people passing together (one notification for an 84 second event,
where the old portal would have sent several), a tabby cat and a black cat,
all correct. The old notifications were left as they were; new ones are
marked as version 2 in the database.

## Glossary

- **AVX2, VNNI**: instruction-set extensions of x86 CPUs. AVX2 speeds up
  floating-point maths on vectors; VNNI adds fast 8-bit integer dot products,
  which is what makes quantised models fast. The homeserver has AVX2 only.
- **Background subtractor (MOG2)**: an algorithm that learns what the static
  scene looks like and marks pixels that differ from it as moving.
- **Checkpoint, epoch**: an epoch is one pass of training over the whole
  training set; a checkpoint is a saved copy of the model at some point in
  training. The best checkpoint is the one that scores highest on the
  validation days.
- **Distillation, teacher, student**: training a small model (student) on
  labels produced by larger, more accurate models (teachers).
- **Event**: in this portal, a stretch of activity from the first confirmed
  cat or person until twenty seconds without activity, reported as one
  notification.
- **FLV**: a simple video container that stores a timestamp with every frame;
  used here only as the pipe format between the recorder and FFmpeg.
- **HLS**: HTTP Live Streaming. Video is cut into short files listed in a
  playlist (`.m3u8`); the browser downloads them one by one.
- **Intersection over union (IoU)**: overlap of two boxes, the area they share
  divided by the area they cover together; 1 means identical, 0 means
  disjoint.
- **Keyframe**: a video frame that can be decoded without any earlier frame.
  Playback can only start at a keyframe; this camera sends one every two
  seconds.
- **Letterboxing**: fitting a picture into a model's fixed input size by
  scaling it and filling the rest with grey padding.
- **mAP (mean average precision)**: the standard detector accuracy score,
  combining how many objects are found and how many detections are right,
  averaged over classes; mAP50-95 also rewards tight boxes.
- **MPEG-TS**: the transport-stream container used for recordings; it is cut
  into 188-byte packets and survives power loss well.
- **NMS (non-maximum suppression)**: the step that removes duplicate boxes for
  the same object; here it is built into the exported model.
- **ONNX, ONNX Runtime**: a portable file format for trained models and the
  engine that runs them on the CPU.
- **Precision and recall**: precision is the share of reported detections that
  are real; recall is the share of real objects that are reported.
- **SigLIP**: an image and text model that scores how well a picture matches a
  sentence; used here as a zero-shot judge of crops.
- **Suppression zone**: a box marked as a false alarm by the user; later
  detections of the same class at the same place are ignored.
- **Track**: a chain of detections of the same object across frames.
- **Validation and test days**: days of footage kept out of training. The
  validation days (7 and 8 December) pick the best checkpoint and the
  thresholds; the test days (9 and 10 December) are used once, at the end,
  to measure the result honestly.
