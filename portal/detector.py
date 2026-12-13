"""Cat and person detection for the camera portal (event pipeline, v2).

How a camera is watched
-----------------------
A sampler reads the camera's own live HLS stream with ffmpeg at a low rate
(SAMPLE_FPS, default 2 frames per second, scaled to 960x540) and hands every
frame to the camera's Pipeline as soon as it arrives.

The Pipeline does four things per frame:

1. Motion. A background subtractor (OpenCV MOG2) runs on a half-size copy.
   Fixed overlay areas (the burned-in clock, the "Rec" mark) are masked out,
   because the clock changes every second and used to be reported as motion.
   When most of the picture changes at once (a light switched on, the
   infrared mode flipping, the camera panning) the frame is treated as a
   global change: the background model is reset and nothing is reported for
   a moment.
2. Detection. Only while there is motion, or while an event is still open,
   the detector runs on the whole frame, so it sees objects in context
   instead of zoomed-in fragments. Small moving blobs that the full frame
   missed can get a second, stricter look at a zoomed crop (CROP_PASS).
3. Tracking. Detections are linked frame to frame into tracks by overlap.
   A track is confirmed only after MIN_HITS detections whose best scores
   reach the class confirm threshold and that have actually moved (the box
   overlaps moving pixels, or its centre travelled). Static look-alikes such
   as railing ornaments, shoes or the switch panel never move, so they are
   not confirmed even if the model scores them.
4. Events. The first confirmed track opens an event; every later confirmed
   track of any class joins the same event; the event closes after
   END_GAP seconds without activity. A new event that starts within
   MERGE_GAP seconds of the previous one reopens it instead. One event is
   one notification row, with the set of classes seen in it, so a cat that
   walks around for two minutes produces one notification, not twenty.

The database keeps the old schema and adds columns (types, box, frame,
feedback, version), so the polling API stays compatible.
"""
import io
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

MODEL_DIR = Path(os.environ.get("MODEL_DIR", "/app/models"))
DB_PATH = Path(os.environ.get("NOTIF_DB", "/data/notifications.db"))
NOTIF_DIR = Path(os.environ.get("NOTIF_DIR", "/data/notif"))
PORTAL = os.environ.get("PORTAL_SELF", "http://127.0.0.1:8099")
ENABLED = os.environ.get("DETECT", "1") == "1"
WEBHOOK = os.environ.get("NOTIFY_WEBHOOK", "").strip()
WEBHOOK_TOKEN = os.environ.get("NOTIFY_WEBHOOK_TOKEN", "").strip()

SAMPLE_FPS = float(os.environ.get("SAMPLE_FPS", "3"))
FRAME_W = int(os.environ.get("FRAME_WIDTH", "960"))
FRAME_H = int(os.environ.get("FRAME_HEIGHT", "540"))
MIN_HITS = int(os.environ.get("MIN_HITS", "3"))
MIN_TRACK_SECONDS = float(os.environ.get("MIN_TRACK_SECONDS", "1.0"))
TRACK_TTL = float(os.environ.get("TRACK_TTL", "6"))
END_GAP = float(os.environ.get("END_GAP", "20"))
MERGE_GAP = float(os.environ.get("MERGE_GAP", "45"))
MAX_EVENT = float(os.environ.get("MAX_EVENT_SECONDS", "1800"))
HOLD = float(os.environ.get("DETECT_HOLD_SECONDS", "20"))
GLOBAL_CHANGE = float(os.environ.get("GLOBAL_CHANGE_FRACTION", "0.35"))
MOVE_OVERLAP = float(os.environ.get("MOVE_OVERLAP", "0.12"))
CROP_PASS = os.environ.get("CROP_PASS", "0") == "1"
CROP_EXTRA = float(os.environ.get("CROP_EXTRA_CONF", "0.10"))
CROP_MAX = int(os.environ.get("CROP_MAX", "1"))       # crop passes per frame (each costs one model run)
ORT_THREADS = int(os.environ.get("ORT_THREADS", "2"))
SAMPLER_STALL = float(os.environ.get("SAMPLER_STALL", "20"))   # restart a reader with no frames this long
PIPELINE_VERSION = 2

# Normalised [x1, y1, x2, y2] areas ignored for motion and detections.
# Clock overlay top right, "Rec" bottom right, "1080P" top left (room cam).
DEFAULT_MASKS = [[0.66, 0.0, 1.0, 0.075], [0.92, 0.92, 1.0, 1.0], [0.0, 0.0, 0.10, 0.09]]

_lock = threading.RLock()
_db_lock = threading.Lock()
_samplers = {}
_analyzers = {}
_model = None
_model_error = None


