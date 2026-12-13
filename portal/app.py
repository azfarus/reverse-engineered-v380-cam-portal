import atexit
import gzip
import io
import json
import math
import os
import shutil
import signal
import tempfile
import socket
import subprocess
import sys
import threading
import time
import uuid
import wave
from pathlib import Path

from flask import (Flask, Response, abort, jsonify, request, send_file,
                   send_from_directory)

sys.path.insert(0, "/app")
from v380_live import V380                      # noqa: E402
from v380_ctl import decode_alaw, decode_ima    # noqa: E402
import detector                                 # noqa: E402
import recindex                                 # noqa: E402

BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DATA_DIR", BASE / "data"))
REC = Path(os.environ.get("REC_DIR", BASE / "recordings"))
HLS = Path(os.environ.get("HLS_DIR", BASE / "hls"))
QUOTA_GB = float(os.environ.get("RECORDINGS_QUOTA_GB", "32"))
QUOTA = int(QUOTA_GB * 1024 ** 3)
SEGMENT = int(os.environ.get("SEGMENT_SECONDS", "300"))
AUTH_USER = os.environ.get("CAM_PORTAL_USER", "admin")
AUTH_PASS = os.environ.get("CAM_PORTAL_PASS", "")
# WORKERS=0 runs the web side only (no camera sessions, no recording, no
# pruning, no clock sync). Used for a development copy next to the real one.
WORKERS = os.environ.get("WORKERS", "1") == "1"
HLS_LIST = int(os.environ.get("HLS_LIST_SIZE", "8"))
CFG = DATA / "cameras.json"
SAVED = DATA / "devices.json"
PY = sys.executable

for d in (DATA, REC, HLS):
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

INDEX = recindex.RecIndex(DATA / "recindex.db", REC)

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["JSON_SORT_KEYS"] = False


@app.after_request
def _cache_fonts(resp):
    # Font files never change under the same name; let browsers keep them for
    # 30 days so a slow remote link does not re-check them on every visit.
    if request.path.startswith("/static/fonts/") and resp.status_code in (200, 304):
        resp.cache_control.no_cache = None
        resp.cache_control.public = True
        resp.cache_control.max_age = 30 * 86400
        if request.path.endswith(".woff2"):
            resp.headers["Content-Type"] = "font/woff2"
    return resp

_lock = threading.RLock()
_cams = {}
_saved = {}


# ---------------------------------------------------------------- config ---
def load_config():
    global _cams
    with _lock:
        if CFG.exists():
            try:
                data = json.loads(CFG.read_text())
                _cams = {c["id"]: c for c in data.get("cameras", [])}
            except Exception as e:
                print("config load failed:", e, file=sys.stderr)
                _cams = {}
        else:
            _cams = {}


