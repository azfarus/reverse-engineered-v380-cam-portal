"""Stamp "rate" (wall s per media s) on every clip of a clips.json and fix t0
(homeserver). extract_clips.py seeked by wall offset, which in a legacy night
file lands later than meant: the clip really starts at seg + offset * rate.
Clips that already carry "rate" are left alone.
Usage: python add_rates.py RECINDEX_DB CLIPS_JSON [OUT_JSON]"""
import json, sys
from rates import load_rates
R = load_rates(sys.argv[1])
clips = json.load(open(sys.argv[2]))
moved = lost = 0
for c in clips:
    if "rate" in c:
        c.setdefault("key", f"{c['cam']}_{int(c['t0'] * 1000)}")
        continue
    c["key"] = f"{c['cam']}_{int(c['t0'] * 1000)}"   # frames were named by the original t0
    seg = max(((st, r) for k, (st, r) in R.items() if k.startswith(c["cam"] + "/") and st <= c["t0"] + 0.5),
              default=(c["t0"], 1.0))
    st, r = seg
    c["rate"] = round(r, 4)
    if r > 1:
        c["t0_orig"] = c["t0"]
        c["t0"] = st + (c["t0"] - st) * r
        moved += 1
        end = c["t0"] + c["dur"] * r
        if not any(c["t0"] - 1 <= n["start"] <= end + 1 for n in c["notifs"]):
            lost += 1
json.dump(clips, open(sys.argv[3] if len(sys.argv) > 3 else sys.argv[2], "w"))
print(len(clips), "clips;", moved, "legacy night clips re-timed;", lost, "of them do not contain their alert")