# ------------------------------------------------------------------ db ---
def db():
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    NOTIF_DIR.mkdir(parents=True, exist_ok=True)
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS notifications(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          camera_id TEXT NOT NULL, type TEXT NOT NULL,
          start_ts REAL NOT NULL, end_ts REAL NOT NULL,
          peak REAL NOT NULL, frames INTEGER NOT NULL,
          thumb TEXT, created_ts REAL NOT NULL, is_read INTEGER DEFAULT 0,
          status TEXT NOT NULL DEFAULT 'closed'
        );
        CREATE INDEX IF NOT EXISTS idx_notif_cam ON notifications(camera_id, id DESC);
        CREATE INDEX IF NOT EXISTS idx_notif_time ON notifications(camera_id, start_ts);
        CREATE TABLE IF NOT EXISTS suppress(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          camera_id TEXT NOT NULL, cls TEXT NOT NULL,
          x1 REAL, y1 REAL, x2 REAL, y2 REAL,
          notif_id INTEGER, created_ts REAL NOT NULL
        );
        """)
        for stmt in ("ALTER TABLE notifications ADD COLUMN status TEXT NOT NULL DEFAULT 'closed'",
                     "ALTER TABLE notifications ADD COLUMN types TEXT",
                     "ALTER TABLE notifications ADD COLUMN box TEXT",
                     "ALTER TABLE notifications ADD COLUMN frame TEXT",
                     "ALTER TABLE notifications ADD COLUMN feedback TEXT",
                     "ALTER TABLE notifications ADD COLUMN version INTEGER DEFAULT 1"):
            try:
                c.execute(stmt)
            except sqlite3.OperationalError:
                pass


def finalize_stale():
    """Close events left open by a restart."""
    with db() as c:
        c.execute("UPDATE notifications SET status='closed' WHERE status='open'")


# --------------------------------------------------------------- model ---
class Model:
    """YOLO-style ONNX detector exported with NMS: output rows are
    x1, y1, x2, y2, score, class in the letterboxed input space."""

    def __init__(self, path, meta_path):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = ORT_THREADS
        so.inter_op_num_threads = 1
        so.log_severity_level = 3
        self.sess = ort.InferenceSession(str(path), so, providers=["CPUExecutionProvider"])
        inp = self.sess.get_inputs()[0]
        self.input = inp.name
        meta = json.loads(Path(meta_path).read_text())
        self.meta = meta
        sz = meta.get("imgsz", 640)
        ih, iw = (sz, sz) if isinstance(sz, int) else (int(sz[0]), int(sz[1]))
        shape = inp.shape
        if len(shape) == 4 and isinstance(shape[2], int) and isinstance(shape[3], int):
            ih, iw = shape[2], shape[3]
        self.ih, self.iw = ih, iw
        self.classes = meta.get("classes", ["cat", "human"])
        self.thr = dict(meta.get("thresholds", {}))
        self.confirm = dict(meta.get("confirm", {}))
        for c in self.classes:
            self.thr.setdefault(c, 0.25)
            self.confirm.setdefault(c, 0.5)
        for c in self.classes:
            k = c.upper()
            if os.environ.get(f"THRESH_{k}"):
                self.thr[c] = float(os.environ[f"THRESH_{k}"])
            if os.environ.get(f"CONFIRM_{k}"):
                self.confirm[c] = float(os.environ[f"CONFIRM_{k}"])
        self.name = meta.get("model", Path(path).stem)
        self.infer_ms = 0.0
        self.runs = 0

    def detect(self, img, min_conf=None):
        """img: HxWx3 RGB uint8. Returns [(cls_index, conf, (x1, y1, x2, y2))]."""
        h, w = img.shape[:2]
        if h < 2 or w < 2:
            return []
        r = min(self.iw / w, self.ih / h)
        nw, nh = max(1, int(round(w * r))), max(1, int(round(h * r)))
        canvas = np.full((self.ih, self.iw, 3), 114, np.uint8)
        dx, dy = (self.iw - nw) // 2, (self.ih - nh) // 2
        canvas[dy:dy + nh, dx:dx + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        x = np.ascontiguousarray(canvas.transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
        t = time.perf_counter()
        out = self.sess.run(None, {self.input: x})[0][0]
        dt = (time.perf_counter() - t) * 1000
        self.infer_ms = dt if not self.runs else 0.9 * self.infer_ms + 0.1 * dt
        self.runs += 1
        res = []
        for row in out:
            conf = float(row[4])
            ci = int(row[5])
            if ci < 0 or ci >= len(self.classes):
                continue
            if conf < (min_conf if min_conf is not None else self.thr[self.classes[ci]]):
                continue
            x1 = max(0.0, min(w, (float(row[0]) - dx) / r))
            y1 = max(0.0, min(h, (float(row[1]) - dy) / r))
            x2 = max(0.0, min(w, (float(row[2]) - dx) / r))
            y2 = max(0.0, min(h, (float(row[3]) - dy) / r))
            if x2 - x1 < 2 or y2 - y1 < 2:
                continue
            res.append((ci, conf, (x1, y1, x2, y2)))
        return res


def load_model():
    global _model, _model_error
    if not ENABLED:
        _model_error = "detection disabled"
        return None
    path = Path(os.environ.get("MODEL_PATH", MODEL_DIR / "model.onnx"))
    meta = Path(os.environ.get("MODEL_META", MODEL_DIR / "model_meta.json"))
    if not path.exists() or not meta.exists():
        _model_error = "model files not found"
        return None
    try:
        _model = Model(path, meta)
        _model_error = None
    except Exception as e:
        _model = None
        _model_error = str(e)
    return _model


# ------------------------------------------------------------ geometry ---
def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def center(b):
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


def diag(b):
    return max(1.0, ((b[2] - b[0]) ** 2 + (b[3] - b[1]) ** 2) ** 0.5)


def mask_fraction(box, masks, w, h):
    """Fraction of box area inside the union-ish of normalised mask rects."""
    area = max(1.0, (box[2] - box[0]) * (box[3] - box[1]))
    tot = 0.0
    for m in masks:
        mx1, my1, mx2, my2 = m[0] * w, m[1] * h, m[2] * w, m[3] * h
        ix = max(0.0, min(box[2], mx2) - max(box[0], mx1))
        iy = max(0.0, min(box[3], my2) - max(box[1], my1))
        tot += ix * iy
    return min(1.0, tot / area)


# -------------------------------------------------------------- motion ---
class Motion:
    """MOG2 on a half-size frame with overlay masks and global-change gating."""

    def __init__(self, w, h, masks):
        self.sw, self.sh = w // 2, h // 2
        self.scale = 2.0
        self.mask = np.full((self.sh, self.sw), 255, np.uint8)
        for m in masks:
            self.mask[int(m[1] * self.sh):int(np.ceil(m[3] * self.sh)),
                      int(m[0] * self.sw):int(np.ceil(m[2] * self.sw))] = 0
        self.bg = None
        self.bright = None
        self.cooldown = 0
        self.k = np.ones((3, 3), np.uint8)
        self.fg = None

    def apply(self, frame):
        small = cv2.resize(frame, (self.sw, self.sh), interpolation=cv2.INTER_AREA)
        gray_mean = float(small.mean())
        if self.bg is None:
            self.bg = cv2.createBackgroundSubtractorMOG2(history=240, varThreshold=25,
                                                         detectShadows=True)
            self.bg.apply(small, learningRate=1.0)
            self.bright = gray_mean
            self.fg = np.zeros((self.sh, self.sw), np.uint8)
            return [], 0.0, False
        jump = abs(gray_mean - self.bright) > 18
        self.bright = 0.8 * self.bright + 0.2 * gray_mean
        fg = self.bg.apply(small, learningRate=-1 if not self.cooldown else 0.2)
        fg[fg == 127] = 0          # shadows
        fg = cv2.bitwise_and(fg, self.mask)
        fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, self.k)
        fg = cv2.dilate(fg, self.k, iterations=2)
        frac = float(np.count_nonzero(fg)) / float(np.count_nonzero(self.mask) or 1)
        if jump or frac > GLOBAL_CHANGE:
            # light switched, IR mode flipped or the camera panned: start over
            self.bg.apply(small, learningRate=1.0)
            self.cooldown = 3
            self.bright = gray_mean
            self.fg = np.zeros_like(fg)
            return [], frac, True
        if self.cooldown:
            self.cooldown -= 1
            self.fg = np.zeros_like(fg)
            return [], frac, False
        self.fg = fg
        cnts, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        boxes = []
        for c in cnts:
            if cv2.contourArea(c) < 60:
                continue
            x, y, bw, bh = cv2.boundingRect(c)
            if bw < 5 or bh < 5:
                continue
            s = self.scale
            boxes.append((x * s, y * s, (x + bw) * s, (y + bh) * s))
        return boxes, frac, False

    def overlap(self, box):
        """Fraction of the box (full-res coords) covered by moving pixels."""
        if self.fg is None:
            return 0.0
        s = self.scale
        x1, y1 = int(box[0] / s), int(box[1] / s)
        x2, y2 = max(x1 + 1, int(box[2] / s)), max(y1 + 1, int(box[3] / s))
        roi = self.fg[y1:y2, x1:x2]
        return float(np.count_nonzero(roi)) / float(roi.size or 1)


# ------------------------------------------------------------- tracker ---
class Track:
    __slots__ = ("id", "cls", "box", "first_ts", "last_ts", "hits", "confs",
                 "moving", "first_box", "confirmed", "best", "best_frame")

    def __init__(self, tid, cls, ts, conf, box, moving, frame=None):
        self.id, self.cls = tid, cls
        self.box = box
        self.first_ts = self.last_ts = ts
        self.hits = 1
        self.confs = [conf]
        self.moving = 1 if moving else 0
        self.first_box = box
        self.confirmed = False
        self.best = (conf, ts, box)
        self.best_frame = frame

    def add(self, ts, conf, box, moving, frame=None):
        self.box = box
        self.last_ts = ts
        self.hits += 1
        self.confs.append(conf)
        if len(self.confs) > 50:
            self.confs = sorted(self.confs)[-25:]
        if moving:
            self.moving += 1
        if conf > self.best[0]:
            self.best = (conf, ts, box)
            self.best_frame = frame

    def score(self):
        top = sorted(self.confs)[-3:]
        return sum(top) / len(top)

    def travelled(self):
        (ax, ay), (bx, by) = center(self.first_box), center(self.box)
        return ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5 / diag(self.first_box)


# ------------------------------------------------------------- pipeline ---
class Pipeline:
    """Frames in, event updates out. No I/O, so it runs the same way live
    and in the offline replay tool (tools/replay.py)."""

    def __init__(self, model, cam=None, w=FRAME_W, h=FRAME_H):
        cam = cam or {}
        self.model = model
        self.w, self.h = w, h
        self.masks = cam.get("detect_masks") or DEFAULT_MASKS
        self.motion = Motion(w, h, self.masks)
        self.confirm = dict(model.confirm)
        self.confirm.update({k: float(v) for k, v in (cam.get("detect_confirm") or {}).items()})
        self.tracks = []
        self.next_tid = 1
        self.event = None
        self.last_closed = None
        self.last_motion = 0.0
        self.suppress = []          # [(cls, box)]
        self.stats = {"frames": 0, "detect_runs": 0, "crop_runs": 0, "global_changes": 0,
                      "dets": 0, "confirmed_tracks": 0}

    # -- detection on one frame
    def _detect(self, frame, mboxes):
        m = self.model
        dets = []
        for ci, conf, box in m.detect(frame):
            dets.append((m.classes[ci], conf, box, False))
        self.stats["detect_runs"] += 1
        if CROP_PASS and mboxes:
            done = []
            for mb in mboxes[:6]:
                if len(done) >= CROP_MAX:
                    break
                bw, bh = mb[2] - mb[0], mb[3] - mb[1]
                if max(bw, bh) > 0.22 * self.h:
                    continue          # big enough for the full-frame pass
                if any(iou(mb, d[2]) > 0.1 or _inside(center(d[2]), mb) for d in dets):
                    continue
                if any(_inside(center(mb), r) for r in done):
                    continue          # already inside an earlier crop
                side = max(160.0, 2.2 * max(bw, bh))
                cx, cy = center(mb)
                x1 = int(max(0, cx - side / 2))
                y1 = int(max(0, cy - side / 2))
                x2 = int(min(self.w, cx + side / 2))
                y2 = int(min(self.h, cy + side / 2))
                crop = frame[y1:y2, x1:x2]
                if crop.size == 0:
                    continue
                done.append((x1, y1, x2, y2))
                self.stats["crop_runs"] += 1
                for ci, conf, b in m.detect(np.ascontiguousarray(crop)):
                    cls = m.classes[ci]
                    if conf < m.thr[cls] + CROP_EXTRA:
                        continue
                    dets.append((cls, conf, (b[0] + x1, b[1] + y1, b[2] + x1, b[3] + y1), True))
        out = []
        for cls, conf, box, from_crop in dets:
            if mask_fraction(box, self.masks, self.w, self.h) > 0.4:
                continue
            if any(c == cls and iou(box, sb) > 0.6 for c, sb in self.suppress):
                continue          # marked as a false alarm at this spot before
            out.append((cls, conf, box))
        self.stats["dets"] += len(out)
        return out

    # -- tracking
    def _associate(self, ts, dets, frame):
        newly = []
        used = set()
        for cls, conf, box in sorted(dets, key=lambda d: -d[1]):
            moving = self.motion.overlap(box) >= MOVE_OVERLAP
            best, bscore = None, 0.0
            for t in self.tracks:
                if t.cls != cls or t.id in used or ts - t.last_ts > TRACK_TTL:
                    continue
                s = iou(t.box, box)
                if s < 0.15:
                    (ax, ay), (bx, by) = center(t.box), center(box)
                    dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
                    if dist < 0.8 * max(diag(t.box), diag(box)):
                        s = 0.15 * (1 - dist / (0.8 * max(diag(t.box), diag(box)))) + 0.01
                    else:
                        continue
                if s > bscore:
                    best, bscore = t, s
            if best is None:
                best = Track(self.next_tid, cls, ts, conf, box, moving, frame)
                self.next_tid += 1
                self.tracks.append(best)
            else:
                best.add(ts, conf, box, moving, frame)
            used.add(best.id)
            if not best.confirmed and self._confirmable(best):
                best.confirmed = True
                self.stats["confirmed_tracks"] += 1
                newly.append(best)
        self.tracks = [t for t in self.tracks if ts - t.last_ts <= TRACK_TTL]
        return newly

    def _confirmable(self, t):
        return (t.hits >= MIN_HITS
                and t.last_ts - t.first_ts >= MIN_TRACK_SECONDS
                and t.score() >= self.confirm.get(t.cls, 0.5)
                and (t.moving >= 1 or t.travelled() >= 0.25))

    # -- events
    def _open(self, ts, track):
        ev = None
        if self.last_closed and track.first_ts - self.last_closed["end_ts"] <= MERGE_GAP:
            ev = self.last_closed
            ev["status"] = "open"
            self.last_closed = None
            kind = "reopen"
        else:
            ev = {"start_ts": track.first_ts, "end_ts": ts, "types": {}, "status": "open",
                  "activity": ts, "nid": None}
            kind = "open"
        self.event = ev
        return kind

    def feed(self, ts, frame):
        """Process one RGB frame (FRAME_H x FRAME_W). Returns a list of
        (kind, event, extra) with kind in open, reopen, class, update, close."""
        self.stats["frames"] += 1
        updates = []
        mboxes, _frac, global_change = self.motion.apply(frame)
        if global_change:
            self.stats["global_changes"] += 1
        if mboxes:
            self.last_motion = ts
        ev = self.event
        want = bool(mboxes) or (ev is not None) or (ts - self.last_motion < HOLD and
                                                     any(ts - t.last_ts < TRACK_TTL for t in self.tracks))
        dets = []
        if want and not global_change:
            # no motion but an event is still open (a cat sitting still):
            # look every second frame only
            if mboxes or self.stats["frames"] % 2 == 0:
                dets = self._detect(frame, mboxes)
        newly = self._associate(ts, dets, frame) if dets else []
        if not dets:
            self.tracks = [t for t in self.tracks if ts - t.last_ts <= TRACK_TTL]

        for t in newly:
            if self.event is None:
                kind = self._open(ts, t)
                updates.append((kind, self.event, None))
            ev = self.event
            info = ev["types"].get(t.cls)
            if info is None:
                ev["types"][t.cls] = {"peak": t.best[0], "hits": t.hits, "best": t.best,
                                      "frame": t.best_frame}
                updates.append(("class", ev, t.cls))
            ev["start_ts"] = min(ev["start_ts"], t.first_ts)

        ev = self.event
        if ev is not None:
            active = False
            for cls, conf, box in dets:
                if cls in ev["types"] and conf >= self.model.thr[cls]:
                    info = ev["types"][cls]
                    info["hits"] += 1
                    active = True
                    if conf > info["peak"]:
                        info["peak"] = conf
                        info["best"] = (conf, ts, box)
                        info["frame"] = frame
                        info["dirty"] = True
            if active:
                ev["activity"] = ts
                ev["end_ts"] = ts
                updates.append(("update", ev, None))
            elif mboxes and any(t.confirmed for t in self.tracks):
                ev["activity"] = ts
            if ts - ev["activity"] > END_GAP or ts - ev["start_ts"] > MAX_EVENT:
                ev["status"] = "closed"
                self.event = None
                self.last_closed = ev if ts - ev["start_ts"] <= MAX_EVENT else None
                for t in self.tracks:
                    t.confirmed = t.confirmed and ts - t.last_ts < 1.0
                updates.append(("close", ev, None))
        return updates

    def flush(self, ts):
        if self.event is not None:
            ev = self.event
            ev["status"] = "closed"
            self.event = None
            return [("close", ev, None)]
        return []


def _inside(pt, box):
    return box[0] <= pt[0] <= box[2] and box[1] <= pt[1] <= box[3]


# ------------------------------------------------------------- outputs ---
def _primary(types):
    if not types:
        return "cat"
    return max(types.items(), key=lambda kv: kv[1]["peak"])[0]


def _jpeg(img, quality=82):
    b = io.BytesIO()
    Image.fromarray(img).save(b, "JPEG", quality=quality)
    return b.getvalue()


def _crop_jpeg(frame, box):
    x1, y1, x2, y2 = box
    w, h = max(1.0, x2 - x1), max(1.0, y2 - y1)
    x1 = max(0, int(x1 - 0.15 * w))
    y1 = max(0, int(y1 - 0.15 * h))
    x2 = min(frame.shape[1], int(x2 + 0.15 * w))
    y2 = min(frame.shape[0], int(y2 + 0.15 * h))
    crop = frame[y1:y2, x1:x2]
    if not crop.size:
        return _jpeg(frame)
    im = Image.fromarray(crop)
    if im.width < 120:
        im = im.resize((120, max(1, int(120 * im.height / im.width))), Image.BILINEAR)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=85)
    return b.getvalue()


def _frame_jpeg(frame, types):
    im = Image.fromarray(frame)
    d = ImageDraw.Draw(im)
    colours = {"cat": (255, 170, 40), "human": (80, 160, 255)}
    for cls, info in types.items():
        conf, _ts, box = info["best"]
        col = colours.get(cls, (255, 255, 0))
        d.rectangle(box, outline=col, width=3)
        d.text((box[0] + 4, max(0, box[1] - 14)), f"{cls} {conf:.2f}", fill=col)
    im = im.resize((640, int(640 * im.height / im.width)), Image.BILINEAR)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=80)
    return b.getvalue()


def _webhook(cam_name, title, body, tags):
    if not WEBHOOK:
        return
    headers = {"Title": title, "Tags": tags, "Priority": "high", "Content-Type": "text/plain"}
    if WEBHOOK_TOKEN:
        headers["Authorization"] = f"Bearer {WEBHOOK_TOKEN}"
    try:
        req = urllib.request.Request(WEBHOOK, data=body.encode(), headers=headers)
        urllib.request.urlopen(req, timeout=6).read()
    except Exception as e:
        print("webhook failed:", e, flush=True)


class Store:
    """Writes pipeline updates for one camera into SQLite and thumbnails."""

    def __init__(self, camera_id, cam_name):
        self.cid = camera_id
        self.name = cam_name
        self.last_img_write = 0.0

    def handle(self, kind, ev, extra):
        types = ev["types"]
        primary = _primary(types)
        tlist = ",".join(sorted(types))
        peak = max((i["peak"] for i in types.values()), default=0.0)
        hits = sum(i["hits"] for i in types.values())
        box = json.dumps({c: [round(v, 1) for v in i["best"][2]] for c, i in types.items()})
        with _db_lock, db() as c:
            if ev.get("nid") is None:
                if not types:
                    return
                cur = c.execute(
                    "INSERT INTO notifications(camera_id,type,types,start_ts,end_ts,peak,frames,"
                    "created_ts,status,box,version) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (self.cid, primary, tlist, ev["start_ts"], ev["end_ts"], peak, hits,
                     time.time(), "open", box, PIPELINE_VERSION))
                ev["nid"] = cur.lastrowid
            else:
                c.execute("UPDATE notifications SET type=?, types=?, start_ts=?, end_ts=?, peak=?,"
                          " frames=?, status=?, box=? WHERE id=?",
                          (primary, tlist, ev["start_ts"], ev["end_ts"], peak, hits,
                           ev["status"], box, ev["nid"]))
                if kind == "reopen":
                    c.execute("UPDATE notifications SET is_read=0 WHERE id=?", (ev["nid"],))
        self._images(ev, kind)
        if kind == "class":
            first = len(types) == 1
            when = time.strftime("%H:%M:%S", time.localtime(ev["start_ts"]))
            conf = types[extra]["peak"]
            if first:
                title = f"{extra} detected"
                body = f"{extra.upper()} at {self.name} since {when} (conf {conf:.2f})"
            else:
                title = f"{extra} also detected"
                body = f"{extra.upper()} also at {self.name} ({'+'.join(sorted(types))}, conf {conf:.2f})"
            threading.Thread(target=_webhook, args=(self.name, title, body, extra),
                             daemon=True).start()

    def _images(self, ev, kind):
        types = ev["types"]
        if not types or ev.get("nid") is None:
            return
        dirty = kind in ("class", "open", "reopen") or any(i.get("dirty") for i in types.values())
        if not dirty or (kind == "update" and time.time() - self.last_img_write < 2.0):
            return
        primary = _primary(types)
        info = types[primary]
        frame = info.get("frame")
        if frame is None:
            frame = next((i["frame"] for i in types.values() if i.get("frame") is not None), None)
        if frame is None:
            return
        d = NOTIF_DIR / self.cid
        d.mkdir(parents=True, exist_ok=True)
        nid = ev["nid"]
        (d / f"{nid}.jpg").write_bytes(_crop_jpeg(frame, info["best"][2]))
        (d / f"{nid}_f.jpg").write_bytes(_frame_jpeg(frame, types))
        with _db_lock, db() as c:
            c.execute("UPDATE notifications SET thumb=?, frame=? WHERE id=?",
                      (f"{nid}.jpg", f"{nid}_f.jpg", nid))
        for i in types.values():
            i["dirty"] = False
        self.last_img_write = time.time()


# ------------------------------------------------------------- threads ---
class Sampler(threading.Thread):
    def __init__(self, cam):
        super().__init__(daemon=True)
        self.cam = cam
        self.slug = cam["id"]
        self.queue = deque(maxlen=8)
        self.cond = threading.Condition()
        self.stop_evt = threading.Event()
        self.proc = None
        self.last_frame = 0.0
        self.started = 0.0
        self.dropped = 0
        self.restarts = 0

    def _watchdog(self):
        # ffmpeg's HLS reader can wait forever: when the recorder restarts, the
        # live playlist starts again at segment 0 and the reader keeps waiting
        # for a higher sequence number. No frame for SAMPLER_STALL seconds means
        # the reader is stuck, so kill it and let run() start a fresh one.
        while not self.stop_evt.wait(5):
            p = self.proc
            if p is not None and p.poll() is None and \
                    time.time() - max(self.last_frame, self.started) > SAMPLER_STALL:
                print(f"sampler {self.slug}: no frames for {SAMPLER_STALL:.0f} s, restarting", flush=True)
                self.restarts += 1
                p.kill()

    def run(self):
        threading.Thread(target=self._watchdog, daemon=True).start()
        url = f"{PORTAL}/hls/{self.slug}/index.m3u8"
        nbytes = FRAME_W * FRAME_H * 3
        while not self.stop_evt.is_set():
            # An upside-down camera is turned the right way up before anything
            # else sees the frame, so the model, the saved notification frames
            # and the suppression boxes all work in one upright coordinate
            # system. Flipping a decoded frame costs almost nothing.
            vf = f"fps={SAMPLE_FPS},scale={FRAME_W}:{FRAME_H}"
            if self.cam.get("flip"):
                vf += ",hflip,vflip"
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-threads", "1",
                   "-i", url, "-vf", vf,
                   "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
            got = 0
            try:
                self.started = time.time()
                self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL)
                while not self.stop_evt.is_set():
                    data = self.proc.stdout.read(nbytes)
                    if not data or len(data) < nbytes:
                        break
                    frame = np.frombuffer(data, np.uint8).reshape(FRAME_H, FRAME_W, 3)
                    ts = time.time()
                    with self.cond:
                        if len(self.queue) == self.queue.maxlen:
                            self.dropped += 1
                        self.queue.append((ts, frame))
                        self.cond.notify()
                    self.last_frame = ts
                    got += 1
            except Exception as e:
                print(f"sampler {self.slug}: {e}", flush=True)
            finally:
                if self.proc and self.proc.poll() is None:
                    self.proc.kill()
                self.proc = None
            self.stop_evt.wait(3 if got else 30)

    def get(self, timeout=1.0):
        with self.cond:
            if not self.queue:
                self.cond.wait(timeout)
            return self.queue.popleft() if self.queue else None

    def stop(self):
        self.stop_evt.set()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


class Analyzer(threading.Thread):
    def __init__(self, cam, sampler):
        super().__init__(daemon=True)
        self.cam = cam
        self.slug = cam["id"]
        self.sampler = sampler
        self.stop_evt = threading.Event()
        self.pipe = Pipeline(_model, cam)
        self.store = Store(self.slug, cam.get("name", self.slug))
        self.last_ts = 0.0
        self.proc_ms = 0.0
        self._sup_t = 0.0

    def _load_suppress(self):
        with db() as c:
            rows = c.execute("SELECT cls,x1,y1,x2,y2 FROM suppress WHERE camera_id=?",
                             (self.slug,)).fetchall()
        self.pipe.suppress = [(r["cls"], (r["x1"], r["y1"], r["x2"], r["y2"])) for r in rows]

    def run(self):
        while not self.stop_evt.is_set():
            if time.time() - self._sup_t > 60:
                self._sup_t = time.time()
                try:
                    self._load_suppress()
                except Exception as e:
                    print(f"suppress {self.slug}: {e}", flush=True)
            item = self.sampler.get(1.0)
            now = time.time()
            if item is None:
                if self.pipe.event is not None and now - self.pipe.event["activity"] > END_GAP + 5:
                    for u in self.pipe.flush(now):
                        self._handle(u)
                continue
            ts, frame = item
            t = time.perf_counter()
            try:
                for u in self.pipe.feed(ts, frame):
                    self._handle(u)
            except Exception as e:
                print(f"pipeline {self.slug}: {e}", flush=True)
            dt = (time.perf_counter() - t) * 1000
            self.proc_ms = 0.95 * self.proc_ms + 0.05 * dt
            self.last_ts = ts

    def _handle(self, u):
        try:
            self.store.handle(*u)
        except Exception as e:
            print(f"store {self.slug}: {e}", flush=True)

    def stop(self):
        self.stop_evt.set()


def start(cam):
    if not ENABLED:
        return
    if _model is None and load_model() is None:
        return
    stop(cam["id"])
    s = Sampler(cam)
    a = Analyzer(cam, s)
    with _lock:
        _samplers[cam["id"]] = s
        _analyzers[cam["id"]] = a
    s.start()
    a.start()


def stop(cid):
    with _lock:
        s = _samplers.pop(cid, None)
        a = _analyzers.pop(cid, None)
    if a:
        a.stop()
        if a.pipe.event is not None:
            for u in a.pipe.flush(time.time()):
                a._handle(u)
    if s:
        s.stop()


def supervisor():
    while True:
        time.sleep(10)
        if _model is None:
            continue
        with _lock:
            items = [(cid, s, a) for cid, s in _samplers.items()
                     for a in [_analyzers.get(cid)] if a]
        for cid, s, a in items:
            if not s.is_alive():
                s2 = Sampler(s.cam)
                a.sampler = s2
                with _lock:
                    _samplers[cid] = s2
                s2.start()
            if not a.is_alive():
                a2 = Analyzer(a.cam, a.sampler)
                with _lock:
                    _analyzers[cid] = a2
                a2.start()


# ----------------------------------------------------------------- api ---
def predict_image(img):
    if _model is None:
        return None
    best = {c: 0.0 for c in _model.classes}
    for ci, conf, _box in _model.detect(np.asarray(img.convert("RGB")), min_conf=0.01):
        c = _model.classes[ci]
        best[c] = max(best[c], conf)
    return best


def status():
    with _lock:
        cams = {}
        for cid, s in _samplers.items():
            a = _analyzers.get(cid)
            cams[cid] = {
                "sampler_alive": s.is_alive(),
                "analyzer_alive": a.is_alive() if a else False,
                "last_frame": s.last_frame,
                "dropped_frames": s.dropped, "sampler_restarts": s.restarts,
                "frame_ms": round(a.proc_ms, 1) if a else None,
                "event_open": bool(a and a.pipe.event is not None),
                "tracks": len(a.pipe.tracks) if a else 0,
                "stats": dict(a.pipe.stats) if a else {},
            }
        return {
            "enabled": ENABLED,
            "error": _model_error,
            "pipeline": PIPELINE_VERSION,
            "model": _model.name if _model else "",
            "input": [_model.ih, _model.iw] if _model else None,
            "infer_ms": round(_model.infer_ms, 1) if _model else None,
            "thresholds": _model.thr if _model else None,
            "confirm": _model.confirm if _model else None,
            "sample_fps": SAMPLE_FPS,
            "min_hits": MIN_HITS,
            "end_gap": END_GAP,
            "merge_gap": MERGE_GAP,
            "webhook": bool(WEBHOOK),
            "cameras": cams,
        }


def _row(r):
    d = dict(r)
    d["types"] = [t for t in (d.get("types") or d.get("type") or "").split(",") if t]
    d["thumb_url"] = f"/api/notifications/{d['id']}/thumb.jpg" if d.get("thumb") else None
    d["frame_url"] = f"/api/notifications/{d['id']}/frame.jpg" if d.get("frame") else None
    d.pop("thumb", None)
    d.pop("frame", None)
    d.pop("box", None)
    return d


COLS = ("id,camera_id,type,types,start_ts,end_ts,peak,frames,thumb,frame,is_read,created_ts,"
        "status,feedback,version")


def list_notifications(camera_id=None, limit=50, before_id=None, after_id=None,
                       typ=None, unread=False):
    q = f"SELECT {COLS} FROM notifications"
    where, params = [], []
    if camera_id:
        where.append("camera_id=?")
        params.append(camera_id)
    if before_id:
        where.append("id<?")
        params.append(int(before_id))
    if after_id:
        where.append("id>?")
        params.append(int(after_id))
    if typ:
        where.append("(type=? OR instr(ifnull(types,''), ?) > 0)")
        params += [typ, typ]
    if unread:
        where.append("is_read=0")
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY id " + ("ASC" if after_id else "DESC") + " LIMIT ?"
    params.append(int(limit))
    with db() as c:
        return [_row(r) for r in c.execute(q, params).fetchall()]


def events_between(camera_id, start, end):
    with db() as c:
        rows = c.execute(f"SELECT {COLS} FROM notifications WHERE camera_id=? AND end_ts>=? "
                         "AND start_ts<=? ORDER BY start_ts LIMIT 5000",
                         (camera_id, start, end)).fetchall()
    out = []
    for r in rows:
        d = _row(r)
        out.append({k: d[k] for k in ("id", "type", "types", "start_ts", "end_ts", "peak",
                                      "status", "feedback", "is_read", "thumb_url")})
    return out


def notification_stats(camera_id):
    with db() as c:
        r = c.execute("SELECT count(*) total, sum(is_read=0) unread,"
                      " sum(type='cat' OR instr(ifnull(types,''),'cat')>0) cat,"
                      " sum(type='human' OR instr(ifnull(types,''),'human')>0) human,"
                      " sum(feedback='false') false_alarms"
                      " FROM notifications WHERE camera_id=?", (camera_id,)).fetchone()
    return {k: (r[k] or 0) for k in r.keys()}


def unread_counts():
    with db() as c:
        return {r[0]: r[1] for r in c.execute(
            "SELECT camera_id, COUNT(*) FROM notifications WHERE is_read=0 GROUP BY camera_id")}


def mark_read(nid):
    with _db_lock, db() as c:
        c.execute("UPDATE notifications SET is_read=1 WHERE id=?", (int(nid),))


def mark_all_read(camera_id):
    with _db_lock, db() as c:
        return c.execute("UPDATE notifications SET is_read=1 WHERE camera_id=? AND is_read=0",
                         (camera_id,)).rowcount


def set_feedback(nid, label):
    with _db_lock, db() as c:
        r = c.execute("SELECT camera_id, box, type FROM notifications WHERE id=?",
                      (int(nid),)).fetchone()
        if not r:
            return False
        c.execute("UPDATE notifications SET feedback=?, is_read=CASE WHEN ? IS NULL THEN is_read"
                  " ELSE 1 END WHERE id=?", (label, label, int(nid)))
        c.execute("DELETE FROM suppress WHERE notif_id=?", (int(nid),))
        if label == "false" and r["box"]:
            try:
                boxes = json.loads(r["box"])
            except ValueError:
                boxes = {}
            for cls, b in boxes.items():
                c.execute("INSERT INTO suppress(camera_id,cls,x1,y1,x2,y2,notif_id,created_ts)"
                          " VALUES(?,?,?,?,?,?,?,?)",
                          (r["camera_id"], cls, *b, int(nid), time.time()))
    return True


def purge(cid):
    with _db_lock, db() as c:
        c.execute("DELETE FROM notifications WHERE camera_id=?", (cid,))
        c.execute("DELETE FROM suppress WHERE camera_id=?", (cid,))
    shutil.rmtree(NOTIF_DIR / cid, ignore_errors=True)


def thumb_path(nid):
    with db() as c:
        r = c.execute("SELECT camera_id,thumb FROM notifications WHERE id=?", (int(nid),)).fetchone()
    if not r or not r["thumb"]:
        return None
    return NOTIF_DIR / r["camera_id"] / r["thumb"]


def frame_path(nid):
    with db() as c:
        r = c.execute("SELECT camera_id,frame FROM notifications WHERE id=?", (int(nid),)).fetchone()
    if not r or not r["frame"]:
        return None
    return NOTIF_DIR / r["camera_id"] / r["frame"]
