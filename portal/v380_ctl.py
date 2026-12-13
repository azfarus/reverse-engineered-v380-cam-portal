#!/usr/bin/env python3
"""Control a V380 camera: PTZ, white light, night vision, microphone,
and audio capture.

Examples:
  python3 v380_ctl.py ptz left 600
  python3 v380_ctl.py light on
  python3 v380_ctl.py night auto
  python3 v380_ctl.py mic on
  python3 v380_ctl.py audio -o mic.wav --seconds 10
"""
import argparse, os, struct, sys, time
from v380_live import V380

IMA_INDEX = [-1, -1, -1, -1, 2, 4, 6, 8]
IMA_STEP = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41,
    45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190,
    209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724,
    796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272,
    2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132,
    7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500,
    20350, 22385, 24623, 27086, 29794, 32767,
]


def _alaw_table():
    table = []
    for b in range(256):
        a = b ^ 0x55
        sign = a & 0x80
        exp = (a >> 4) & 0x07
        mant = a & 0x0F
        sample = mant << 4
        if exp:
            sample = (sample + 0x108) << (exp - 1)
        else:
            sample = sample + 8
        table.append(sample if sign else -sample)
    return table


ALAW = _alaw_table()


def decode_alaw(data):
    return struct.pack("<%dh" % len(data), *[ALAW[b] for b in data])


def decode_ima(data):
    """Microsoft IMA ADPCM, 256-byte blocks of 505 samples."""
    out = []
    for base in range(0, len(data) - 255, 256):
        block = data[base:base + 256]
        pred = struct.unpack_from("<h", block, 0)[0]
        index = block[2]
        if index > 88:
            index = 88
        out.append(pred)
        for byte in block[4:]:
            for nib in (byte & 0x0F, byte >> 4):
                step = IMA_STEP[index]
                diff = step >> 3
                if nib & 4:
                    diff += step
                if nib & 2:
                    diff += step >> 1
                if nib & 1:
                    diff += step >> 2
                pred += -diff if nib & 8 else diff
                pred = max(-32768, min(32767, pred))
                index = max(0, min(88, index + IMA_INDEX[nib & 7]))
                out.append(pred)
    return struct.pack("<%dh" % len(out), *out)


def write_wav(path, pcm, rate=8000):
    import wave
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def camera(args, audio=False):
    cam = V380(args.host, args.id, args.user, args.password, args.quality, audio, args.debug)
    cam.login()
    cam.open_stream()
    return cam


def cmd_ptz(args):
    cam = camera(args)
    try:
        cam.ptz_hold(args.direction, args.ms, args.step, args.channel)
    finally:
        cam.close()
    print(f"ptz {args.direction} for {args.ms} ms, then stop", file=sys.stderr)


def cmd_light(args):
    cam = camera(args)
    try:
        cam.set_light(args.mode, args.intensity)
        time.sleep(0.3)
    finally:
        cam.close()
    print(f"light {args.mode}", file=sys.stderr)


def cmd_night(args):
    cam = camera(args)
    try:
        cam.set_night(args.mode, args.starlight)
        time.sleep(0.3)
    finally:
        cam.close()
    print(f"night vision {args.mode}", file=sys.stderr)


def cmd_mic(args):
    cam = V380(args.host, args.id, args.user, args.password, args.quality,
               with_audio=args.mode == "on", debug=args.debug)
    cam.login()
    cam.open_stream()
    try:
        cam.set_microphone(args.mode == "on")
        time.sleep(0.5)
    finally:
        cam.close()
    print(f"microphone stream flag {args.mode}", file=sys.stderr)


def cmd_audio(args):
    cam = V380(args.host, args.id, args.user, args.password, args.quality, True, args.debug)
    cam.login()
    cam.open_stream()
    deadline = time.time() + args.seconds if args.seconds else None
    raw = bytearray()
    pcm = bytearray()
    codec = None
    try:
        for kind, data in cam.frames():
            if kind != "audio":
                continue
            if codec is None:
                codec = cam.last_audio_codec
                print(f"audio codec id {codec}", file=sys.stderr)
            raw += data
            if codec == 26:
                pcm += decode_alaw(data)
            elif codec == 22:
                pcm += decode_ima(data)
            if deadline and time.time() > deadline:
                break
    except KeyboardInterrupt:
        pass
    finally:
        cam.close()
    if args.raw_out:
        open(args.raw_out, "wb").write(raw)
    if pcm:
        write_wav(args.o, bytes(pcm))
        print(f"wrote {args.o} ({len(pcm)//2} samples, {len(pcm)/16000:.1f} s, codec {codec})",
              file=sys.stderr)
    else:
        print(f"no decodable audio ({len(raw)} raw bytes, codec {codec})", file=sys.stderr)


def _env_id():
    """Device id from $V380_ID, so the number never has to be hard-coded here."""
    v = os.environ.get("V380_ID")
    return int(v) if v and v.isdigit() else None


def build_parser():
    ap = argparse.ArgumentParser(description="V380 camera controls")
    ap.add_argument("--host", default=os.environ.get("V380_HOST"),
                    help="camera address on the LAN (default: $V380_HOST)")
    ap.add_argument("--id", type=int, default=_env_id(),
                    help="V380 device id, the number the app shows (default: $V380_ID)")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--pass", dest="password", default=os.environ.get("V380_PASS"))
    ap.add_argument("--quality", type=int, default=1)
    ap.add_argument("--debug", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("ptz", help="move the camera")
    p.add_argument("direction", choices=["left", "right", "up", "down", "stop"])
    p.add_argument("ms", nargs="?", type=int, default=500, help="movement duration (ms)")
    p.add_argument("--step", type=int, default=1)
    p.add_argument("--channel", type=int, default=0)
    p.set_defaults(func=cmd_ptz)

    p = sub.add_parser("light", help="white LED")
    p.add_argument("mode", choices=["on", "off", "auto"])
    p.add_argument("--intensity", type=int, default=0)
    p.set_defaults(func=cmd_light)

    p = sub.add_parser("night", help="IR / night vision")
    p.add_argument("mode", choices=["on", "off", "auto"])
    p.add_argument("--starlight", type=int, default=0)
    p.set_defaults(func=cmd_night)

    p = sub.add_parser("mic", help="microphone on/off for this session")
    p.add_argument("mode", choices=["on", "off"])
    p.set_defaults(func=cmd_mic)

    p = sub.add_parser("audio", help="listen to the camera microphone")
    p.add_argument("--seconds", type=float, default=0)
    p.add_argument("-o", default="mic.wav", help="WAV output file")
    p.add_argument("--raw-out", default=None, help="also save raw codec frames")
    p.set_defaults(func=cmd_audio)
    return ap


def main():
    ap = build_parser()
    a = ap.parse_args()
    if not a.host or not a.id:
        ap.error("camera address and device id required: use --host and --id, "
                 "or set V380_HOST and V380_ID")
    if not a.password:
        ap.error("camera password required: use --pass or set V380_PASS")
    a.func(a)


if __name__ == "__main__":
    main()
