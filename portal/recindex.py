"""Keyframe index of recorded MPEG-TS segments, used for seekable HLS playback.

Every recording is a five-minute MPEG-TS file written by ffmpeg with stream
copy. ffmpeg marks each keyframe packet with the MPEG-TS random-access flag,
and the camera sends a keyframe every two seconds. Scanning a file once for
those packets (a few milliseconds with numpy) gives the byte offset and the
timestamp of every keyframe. A playback chunk is then simply the file's
PSI header (SDT, PAT and PMT packets, a few hundred bytes) followed by the
bytes from one keyframe to a later one. No decoding or re-encoding happens,
so serving recorded video costs almost nothing on the server, and the
browser can fetch small pieces (about 180 KB per six seconds), which works
well on slow links.

Finished files never change, so their index is stored in SQLite. The file
that is still being written is rescanned on demand.
"""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

TS = 188
CHUNK_KEYFRAMES = 3          # 3 GOPs of 2 s = 6 s per HLS chunk
FINISHED_AFTER = 20.0        # seconds without writes before a file is final
GAP = 1.0                    # media gap (s) treated as a stall
INDEX_VERSION = 3              # 3: a file cut mid-write ends before its partial last frame


def _pts(pkt):
    off = 4
    if pkt[3] & 0x20:
        off += 1 + int(pkt[4])
    h = pkt[off:off + 14]
    if len(h) < 14 or h[0] != 0 or h[1] != 0 or h[2] != 1 or not (h[7] & 0x80):
        return None
    q = h[9:14].astype(np.int64)
    return float((((q[0] >> 1) & 7) << 30) | (q[1] << 22) | ((q[2] >> 1) << 15)
                 | (q[3] << 7) | (q[4] >> 1)) / 90000.0


def scan(path):
    """Index one .ts file.

    Returns {'size', 'header', 'duration', 'fixed_rate', 'kf', 'runs'} where
    kf is [[byte_pos, t, prev_end], ...]: t is the keyframe time and prev_end
    the end of the media just before it (both in seconds from the file
    start), so a stall shows up as t - prev_end > GAP. runs are the
    continuous [start, end] stretches. fixed_rate marks files written before
    the recorder used camera timestamps (every timestamp a multiple of
    50 ms); their timing is stretched to the wall clock when played.
    """
    with open(path, "rb") as f:
        data = f.read()
        try:
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except (AttributeError, OSError):
            pass
    n = len(data) // TS
    if n < 4:
        return None
    # A file that does not end on a whole packet was cut while being written
    # (the recorder was killed); its last frame is then incomplete.
    cut = len(data) % TS != 0
    a = np.frombuffer(data[:n * TS], np.uint8).reshape(n, TS)
    good = a[:, 0] == 0x47
    if not good.all():
        cut = True
        # cut at the first broken packet (partially written tail)
        n = int(np.argmin(good))
        a = a[:n]
        if n < 4:
            return None
    pid = ((a[:, 1].astype(np.int32) & 0x1F) << 8) | a[:, 2]
    pusi = (a[:, 1] & 0x40) > 0
    has_af = (a[:, 3] & 0x20) > 0
    rai = has_af & (a[:, 4] > 0) & ((a[:, 5] & 0x40) > 0)
    vals, cnt = np.unique(pid[pusi], return_counts=True)
    if not len(vals):
        return None
    vpid = int(vals[np.argmax(cnt)])
    if cut:
        # End the file before the last, partly written frame: a browser that
        # is handed a truncated keyframe stops playback with a decode error.
        vs = np.nonzero(pusi & (pid == vpid))[0]
        if len(vs) > 1:
            n = int(vs[-1])
            a, pid, pusi, has_af, rai = a[:n], pid[:n], pusi[:n], has_af[:n], rai[:n]
    kidx = np.nonzero(pusi & rai & (pid == vpid))[0]
    if not len(kidx):
        return None
    starts = np.nonzero(pusi & (pid == vpid))[0]
    kf = []
    t0 = None
    fixed = True
    prev_idx = np.searchsorted(starts, kidx) - 1
    for i, pi in zip(kidx, prev_idx):
        t = _pts(a[i])
        if t is None:
            continue
        if fixed and abs(t * 20 - round(t * 20)) > 1e-3:
            fixed = False
        if t0 is None:
            t0 = t
            kf.append([int(i) * TS, 0.0, None])
            continue
        pe = _pts(a[starts[pi]]) if pi >= 0 else None
        prev_end = round(pe - t0 + 0.05, 3) if pe is not None else None
        kf.append([int(i) * TS, round(t - t0, 3), prev_end])
    if not kf:
        return None
    last = None
    for i in starts[::-1][:8]:
        last = _pts(a[i])
        if last is not None:
            break
    dur = (last - t0 + 0.05) if last is not None else (kf[-1][1] + 2.0)
    runs = [[0.0, None]]
    for pos, t, pe in kf[1:]:
        if pe is not None and t - pe > GAP:
            runs[-1][1] = pe
            runs.append([t, None])
    runs[-1][1] = round(max(dur, runs[-1][0] + 0.05), 3)
    return {"v": INDEX_VERSION, "size": n * TS, "header": int(kidx[0]) * TS,
            "duration": round(max(dur, 0.1), 3), "fixed_rate": fixed, "kf": kf, "runs": runs}


