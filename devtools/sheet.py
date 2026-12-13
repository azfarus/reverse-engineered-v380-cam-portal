import sqlite3, random, time, os, sys
from PIL import Image, ImageDraw
random.seed(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
db = sqlite3.connect("/data/notifications.db")
rows = db.execute("select id,type,peak,frames,start_ts,end_ts,thumb,camera_id from notifications where thumb is not null and start_ts > ?", (time.time()-14*86400,)).fetchall()
random.shuffle(rows)
os.makedirs("/tmp/sheets", exist_ok=True)
W, H = 200, 150
for s in range(3):
    chunk = rows[s*48:(s+1)*48]
    sheet = Image.new("RGB", (8*W, 6*(H+28)), (20, 20, 20))
    d = ImageDraw.Draw(sheet)
    for i, (nid, typ, peak, fr, st, en, th, cam) in enumerate(chunk):
        p = f"/data/notif/{cam}/{th}"
        try:
            im = Image.open(p).convert("RGB")
        except Exception:
            continue
        im.thumbnail((W, H))
        x, y = (i % 8)*W, (i//8)*(H+28)
        sheet.paste(im, (x + (W-im.width)//2, y))
        d.text((x+3, y+H+2), f"#{nid} {typ[:3]} {peak:.2f} f{fr}", fill=(255,255,0))
        d.text((x+3, y+H+14), time.strftime("%m-%d %H:%M", time.localtime(st)) + f" {int(en-st)}s", fill=(200,200,200))
    sheet.save(f"/tmp/sheets/sheet{s}.jpg", quality=85)
print(len(rows))
