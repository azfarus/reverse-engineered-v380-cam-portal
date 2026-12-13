import json, subprocess, sys, time, os
sys.path.insert(0, "/app")
c = [x for x in json.load(open("/data/cameras.json"))["cameras"] if x["id"] == "33c116478d92"][0]
out = "/rectest"
os.makedirs(f"{out}/rec", exist_ok=True); os.makedirs(f"{out}/hls", exist_ok=True)
tee = (f"[f=segment:segment_time=60:segment_format=mpegts:strftime=1:reset_timestamps=1]{out}/rec/%Y%m%d-%H%M%S.ts"
       f"|[f=hls:hls_time=2:hls_list_size=8:hls_delete_threshold=4:hls_flags=delete_segments+omit_endlist+program_date_time]{out}/hls/index.m3u8"
       f"|[f=hls:hls_time=6:hls_list_size=6:hls_delete_threshold=4:hls_flags=delete_segments+omit_endlist+program_date_time]{out}/hls/smooth.m3u8")
reader = [sys.executable, "/app/v380_live.py", "--host", c["host"], "--id", str(c["devid"]), "--user", c.get("user") or "admin",
          "--pass", c["password"], "--quality", str(c.get("quality", 1)), "--max-queue", "0", "--reconnect", "--flv"]
ff = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-fflags", "nobuffer", "-probesize", "65536", "-analyzeduration", "500000",
      "-f", "flv", "-i", "-", "-c", "copy", "-f", "tee", "-map", "0:v", tee]
log = open(f"{out}/log.txt", "wb")
p1 = subprocess.Popen(reader, stdout=subprocess.PIPE, stderr=log)
p2 = subprocess.Popen(ff, stdin=p1.stdout, stdout=subprocess.DEVNULL, stderr=log)
p1.stdout.close()
t0 = time.time()
time.sleep(float(sys.argv[1]))
p2.terminate(); p1.terminate(); p2.wait(5); p1.wait(5)
print("ran", round(time.time() - t0), "s")