def _gap_before(kf, j):
    pe = kf[j][2]
    return pe is not None and kf[j][1] - pe > GAP


def chunks(info, final=True):
    """Split an index into HLS chunks.

    Returns (t_rel, dur, byte_start, byte_end, gap_before) tuples. A chunk
    never spans a stall: it ends at the last frame before the stall and the
    next chunk is flagged so the playlist can mark a discontinuity.
    """
    kf = info["kf"]
    n = len(kf)
    out = []
    i = 0
    while i < n:
        j = i + 1
        while j < n and j - i < CHUNK_KEYFRAMES and not _gap_before(kf, j):
            j += 1
        gap = i > 0 and _gap_before(kf, i)
        if j < n:
            end = kf[j][2] if _gap_before(kf, j) else kf[j][1]
            out.append((kf[i][1], max(0.05, end - kf[i][1]), kf[i][0], kf[j][0], gap))
        elif final:
            out.append((kf[i][1], max(0.1, info["duration"] - kf[i][1]), kf[i][0], info["size"], gap))
        i = j
    return out


class RecIndex:
    def __init__(self, db_path, rec_dir):
        self.db_path = Path(db_path)
        self.rec = Path(rec_dir)
        self._mem = {}
        self._lock = threading.Lock()
        with self._db() as c:
            c.execute("CREATE TABLE IF NOT EXISTS segidx(cam TEXT, name TEXT, mtime REAL,"
                      " info TEXT, PRIMARY KEY(cam, name))")

    def _db(self):
        c = sqlite3.connect(self.db_path, timeout=10)
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def is_final(self, path, st=None):
        st = st or path.stat()
        return time.time() - st.st_mtime > FINISHED_AFTER

    def get(self, cam, name):
        """Index for one file; cached when the file is finished."""
        p = self.rec / cam / name
        try:
            st = p.stat()
        except OSError:
            return None
        key = (cam, name)
        with self._lock:
            hit = self._mem.get(key)
        if hit and hit[0] == st.st_mtime:
            return hit[1]
        final = self.is_final(p, st)
        if final:
            with self._db() as c:
                r = c.execute("SELECT mtime, info FROM segidx WHERE cam=? AND name=?",
                              (cam, name)).fetchone()
            if r and r[0] == st.st_mtime:
                info = json.loads(r[1])
                if info.get("v") == INDEX_VERSION:
                    self._remember(key, st.st_mtime, info)
                    return info
        info = scan(p)
        if info is None:
            return None
        info["final"] = final
        if final:
            with self._db() as c:
                c.execute("INSERT OR REPLACE INTO segidx(cam, name, mtime, info) VALUES(?,?,?,?)",
                          (cam, name, st.st_mtime, json.dumps(info, separators=(",", ":"))))
            self._remember(key, st.st_mtime, info)
        return info

    def _remember(self, key, mtime, info):
        with self._lock:
            if len(self._mem) > 600:
                self._mem.clear()
            self._mem[key] = (mtime, info)

    def cached(self, cam, names):
        """{name: {duration, runs, fixed_rate}} for already indexed files,
        without scanning anything."""
        if not names:
            return {}
        out = {}
        with self._db() as c:
            for i in range(0, len(names), 500):
                part = names[i:i + 500]
                q = ",".join("?" * len(part))
                for name, info in c.execute(
                        f"SELECT name, info FROM segidx WHERE cam=? AND name IN ({q})",
                        (cam, *part)):
                    try:
                        d = json.loads(info)
                        if d.get("v") == INDEX_VERSION:
                            out[name] = {k: d[k] for k in ("duration", "runs", "fixed_rate")}
                    except (ValueError, KeyError):
                        pass
        return out

    def run_forever(self, pause=0.2):
        """Background indexer: newest files first, then backfill, then prune."""
        while True:
            try:
                done = 0
                for d in sorted(self.rec.iterdir()) if self.rec.is_dir() else []:
                    if not d.is_dir():
                        continue
                    names = sorted(p.name for p in d.glob("*.ts"))
                    with self._db() as c:
                        have = {r[0] for r in c.execute(
                            "SELECT name FROM segidx WHERE cam=? AND info LIKE ?",
                            (d.name, f'{{"v":{INDEX_VERSION},%'))}
                        gone = have - set(names)
                        for g in gone:
                            c.execute("DELETE FROM segidx WHERE cam=? AND name=?", (d.name, g))
                    for name in reversed(names):
                        if name in have:
                            continue
                        p = d / name
                        try:
                            if not self.is_final(p):
                                continue
                        except OSError:
                            continue
                        self.get(d.name, name)
                        done += 1
                        time.sleep(pause)
                time.sleep(60 if not done else 5)
            except Exception as e:  # keep the thread alive
                print("recindex:", e, flush=True)
                time.sleep(60)
