#!/usr/bin/env python3
"""V380 native-LAN client (firmware v31).

Logs in on TCP 8800, negotiates the live stream, reassembles fragments,
decrypts the media and writes H.264 Annex-B to stdout or a file.

Low latency: video frames pass through a small bounded queue, so if the
consumer is slower than the camera the oldest queued frames are dropped
instead of building an ever-growing delay. Use --max-queue 0 to disable
dropping (for recording).

Also exposes the live-session controls: PTZ, white light, night vision,
and audio (microphone) toggling.
"""
import argparse, collections, os, random, socket, string, struct, sys
import threading, time
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

APP_KEY = b"macrovideo+*#!^@"
MAGIC_1 = 0x618123462C14795C
MAGIC_2 = 0x82800DF0
CMD_LOGIN, CMD_STREAM_LOGIN, CMD_STREAM_START = 1167, 301, 303
CMD_FRAME = 0x7F

# live-session control commands (16-byte packets on the stream socket)
CMD_PTZ = 170
CMD_LIGHT = 196
CMD_NIGHT = 197
CMD_KEEPALIVE = 8449

LIGHT_ACTIONS = {"on": 1001, "off": 1002, "auto": 1003}
PTZ_ACTIONS = {
    "stop": (0, 0), "left": (1001, 0), "right": (1002, 0),
    "up": (0, 1003), "down": (0, 1004),
}


def _aes(key, decrypt=False):
    c = Cipher(algorithms.AES(key), modes.ECB())
    return c.decryptor() if decrypt else c.encryptor()


def aes_enc(d, k):
    c = _aes(k)
    return c.update(d) + c.finalize()


def aes_dec(d, k):
    c = _aes(k, True)
    return c.update(d) + c.finalize()


def make_envelope(pwd: bytes) -> bytes:
    rk = "".join(random.choice(string.ascii_letters + string.digits) for _ in range(16)).encode()
    pad = 16 - len(pwd) % 16
    padded = pwd + bytes([pad]) * pad
    return rk + aes_enc(aes_enc(padded, APP_KEY), rk)


def recvn(sock, n, timeout=6.0):
    sock.settimeout(timeout)
    buf = b""
    while len(buf) < n:
        d = sock.recv(n - len(buf))
        if not d:
            break
        buf += d
    return buf


def decrypt_video(body: bytes, key: bytes) -> bytes:
    """Per 80-byte unit the first 64 bytes are AES-ECB encrypted; the rest
    (including any partial tail) is plaintext."""
    d = bytearray(body)
    off = 0
    while off + 64 <= len(d):
        d[off:off + 64] = aes_dec(bytes(d[off:off + 64]), key)
        off += 80
    return bytes(d)


def decrypt_audio(body: bytes, key: bytes) -> bytes:
    d = bytearray(body)
    n = len(d) // 16 * 16
    if n:
        d[:n] = aes_dec(bytes(d[:n]), key)
    return bytes(d)