def save_config():
    with _lock:
        tmp = CFG.with_suffix(".tmp")
        tmp.write_text(json.dumps({"cameras": list(_cams.values())}, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(CFG)


def public_cam(cam):
    d = {k: cam[k] for k in ("id", "name", "host", "devid", "user", "quality")}
    # Whether the picture is turned 180 degrees for display and for detection,
    # for a camera that is physically mounted upside down.
    d["flip"] = bool(cam.get("flip"))
    return d


# ------------------------------------------------------- remembered devices ---
def load_saved():
    global _saved
    with _lock:
        if SAVED.exists():
            try:
                _saved = json.loads(SAVED.read_text()).get("devices", {})
            except Exception as e:
                print("saved devices load failed:", e, file=sys.stderr)
                _saved = {}
        else:
            _saved = {}


def save_saved():
    with _lock:
        tmp = SAVED.with_suffix(".tmp")
        tmp.write_text(json.dumps({"devices": _saved}, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(SAVED)


def remember(cam):
    with _lock:
        _saved[str(cam["devid"])] = {
            "devid": int(cam["devid"]),
            "user": cam.get("user") or "admin",
            "password": cam["password"],
            "quality": int(cam.get("quality", 1)),
            "name": cam.get("name", "camera"),
            "host": cam.get("host", ""),
            "id": cam["id"],
            "saved_at": int(time.time()),
        }
        save_saved()


def recall(devid):
    with _lock:
        return dict(_saved.get(str(devid), {}))


def public_saved():
    with _lock:
        return [{k: v[k] for k in ("devid", "user", "name", "host", "id", "saved_at") if k in v}
                for v in _saved.values()]


# --------------------------------------------------------------- workers ---
class Worker(threading.Thread):
    def __init__(self, cam):
        super().__init__(daemon=True)
        self.cam = dict(cam)
        self.slug = cam["id"]
        self.stop_evt = threading.Event()
        self.lock = threading.Lock()
        self.procs = ()
        self.restarts = 0
        self.started_at = None
        self.log_path = DATA / f"log-{self.slug}.log"

    def run(self):
        rec_dir = REC / self.slug
        hls_dir = HLS / self.slug
        rec_dir.mkdir(parents=True, exist_ok=True)
        hls_dir.mkdir(parents=True, exist_ok=True)
        tee = (
            f"[f=segment:segment_time={SEGMENT}:segment_format=mpegts:strftime=1:reset_timestamps=1]"
            f"{rec_dir}/%Y%m%d-%H%M%S.ts"
            # The camera sends a keyframe every 2 s, so segments are 2 s long.
            # Eight segments in the playlist plus four kept on disk after they
            # leave it give a slow client about 24 s to fetch a segment.
            f"|[f=hls:hls_time=2:hls_list_size={HLS_LIST}:hls_delete_threshold=4"
            f":hls_flags=delete_segments+omit_endlist+program_date_time]"
            f"{hls_dir}/index.m3u8"
            # "Smooth" live playlist for slow or high-latency links: 6 s
            # segments mean one request per 6 s instead of per 2 s, which
            # matters more than bandwidth on a relayed tailnet connection.
            f"|[f=hls:hls_time=6:hls_list_size=6:hls_delete_threshold=4"
            f":hls_flags=delete_segments+omit_endlist+program_date_time]"
            f"{hls_dir}/smooth.m3u8"
        )
        # The reader sends FLV stamped with the camera's capture time (see
        # FlvWriter in v380_live.py), so recordings follow the wall clock:
        # night footage (15 fps) plays at normal speed and stalls are gaps.
        ff = [
            "ffmpeg", "-hide_banner", "-loglevel", "warning",
            "-fflags", "nobuffer", "-probesize", "65536", "-analyzeduration", "500000",
            "-f", "flv", "-i", "-",
            "-c", "copy", "-f", "tee", "-map", "0:v", tee,
        ]
        with open(self.log_path, "ab", buffering=0) as log:
            while not self.stop_evt.is_set():
                log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} starting ===\n".encode())
                # A new ffmpeg numbers its live segments from 0 again; remove
                # what the previous one left so stale segments do not pile up.
                for f in list(hls_dir.glob("*.ts")) + list(hls_dir.glob("*.m3u8")):
                    try:
                        f.unlink()
                    except OSError:
                        pass
                reader = [
                    PY, "/app/v380_live.py",
                    "--host", str(self.cam["host"]),
                    "--id", str(self.cam["devid"]),
                    "--user", str(self.cam.get("user") or "admin"),
                    "--pass", str(self.cam["password"]),
                    "--quality", str(self.cam.get("quality", 1)),
                    "--max-queue", "0", "--reconnect", "--flv",
                ]
                p1 = p2 = None
                try:
                    p1 = subprocess.Popen(reader, stdout=subprocess.PIPE, stderr=log)
                    p2 = subprocess.Popen(ff, stdin=p1.stdout, stdout=subprocess.DEVNULL, stderr=log)
                    assert p1.stdout is not None
                    p1.stdout.close()
                    with self.lock:
                        self.procs = (p1, p2)
                        self.restarts += 1
                        self.started_at = time.time()
                    while not self.stop_evt.is_set() and p2.poll() is None:
                        self.stop_evt.wait(1.0)
                except Exception as e:
                    log.write(f"worker error: {e}\n".encode())
                finally:
                    _stop_pipeline(p1, p2)
                    with self.lock:
                        self.procs = ()
                if not self.stop_evt.is_set():
                    self.stop_evt.wait(30.0)

    def running(self):
        with self.lock:
            return bool(self.procs) and self.procs[1].poll() is None

    def stop(self, wait=True):
        self.stop_evt.set()
        with self.lock:
            procs = self.procs
        # Only the reader is signalled here; the worker loop then lets FFmpeg
        # finish the recording (see _stop_pipeline).
        if procs and procs[0].poll() is None:
            procs[0].terminate()
        if wait:
            self.join(timeout=10)

    def tail(self, n=1200):
        try:
            with open(self.log_path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - n))
                return f.read().decode("utf-8", "replace")
        except OSError:
            return ""


_workers = {}


def start_worker(cam):
    with _lock:
        old = _workers.pop(cam["id"], None)
    if old:
        old.stop()
    w = Worker(cam)
    w.start()
    with _lock:
        _workers[cam["id"]] = w
    return w


def _stop_pipeline(reader, ff):
    """Stop a camera reader and the FFmpeg it feeds without losing video.

    The reader is stopped first, so FFmpeg sees the end of its input, writes
    out what it still holds in memory and closes the recording properly.
    Sending SIGTERM to FFmpeg itself makes it abandon those writes, which
    leaves the file ending in a half-written frame that stops playback.
    """
    if reader and reader.poll() is None:
        reader.terminate()
    for p, grace in ((reader, 3), (ff, 5)):
        if not p:
            continue
        try:
            p.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            p.terminate()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()


def stop_worker(cid):
    with _lock:
        w = _workers.pop(cid, None)
    if w:
        w.stop()


# --------------------------------------------------------------- storage ---
_scan = {"t": 0.0, "used": 0, "files": 0}


def scan_storage(force=False):
    now = time.time()
    if not force and now - _scan["t"] < 10:
        return _scan
    per = {}
    total = files = 0
    for d in REC.iterdir() if REC.is_dir() else []:
        if not d.is_dir():
            continue
        used = n = 0
        for p in d.glob("*.ts"):
            try:
                used += p.stat().st_size
                n += 1
            except OSError:
                pass
        per[d.name] = {"used": used, "files": n, "quota": QUOTA}
        total += used
        files += n
    _scan.update(t=now, used=total, files=files, per=per)
    return _scan


def prune_once():
    removed = 0
    cutoff = time.time() - max(120, SEGMENT // 2)
    dirs = [d for d in REC.iterdir() if d.is_dir()] if REC.is_dir() else []
    for d in dirs:
        files = []
        for p in d.glob("*.ts"):
            try:
                st = p.stat()
            except OSError:
                continue
            files.append((st.st_mtime, st.st_size, p))
        total = sum(f[1] for f in files)
        if total <= QUOTA:
            continue
        for mtime, size, p in sorted(files):
            if total <= QUOTA * 0.97:
                break
            if mtime > cutoff:
                break
            try:
                p.unlink()
                total -= size
                removed += 1
            except OSError:
                pass
    if removed:
        _scan["t"] = 0.0
    return removed


def pruner():
    while True:
        try:
            prune_once()
        except Exception as e:
            print("prune error:", e, file=sys.stderr)
        time.sleep(30)


# -------------------------------------------------------------- controls ---
def open_cam(cam, audio=False):
    c = V380(str(cam["host"]), int(cam["devid"]),
             str(cam.get("user") or "admin"), str(cam["password"]),
             int(cam.get("quality", 1)), audio)
    c.login()
    c.open_stream()
    return c


def stream_fresh(cid, seconds=15.0):
    d = HLS / cid
    try:
        newest = max((p.stat().st_mtime for p in d.glob("*.ts")), default=0)
    except OSError:
        newest = 0
    return (time.time() - newest) < seconds


def get_cam(cid):
    with _lock:
        cam = _cams.get(cid)
    if not cam:
        abort(404)
    return cam


# ------------------------------------------------------------------ http ---
@app.before_request
def basic_auth():
    if not AUTH_PASS or request.path.startswith("/hls/"):
        return None
    a = request.authorization
    if not a or a.username != AUTH_USER or a.password != AUTH_PASS:
        return Response("Authentication required", 401,
                        {"WWW-Authenticate": 'Basic realm="camera portal"'})
    return None


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/hls/<slug>/<path:name>")
def hls(slug, name):
    d = HLS / slug
    if not d.is_dir():
        abort(404)
    return send_from_directory(d, name, max_age=1)


@app.route("/api/state")
def state():
    with _lock:
        cams = list(_cams.values())
        workers = dict(_workers)
    out = []
    for c in cams:
        w = workers.get(c["id"])
        out.append({
            **public_cam(c),
            "online": bool(w and w.running() and stream_fresh(c["id"])),
            "restarts": w.restarts if w else 0,
            "log": w.tail() if w else "",
        })
    unread = detector.unread_counts()
    for c in out:
        c["unread"] = unread.get(c["id"], 0)
    st = scan_storage()
    du = shutil.disk_usage(REC)
    return jsonify({
        "cameras": out,
        "detector": detector.status(),
        "storage": {
            "used": st["used"], "files": st["files"],
            "quota": QUOTA, "quota_gb": QUOTA_GB,
            "total_quota": QUOTA * max(1, len(st.get("per", {}))),
            "per_camera": st.get("per", {}),
            "dir": str(REC), "free": du.free,
        },
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": time.strftime("%Z"),
    })


@app.route("/api/cameras", methods=["POST"])
def add_camera():
    d = request.get_json(force=True, silent=True) or {}
    try:
        devid = int(d.get("devid"))
    except (TypeError, ValueError):
        return jsonify({"error": "host and device ID are required"}), 400
    host = (d.get("host") or "").strip()
    if not host:
        return jsonify({"error": "host is required"}), 400

    saved = recall(devid)
    with _lock:
        dup = next((c for c in _cams.values() if int(c["devid"]) == devid), None)
    if dup:
        return jsonify({"error": f"this device is already added as \"{dup['name']}\""}), 409

    password = d.get("password")
    if password is None or password == "":
        password = saved.get("password")
    if not password:
        return jsonify({"error": "password required: no saved credentials for this device"}), 400
    user = (d.get("user") or saved.get("user") or "admin").strip()
    quality = int(d.get("quality", saved.get("quality", 1)))

    cam = {
        "id": saved.get("id") or uuid.uuid4().hex[:12],
        "name": (d.get("name") or "").strip() or saved.get("name") or "camera",
        "host": host,
        "devid": devid,
        "user": user,
        "password": password,
        "quality": quality,
        "flip": bool(d.get("flip", saved.get("flip", False))),
    }
    try:
        c = V380(cam["host"], cam["devid"], cam["user"], cam["password"], cam["quality"])
        version = c.login()
    except Exception as e:
        return jsonify({"error": f"login failed: {e}"}), 400
    cam["version"] = version
    cam["remember"] = bool(d.get("save", True))
    with _lock:
        _cams[cam["id"]] = cam
        save_config()
    if cam["remember"]:
        remember(cam)
    start_worker(cam)
    detector.start(cam)
    return jsonify(public_cam(cam))


# Fields the recorder pipeline is built from: changing any of them means the
# worker has to be restarted to connect again.
STREAM_KEYS = ("host", "user", "devid", "quality", "password")


@app.route("/api/cameras/<cid>", methods=["PATCH"])
def edit_camera(cid):
    cam = get_cam(cid)
    d = request.get_json(force=True, silent=True) or {}
    before = {k: cam.get(k) for k in STREAM_KEYS}
    for k in ("name", "host", "user"):
        if k in d:
            cam[k] = str(d[k]).strip()
    if "devid" in d:
        cam["devid"] = int(d["devid"])
    if "quality" in d:
        cam["quality"] = int(d["quality"])
    if d.get("password"):
        cam["password"] = str(d["password"])
    if "detect_confirm" in d:
        cam["detect_confirm"] = {k: float(v) for k, v in d["detect_confirm"].items()}
    if "flip" in d:
        cam["flip"] = bool(d["flip"])
    save_config()
    if cam.get("remember", True):
        remember(cam)
    # Only a change that affects the camera connection needs the recorder
    # restarted; restarting it interrupts the live stream and rolls the
    # recording over, so settings such as "flip" must not trigger it.
    if any(cam.get(k) != before[k] for k in STREAM_KEYS):
        start_worker(cam)
    detector.start(cam)
    return jsonify(public_cam(cam))


@app.route("/api/cameras/<cid>", methods=["DELETE"])
def delete_camera(cid):
    get_cam(cid)
    stop_worker(cid)
    detector.stop(cid)
    with _lock:
        _cams.pop(cid, None)
        save_config()
    if request.args.get("purge") in ("1", "true", "yes"):
        for d in (REC / cid, HLS / cid):
            shutil.rmtree(d, ignore_errors=True)
        detector.purge(cid)
    _scan["t"] = 0.0
    return jsonify({"ok": True})


@app.route("/api/saved")
def saved_list():
    return jsonify(sorted(public_saved(), key=lambda x: x.get("name", "")))


@app.route("/api/saved/<int:devid>", methods=["DELETE"])
def saved_forget(devid):
    with _lock:
        _saved.pop(str(devid), None)
        save_saved()
    return jsonify({"ok": True})


@app.route("/api/discover")
def discover():
    found = {}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", 10009))
        except OSError:
            s.bind(("0.0.0.0", 0))
        s.settimeout(0.5)
        for dst in ("255.255.255.255", "192.168.0.255"):
            for _ in range(2):
                try:
                    s.sendto(b"NVDEVSEARCH^100", (dst, 10008))
                except OSError:
                    pass
        end = time.time() + 2.0
        while time.time() < end:
            try:
                data, _ = s.recvfrom(2048)
            except socket.timeout:
                continue
            parts = data.decode("ascii", "replace").split("^")
            if len(parts) > 12 and parts[0] == "NVDEVRESULT":
                found[parts[2]] = {"mac": parts[2], "ip": parts[3], "devid": parts[12]}
    finally:
        s.close()
    return jsonify(sorted(found.values(), key=lambda x: x["ip"]))


@app.route("/api/cameras/<cid>/ptz", methods=["POST"])
def ptz(cid):
    cam = get_cam(cid)
    d = request.get_json(force=True, silent=True) or {}
    direction = d.get("direction", "stop")
    if direction not in ("left", "right", "up", "down", "stop"):
        return jsonify({"error": "bad direction"}), 400
    ms = max(0, min(3000, int(d.get("ms", 500))))
    c = open_cam(cam)
    try:
        c.ptz_hold(direction, ms)
    finally:
        c.close()
    return jsonify({"ok": True, "direction": direction, "ms": ms})


@app.route("/api/cameras/<cid>/light", methods=["POST"])
def light(cid):
    cam = get_cam(cid)
    mode = (request.get_json(force=True, silent=True) or {}).get("mode", "on")
    if mode not in ("on", "off", "auto"):
        return jsonify({"error": "bad mode"}), 400
    c = open_cam(cam)
    try:
        c.set_light(mode)
        time.sleep(0.3)
    finally:
        c.close()
    return jsonify({"ok": True, "mode": mode})


@app.route("/api/cameras/<cid>/night", methods=["POST"])
def night(cid):
    cam = get_cam(cid)
    mode = (request.get_json(force=True, silent=True) or {}).get("mode", "auto")
    if mode not in ("on", "off", "auto"):
        return jsonify({"error": "bad mode"}), 400
    c = open_cam(cam)
    try:
        c.set_night(mode)
        time.sleep(0.3)
    finally:
        c.close()
    return jsonify({"ok": True, "mode": mode})


@app.route("/api/cameras/<cid>/mic", methods=["POST"])
def mic(cid):
    cam = get_cam(cid)
    on = bool((request.get_json(force=True, silent=True) or {}).get("on", True))
    c = open_cam(cam, audio=on)
    try:
        c.set_microphone(on)
        time.sleep(0.4)
    finally:
        c.close()
    return jsonify({"ok": True, "on": on})


@app.route("/api/cameras/<cid>/sync_time", methods=["POST"])
def sync_time(cid):
    cam = get_cam(cid)
    try:
        c = V380(str(cam["host"]), int(cam["devid"]),
                 str(cam.get("user") or "admin"), str(cam["password"]),
                 int(cam.get("quality", 1)))
        c.login()
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    return jsonify({"ok": True, "server_time": time.strftime("%Y-%m-%d %H:%M:%S")})


def newest_segment(slug):
    cands = list((REC / slug).glob("*.ts")) + list((HLS / slug).glob("*.ts"))
    cands = [p for p in cands if p.is_file()]
    if not cands:
        return None
    return max(cands, key=lambda p: p.stat().st_mtime)


@app.route("/api/cameras/<cid>/snapshot.jpg")
def snapshot(cid):
    cam = get_cam(cid)
    f = newest_segment(cid)
    if not f:
        abort(404)
    # A single frame is cheap to re-encode, so an upside-down camera is turned
    # the right way up here rather than only in the browser.
    vf = ["-vf", "hflip,vflip"] if cam.get("flip") else []
    for extra in (["-sseof", "-0.5"], []):
        p = subprocess.run(
            ["ffmpeg", "-v", "error", *extra, "-i", str(f), "-frames:v", "1",
             *vf, "-f", "image2", "-vcodec", "mjpeg", "pipe:1"],
            capture_output=True, timeout=15)
        if p.returncode == 0 and p.stdout:
            return Response(p.stdout, mimetype="image/jpeg",
                            headers={"Cache-Control": "no-store"})
    abort(404)


def segment_start(path):
    try:
        return time.mktime(time.strptime(path.stem, "%Y%m%d-%H%M%S"))
    except ValueError:
        return path.stat().st_mtime


def list_segments(cid):
    d = REC / cid
    segs = []
    if d.is_dir():
        for p in d.glob("*.ts"):
            try:
                st = p.stat()
            except OSError:
                continue
            segs.append({"path": p, "name": p.name, "size": st.st_size,
                         "mtime": st.st_mtime, "start": segment_start(p)})
    segs.sort(key=lambda x: x["start"])
    now = time.time()
    for i, sg in enumerate(segs):
        if i + 1 < len(segs):
            sg["end"] = min(segs[i + 1]["start"], sg["start"] + SEGMENT)
        else:
            sg["end"] = min(now, sg["start"] + SEGMENT)
    return segs


@app.route("/api/cameras/<cid>/recordings")
def recordings(cid):
    get_cam(cid)
    start = float(request.args.get("start", 0) or 0)
    end = float(request.args.get("end", 0) or 0)
    items = []
    for sg in list_segments(cid):
        if start and sg["end"] <= start:
            continue
        if end and sg["start"] >= end:
            continue
        items.append({"name": sg["name"], "size": sg["size"], "mtime": sg["mtime"],
                      "start_ts": sg["start"], "end_ts": sg["end"]})
    items.sort(key=lambda x: x["start_ts"], reverse=True)
    return jsonify(items)


def _merged_mp4(cid, start, end, download=False):
    if not start or end <= start:
        return jsonify({"error": "start required and end must be after start"}), 400
    end = min(end, start + 6 * 3600)
    chosen = [sg for sg in list_segments(cid) if sg["start"] < end and sg["end"] > start]
    if not chosen:
        return jsonify({"error": "no footage in that range"}), 404
    offset = max(0.0, start - chosen[0]["start"])
    dur = max(0.5, end - start)
    tmpdir = DATA / "tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    fd, listpath = tempfile.mkstemp(suffix=".txt", dir=str(tmpdir))
    with os.fdopen(fd, "w") as f:
        for sg in chosen:
            f.write(f"file '{sg['path']}'\n")

    def gen():
        p = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-f", "concat", "-safe", "0", "-i", listpath,
             "-ss", f"{offset:.3f}", "-t", f"{dur:.3f}", "-c", "copy",
             "-movflags", "frag_keyframe+empty_moov+default_base_moof",
             "-f", "mp4", "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            assert p.stdout is not None
            while True:
                chunk = p.stdout.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            if p.poll() is None:
                p.kill()
            try:
                os.unlink(listpath)
            except OSError:
                pass

    headers = {}
    if download:
        with _lock:
            cname = (_cams.get(cid) or {}).get("name", cid)
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in cname)
        fname = f"{safe}_{time.strftime('%Y%m%d-%H%M%S', time.localtime(start))}_{int(dur)}s.mp4"
        headers["Content-Disposition"] = f'attachment; filename="{fname}"'
    return Response(gen(), mimetype="video/mp4", headers=headers)


@app.route("/api/cameras/<cid>/play")
def merged_play(cid):
    get_cam(cid)
    start = float(request.args.get("start", 0) or 0)
    end = float(request.args.get("end", 0) or 0) or time.time()
    return _merged_mp4(cid, start, end)


@app.route("/api/cameras/<cid>/clip.mp4")
def clip_download(cid):
    get_cam(cid)
    start = float(request.args.get("start", 0) or 0)
    end = float(request.args.get("end", 0) or 0) or time.time()
    return _merged_mp4(cid, start, end, download=True)


# ------------------------------------------------------------ vod / hls ---
def _gzip_ok(body, mimetype, cache):
    headers = {"Cache-Control": cache}
    if "gzip" in (request.headers.get("Accept-Encoding") or "") and len(body) > 2048:
        body = gzip.compress(body.encode(), 5)
        headers["Content-Encoding"] = "gzip"
        headers["Vary"] = "Accept-Encoding"
    return Response(body, mimetype=mimetype, headers=headers)


def _rate(sg, nxt, info):
    """Wall seconds per media second for one recording file.

    Files written with camera timestamps run at 1.0. Older files were
    stamped at a fixed 20 fps although the camera sends 15 fps at night, so
    their media time is shorter than the wall time they cover; stretch them
    to the next file's start when the ratio looks like that (not a stall).
    """
    if not info.get("fixed_rate") or nxt is None:
        return 1.0
    r = (nxt["start"] - sg["start"]) / max(1.0, info["duration"])
    return r if 1.02 < r < 1.6 else 1.0


def _pdt(ts):
    tz = time.strftime("%z", time.localtime(ts))
    ms = int(round((ts % 1) * 1000)) % 1000
    return (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(int(ts)))
            + f".{ms:03d}{tz[:3]}:{tz[3:]}")


@app.route("/api/cameras/<cid>/vod.m3u8")
def vod_playlist(cid):
    """HLS playlist of recorded footage from `start` for `hours` (max 6).

    Every chunk carries EXT-X-PROGRAM-DATE-TIME so the player can map its
    position to wall-clock time exactly, and EXT-X-DISCONTINUITY separates
    files (each restarts its timestamps) and stalls inside a file. The file
    still being written is included up to its last complete chunk; the
    playlist always ends with EXT-X-ENDLIST and the page asks for a fresh
    one when it plays to the end.
    """
    get_cam(cid)
    start = float(request.args.get("start", 0) or 0) or (time.time() - 3600)
    hours = max(0.1, min(6.0, float(request.args.get("hours", 2) or 2)))
    end = start + hours * 3600
    allsegs = list_segments(cid)
    idx = [i for i, sg in enumerate(allsegs) if sg["end"] > start and sg["start"] < end]
    lines = []
    maxdur = 1.0
    first = True
    for i in idx:
        sg = allsegs[i]
        nxt = allsegs[i + 1] if i + 1 < len(allsegs) else None
        info = INDEX.get(cid, sg["name"])
        if not info:
            continue
        ch = recindex.chunks(info, final=info.get("final", True))
        if not ch:
            continue
        rate = _rate(sg, nxt, info)
        for k, (t, dur, _a, _b, gap) in enumerate(ch):
            if not first and (k == 0 or gap):
                lines.append("#EXT-X-DISCONTINUITY")
            first = False
            lines.append(f"#EXT-X-PROGRAM-DATE-TIME:{_pdt(sg['start'] + t * rate)}")
            lines.append(f"#EXTINF:{dur:.3f},")
            lines.append(f"vod/{sg['name']}/{k}.ts")
            maxdur = max(maxdur, dur)
    if first:
        return jsonify({"error": "no footage in that range"}), 404
    head = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{int(math.ceil(maxdur))}",
            "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
    body = "\n".join(head + lines + ["#EXT-X-ENDLIST", ""])
    return _gzip_ok(body, "application/vnd.apple.mpegurl", "no-store")


@app.route("/api/cameras/<cid>/vod/<name>/<int:idx>.ts")
def vod_chunk(cid, name, idx):
    get_cam(cid)
    if "/" in name or not name.endswith(".ts"):
        abort(404)
    info = INDEX.get(cid, name)
    if not info:
        abort(404)
    ch = recindex.chunks(info, final=info.get("final", True))
    if idx < 0 or idx >= len(ch):
        abort(404)
    _t, _d, a, b, _g = ch[idx]
    try:
        with open(REC / cid / name, "rb") as f:
            head = f.read(info["header"])
            f.seek(a)
            body = f.read(b - a)
    except OSError:
        abort(404)
    cache = "public, max-age=86400" if info.get("final", True) else "no-store"
    return Response(head + body, mimetype="video/mp2t", headers={"Cache-Control": cache})


@app.route("/api/cameras/<cid>/timeline")
def timeline(cid):
    """Recorded spans and detection events between start and end (max 8 days).

    Spans come from the keyframe index where a file is indexed (so stalls
    inside a file show as holes) and from file names otherwise.
    """
    get_cam(cid)
    now = time.time()
    start = float(request.args.get("start", 0) or 0) or (now - 86400)
    end = float(request.args.get("end", 0) or 0) or now
    end = min(end, start + 8 * 86400)
    allsegs = list_segments(cid)
    idx = [i for i, sg in enumerate(allsegs) if sg["end"] > start and sg["start"] < end]
    known = INDEX.cached(cid, [allsegs[i]["name"] for i in idx])
    raw = []
    for i in idx:
        sg = allsegs[i]
        info = known.get(sg["name"])
        if info:
            nxt = allsegs[i + 1] if i + 1 < len(allsegs) else None
            rate = _rate(sg, nxt, info)
            raw += [[sg["start"] + a * rate, sg["start"] + b * rate] for a, b in info["runs"]]
        else:
            raw.append([sg["start"], sg["end"]])
    spans = []
    for s_, e_ in raw:
        if spans and s_ - spans[-1][1] < 10.0:
            spans[-1][1] = max(spans[-1][1], e_)
        else:
            spans.append([s_, e_])
    events = detector.events_between(cid, start, end)
    return jsonify({"start": start, "end": end, "now": now,
                    "spans": [[round(a, 2), round(b, 2)] for a, b in spans],
                    "events": events})


def wav_bytes(pcm, rate=8000):
    b = io.BytesIO()
    w = wave.open(b, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)
    w.writeframes(pcm)
    w.close()
    return b.getvalue()


@app.route("/api/cameras/<cid>/audio.wav")
def audio(cid):
    cam = get_cam(cid)
    seconds = max(1, min(30, int(request.args.get("seconds", 8))))
    c = V380(str(cam["host"]), int(cam["devid"]),
             str(cam.get("user") or "admin"), str(cam["password"]),
             int(cam.get("quality", 1)), with_audio=True)
    pcm = bytearray()
    codec = None
    try:
        c.login()
        c.open_stream()
        end = time.time() + seconds
        for kind, data in c.frames():
            if kind == "audio":
                codec = c.last_audio_codec
                if codec == 26:
                    pcm += decode_alaw(data)
                elif codec == 22:
                    pcm += decode_ima(data)
            if time.time() > end:
                break
    finally:
        c.close()
    if not pcm:
        return jsonify({"error": f"no decodable audio (codec {codec})"}), 502
    return Response(wav_bytes(bytes(pcm)), mimetype="audio/wav",
                    headers={"Content-Disposition": 'inline; filename="mic.wav"'})


@app.route("/api/cameras/<cid>/notifications")
def camera_notifications(cid):
    """Newest first. Page backwards with before_id=<smallest id seen>.

    Optional filters: type=cat|human, unread=1.
    """
    get_cam(cid)
    limit = max(1, min(200, int(request.args.get("limit", 50))))
    before = request.args.get("before_id")
    typ = request.args.get("type") or None
    if typ not in (None, "cat", "human"):
        return jsonify({"error": "type must be cat or human"}), 400
    unread = request.args.get("unread") in ("1", "true", "yes")
    return jsonify(detector.list_notifications(cid, limit, before_id=before,
                                               typ=typ, unread=unread))


@app.route("/api/cameras/<cid>/notifications/stats")
def camera_notification_stats(cid):
    get_cam(cid)
    return jsonify(detector.notification_stats(cid))


@app.route("/api/cameras/<cid>/notifications/read_all", methods=["POST"])
def camera_notifications_read_all(cid):
    get_cam(cid)
    return jsonify({"ok": True, "updated": detector.mark_all_read(cid)})


@app.route("/api/notifications/<int:nid>/feedback", methods=["POST"])
def notification_feedback(nid):
    """Record whether a detection was right. label: "false", "true" or null.

    Feedback is kept for retraining; "false" also marks the row read.
    """
    label = (request.get_json(force=True, silent=True) or {}).get("label")
    if label not in (None, "false", "true"):
        return jsonify({"error": "label must be \"false\", \"true\" or null"}), 400
    if not detector.set_feedback(nid, label):
        abort(404)
    return jsonify({"ok": True, "id": nid, "feedback": label})


@app.route("/api/notifications/<int:nid>/frame.jpg")
def notification_frame(nid):
    p = detector.frame_path(nid)
    if not p or not p.exists():
        abort(404)
    return send_file(p, mimetype="image/jpeg", max_age=86400)


@app.route("/api/notifications")
def all_notifications():
    limit = min(200, int(request.args.get("limit", 100)))
    after = int(request.args.get("after_id", 0) or 0)
    rows = detector.list_notifications(None, limit, after_id=after)
    with _lock:
        names = {c["id"]: c["name"] for c in _cams.values()}
    for r in rows:
        r["camera_name"] = names.get(r["camera_id"], r["camera_id"])
    return jsonify(rows)


@app.route("/api/notifications/<int:nid>/read", methods=["POST"])
def notification_read(nid):
    detector.mark_read(nid)
    return jsonify({"ok": True})


@app.route("/api/notifications/<int:nid>/thumb.jpg")
def notification_thumb(nid):
    p = detector.thumb_path(nid)
    if not p or not p.exists():
        abort(404)
    return send_file(p, mimetype="image/jpeg", max_age=86400)


@app.route("/api/detector/test", methods=["POST"])
def detector_test():
    f = request.files.get("image")
    if not f:
        return jsonify({"error": "image file required"}), 400
    try:
        from PIL import Image
        img = Image.open(f.stream)
        probs = detector.predict_image(img)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    if probs is None:
        return jsonify({"error": "model not loaded"}), 503
    st = detector.status()
    return jsonify({"probs": probs, "thresholds": st.get("thresholds"),
                    "confirm": st.get("confirm")})


@app.route("/api/detector")
def detector_status():
    return jsonify(detector.status())


@app.route("/api/health")
def health():
    return jsonify({"ok": True})


def shutdown(*_):
    # Signal every camera first and then wait, so all recordings close within
    # Docker's stop timeout instead of one camera after another.
    with _lock:
        ws = list(_workers.values())
        _workers.clear()
    for w in ws:
        try:
            w.stop(wait=False)
        except Exception:
            pass
    for w in ws:
        w.join(timeout=8)
    raise SystemExit(0)


signal.signal(signal.SIGTERM, shutdown)
atexit.register(lambda: [stop_worker(c) for c in list(_workers)])

load_config()
load_saved()
detector.init_db()
detector.load_model()
detector.finalize_stale()
for _c in list(_cams.values()):
    if WORKERS:
        if _c.get("remember", True) and str(_c["devid"]) not in _saved:
            remember(_c)
        start_worker(_c)
    detector.start(_c)
if WORKERS:
    threading.Thread(target=pruner, daemon=True).start()
threading.Thread(target=detector.supervisor, daemon=True).start()
threading.Thread(target=INDEX.run_forever, daemon=True).start()


def clock_sync_loop():
    while True:
        time.sleep(1800)
        with _lock:
            cams = list(_cams.values())
        for c in cams:
            try:
                x = V380(str(c["host"]), int(c["devid"]),
                         str(c.get("user") or "admin"), str(c["password"]),
                         int(c.get("quality", 1)))
                x.login()
            except Exception as e:
                print("clock sync failed:", c.get("name"), e, file=sys.stderr)


if WORKERS:
    threading.Thread(target=clock_sync_loop, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8099, threaded=True)