class V380:
    def __init__(self, host, devid, user, password, quality=1, with_audio=False, debug=False):
        self.host, self.devid = host, devid
        self.user, self.password = user.encode(), password.encode()
        self.quality = quality
        self.audio_flag = 4097 if with_audio else 4096
        self.debug = debug
        self.sock = None
        self.key = None
        self.ticket = None
        self.version = None
        self.width = self.height = 0
        self.last_audio_codec = None
        self.last_video_ms = None   # camera capture time of the last video frame
        self._alive = False

    def log(self, *a):
        if self.debug:
            print("[v380]", *a, file=sys.stderr, flush=True)

    def login(self):
        s = socket.create_connection((self.host, 8800), timeout=8)
        buf = bytearray(512)
        struct.pack_into("<II", buf, 0, CMD_LOGIN, 120)
        buf[8] = 31
        struct.pack_into("<I", buf, 9, 10)
        struct.pack_into("<I", buf, 13, self.devid)
        ts = time.strftime("%Y-%m-%d %H:%M:%S").encode()
        buf[17:17 + len(ts)] = ts
        buf[49:49 + len(self.user)] = self.user
        env = make_envelope(self.password)
        buf[81:81 + min(64, len(env))] = env[:64]
        s.sendall(bytes(buf))
        r = recvn(s, 256)
        s.close()
        if len(r) < 21 or struct.unpack_from("<I", r, 0)[0] != 1168:
            raise RuntimeError("unexpected login reply")
        result = struct.unpack_from("<i", r, 4)[0]
        names = {1011: "invalid username", 1012: "invalid password", 1018: "invalid device id"}
        if result != 1001:
            raise RuntimeError(names.get(result, f"login error {result}"))
        self.ticket = struct.unpack_from("<I", r, 13)[0]
        self.version = r[12]
        if self.version > 30:
            self.key = struct.pack("<I", self.ticket) + struct.pack("<Q", MAGIC_1) + struct.pack("<I", MAGIC_2)
        self.log(f"login ok version={self.version} ticket={self.ticket}")
        return self.version

    def open_stream(self, start=True):
        s = socket.create_connection((self.host, 8800), timeout=8)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        req = bytearray(256)
        struct.pack_into("<II", req, 0, CMD_STREAM_LOGIN, self.devid)
        struct.pack_into("<H", req, 12, 20)
        struct.pack_into("<I", req, 14, self.ticket)
        struct.pack_into("<I", req, 22, self.audio_flag)
        struct.pack_into("<I", req, 26, self.quality)
        req[30:33] = b"\x01\x01\x01"
        s.sendall(bytes(req))
        r = recvn(s, 32)
        if len(r) < 8 or struct.unpack_from("<I", r, 0)[0] != 401:
            raise RuntimeError("stream login rejected")
        self.width, self.height = struct.unpack_from("<II", r, 10)
        self.log(f"stream {self.width}x{self.height}")

        if start:
            pkt = bytearray(256)
            struct.pack_into("<I", pkt, 0, CMD_STREAM_START)
            struct.pack_into("<I", pkt, 4, struct.unpack_from("<I", r, 4)[0])
            s.sendall(bytes(pkt))
        self.sock = s
        self._alive = True
        threading.Thread(target=self._keepalive, daemon=True).start()

    def send(self, packet: bytes):
        if self.sock is None:
            raise RuntimeError("stream not open")
        self.sock.sendall(packet)

    def _keepalive(self):
        pkt = struct.pack("<IIII", CMD_KEEPALIVE, 0, self.audio_flag, 0)
        sock = self.sock
        if sock is None:
            return
        while self._alive:
            time.sleep(5)
            try:
                sock.sendall(pkt)
            except OSError:
                return

    # -- controls ---------------------------------------------------------
    def ptz(self, direction, step=1, channel=0):
        pan, tilt = PTZ_ACTIONS[direction]
        self.send(struct.pack("<IHHHHHH", CMD_PTZ, 1000, 1000, pan, tilt, channel, step))

    def ptz_hold(self, direction, ms=500, step=1, channel=0):
        """Send one direction packet while draining video, then stop.

        This firmware ignores PTZ packets on a session that is not consuming
        video, and treats 1000 on the inactive axis as motion. Use 0 for the
        inactive axis and keep the socket open briefly around the command.
        """
        if direction == "stop":
            self.send(struct.pack("<IHHHHHH", CMD_PTZ, 1000, 1000, 0, 0, channel, step))
            return
        pan, tilt = PTZ_ACTIONS[direction]
        pan = 0 if pan == 1000 else pan
        tilt = 0 if tilt == 1000 else tilt
        stop = threading.Event()

        def drain():
            while not stop.is_set():
                try:
                    if not self.sock.recv(65536):
                        return
                except OSError:
                    return

        threading.Thread(target=drain, daemon=True).start()
        pkt = struct.pack("<IHHHHHH", CMD_PTZ, 1000, 1000, pan, tilt, channel, step)
        try:
            time.sleep(1.2)
            self.send(pkt)
            time.sleep(0.3)
            self.send(pkt)
            time.sleep(max(0.05, min(ms, 1000) / 1000.0))
            self.send(struct.pack("<IHHHHHH", CMD_PTZ, 1000, 1000, 0, 0, channel, step))
            time.sleep(0.3)
        finally:
            stop.set()

    def set_light(self, mode, intensity=0):
        self.send(struct.pack("<IIBB6x", CMD_LIGHT, LIGHT_ACTIONS[mode], intensity, 1))

    def set_night(self, mode, starlight=0):
        actions = {"on": 1001, "off": 1002, "auto": 1003}
        self.send(struct.pack("<IIBI3x", CMD_NIGHT, actions[mode], 1, starlight))

    def set_microphone(self, on):
        self.audio_flag = 4097 if on else 4096
        self.send(struct.pack("<IIII", CMD_KEEPALIVE, 0, self.audio_flag, 0))

    # -- media -------------------------------------------------------------
    def frames(self, stall_timeout=None):
        """Yield ('video'|'audio', bytes). Audio payloads are raw codec data
        (codec id available as self.last_audio_codec).

        Every frame starts with a 16-byte header whose bytes 8..15 are the
        camera's capture time in epoch milliseconds; for video frames it is
        kept in self.last_video_ms. With stall_timeout set, a stream that
        delivers no video for that many seconds raises TimeoutError so the
        caller can reconnect instead of waiting forever."""
        s = self.sock
        if s is None:
            return
        s.settimeout(5.0)
        rbuf = bytearray()
        frags = bytearray()
        frame_total = next_idx = 0
        start_type = None
        assembling = False
        last_video = time.time()

        while self._alive:
            if stall_timeout and time.time() - last_video > stall_timeout:
                raise TimeoutError(f"no video for {stall_timeout:.0f} s")
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            rbuf += chunk

            while len(rbuf) >= 12:
                if rbuf[0] != CMD_FRAME:
                    del rbuf[:1]
                    continue
                typ = rbuf[1]
                total, cur, ln = struct.unpack_from("<HHH", rbuf, 3)
                if ln == 0 or ln > 20000 or total == 0 or cur >= total:
                    del rbuf[:12]
                    continue
                if len(rbuf) < 12 + ln:
                    break
                payload = bytes(rbuf[12:12 + ln])
                del rbuf[:12 + ln]

                if cur == 0 or not assembling or total != frame_total or cur != next_idx:
                    frags = bytearray()
                    frame_total = total
                    next_idx = 0
                    start_type = typ
                    assembling = True
                frags += payload
                next_idx = cur + 1
                if cur != total - 1:
                    continue
                assembling = False
                full = bytes(frags)
                frags = bytearray()
                if len(full) < 16:
                    continue

                inner_type = struct.unpack_from("<H", full, 4)[0]
                body = full[16:]
                if start_type in (0x00, 0x01):
                    self.last_video_ms = struct.unpack_from("<Q", full, 8)[0]
                    last_video = time.time()
                    yield "video", decrypt_video(body, self.key) if self.key else body
                elif start_type in (0x16, 0x1A):
                    self.last_audio_codec = inner_type
                    yield "audio", decrypt_audio(body, self.key) if self.key else body
                else:
                    self.log(f"skip frame rawtype=0x{start_type:02x} innertype={inner_type} len={len(full)}")

    def close(self):
        self._alive = False
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass


def split_annexb(data):
    """Split an H.264 Annex-B buffer into NAL units (without start codes)."""
    out = []
    i, n = 0, len(data)
    starts = []
    while True:
        j = data.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        starts.append(j + 3)
        i = j + 3
    for k, s in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else n
        if k + 1 < len(starts) and e > s and data[e - 1] == 0:
            e -= 1          # 4-byte start code of the next unit
        if e > s:
            out.append(data[s:e])
    return out


class FlvWriter:
    """Wrap H.264 access units in FLV tags stamped with the camera's own
    capture time, so ffmpeg sees real timestamps.

    Raw H.264 carries no timing, and forcing a fixed rate is wrong for this
    camera: it sends 20 fps by day but 15 fps in infrared mode, and the
    stream sometimes stalls. Real capture times keep recordings in step with
    the wall clock, play night footage at normal speed, and turn stalls into
    gaps instead of silently shifting everything after them.
    """

    def __init__(self, out):
        self.out = out
        self.base = None
        self.last = -1
        self.sps = self.pps = None
        self.started = False
        out.write(b"FLV\x01\x01\x00\x00\x00\x09\x00\x00\x00\x00")

    def _tag(self, ts, payload):
        ts &= 0xFFFFFFFF
        head = (b"\x09" + len(payload).to_bytes(3, "big") + (ts & 0xFFFFFF).to_bytes(3, "big")
                + bytes([(ts >> 24) & 0xFF]) + b"\x00\x00\x00")
        self.out.write(head + payload + (11 + len(payload)).to_bytes(4, "big"))

    def _timestamp(self, cam_ms):
        if cam_ms is None:
            return self.last + 50
        if self.base is None:
            self.base = cam_ms
        t = cam_ms - self.base
        # The portal re-syncs the camera clock every 30 minutes, so the
        # camera time can step. Steps backwards, or forward by more than ten
        # minutes, are not real gaps: continue 50 ms after the last frame.
        if t < self.last - 1000 or t > self.last + 600_000:
            self.base = cam_ms - (self.last + 50)
            t = self.last + 50
        elif t <= self.last:
            t = self.last + 1
        return t

    def write(self, annexb, cam_ms):
        nals = split_annexb(annexb)
        if not nals:
            return
        key = False
        units = []
        for nal in nals:
            typ = nal[0] & 0x1F
            if typ == 7:
                if nal != self.sps:
                    self.sps, self.started = nal, False
            elif typ == 8:
                if nal != self.pps:
                    self.pps, self.started = nal, False
            elif typ == 9:
                continue
            else:
                if typ == 5:
                    key = True
                units.append(nal)
        if not units:
            return
        if not self.started and (not key or self.sps is None or self.pps is None):
            return              # wait for a keyframe with parameter sets
        ts = self._timestamp(cam_ms)
        if not self.started:
            sps, pps = self.sps, self.pps
            rec = (bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE1]) + len(sps).to_bytes(2, "big") + sps
                   + b"\x01" + len(pps).to_bytes(2, "big") + pps)
            self._tag(ts, b"\x17\x00\x00\x00\x00" + rec)
            self.started = True
        self.last = ts
        body = b"".join(len(u).to_bytes(4, "big") + u for u in units)
        self._tag(ts, (b"\x17" if key else b"\x27") + b"\x01\x00\x00\x00" + body)


def _env_id():
    """Device id from $V380_ID, so the number never has to be hard-coded here."""
    v = os.environ.get("V380_ID")
    return int(v) if v and v.isdigit() else None


def main():
    ap = argparse.ArgumentParser(description="V380 v31 LAN H.264 stream client")
    ap.add_argument("--host", default=os.environ.get("V380_HOST"),
                    help="camera address on the LAN (default: $V380_HOST)")
    ap.add_argument("--id", type=int, default=_env_id(),
                    help="V380 device id, the number the app shows (default: $V380_ID)")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--pass", dest="password", default=os.environ.get("V380_PASS"),
                    help="camera password (default: $V380_PASS)")
    ap.add_argument("--quality", type=int, default=1, help="1=HD, 0=SD")
    ap.add_argument("--audio", action="store_true", help="ask the camera to send audio too")
    ap.add_argument("--audio-out", default=None, help="write raw audio frames to this file")
    ap.add_argument("--seconds", type=float, default=0, help="stop after N seconds (0 = forever)")
    ap.add_argument("--max-queue", type=int, default=3,
                    help="frames buffered before the oldest is dropped (0 = unbounded, for recording)")
    ap.add_argument("--reconnect", action="store_true")
    ap.add_argument("--flv", action="store_true",
                    help="write FLV stamped with the camera capture time instead of raw H.264")
    ap.add_argument("--stall", type=float, default=15.0,
                    help="reconnect when no video arrives for this many seconds (0 = never)")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("-o", "--out", default="-", help="video output file ('-' = stdout)")
    a = ap.parse_args()
    if not a.host or not a.id:
        ap.error("camera address and device id required: use --host and --id, "
                 "or set V380_HOST and V380_ID")
    if not a.password:
        ap.error("camera password required: use --pass or set V380_PASS")

    video_out = sys.stdout.buffer if a.out == "-" else open(a.out, "wb")
    flv = FlvWriter(video_out) if a.flv else None
    audio_out = open(a.audio_out, "wb") if a.audio_out else None
    deadline = time.time() + a.seconds if a.seconds else None

    queue = collections.deque(maxlen=a.max_queue if a.max_queue > 0 else None)
    cond = threading.Condition()
    state = {"stop": False, "dropped": 0}

    def writer():
        while True:
            with cond:
                while not queue and not state["stop"]:
                    cond.wait(0.5)
                if not queue and state["stop"]:
                    return
                data, cam_ms = queue.popleft()
            try:
                if flv is not None:
                    flv.write(data, cam_ms)
                else:
                    video_out.write(data)
                video_out.flush()
            except (BrokenPipeError, OSError):
                with cond:
                    state["stop"] = True
                return

    wt = threading.Thread(target=writer, daemon=True)
    wt.start()

    try:
        while True:
            cam = V380(a.host, a.id, a.user, a.password, a.quality, a.audio, a.debug)
            try:
                cam.login()
                cam.open_stream()
                for kind, data in cam.frames(stall_timeout=a.stall or None):
                    if kind == "video":
                        with cond:
                            if queue.maxlen is not None and len(queue) == queue.maxlen:
                                state["dropped"] += 1
                            queue.append((data, cam.last_video_ms))
                            cond.notify()
                    elif audio_out is not None:
                        audio_out.write(data)
                    if deadline and time.time() > deadline:
                        raise KeyboardInterrupt
            except KeyboardInterrupt:
                break
            except Exception as e:
                print(f"[v380] {e}", file=sys.stderr, flush=True)
                if not a.reconnect:
                    break
                time.sleep(2)
            finally:
                cam.close()
            if not a.reconnect:
                break
    finally:
        with cond:
            state["stop"] = True
            cond.notify_all()
        wt.join(timeout=3)
        if state["dropped"]:
            print(f"[v380] dropped {state['dropped']} stale frames", file=sys.stderr)
        if video_out is not sys.stdout.buffer:
            video_out.close()
        if audio_out:
            audio_out.close()


if __name__ == "__main__":
    main()
