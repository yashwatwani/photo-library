"""Create a small FAKE photo library (never the real one) for testing server.py.

  .venv/bin/python devfake.py [outdir]      # prints the library root and trash dir to use
  PHOTOLIB=<root> PHOTOLIB_TRASH=<trash> .venv/bin/uvicorn server:app --port 4810
Add --clip to compute real CLIP image embeddings (slower); default is random unit vectors.
"""
import json, os, random, sqlite3, sys, tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).parent
random.seed(7)
np.random.seed(7)

args = [a for a in sys.argv[1:] if not a.startswith("--")]
REAL_CLIP = "--clip" in sys.argv
root = Path(args[0]) if args else Path(tempfile.mkdtemp(prefix="photolib_fake_"))
root.mkdir(parents=True, exist_ok=True)
LD = root / ".library"
for d in ("thumbs", "faces"):
    (LD / d).mkdir(parents=True, exist_ok=True)
trash = root.parent / (root.name + "_trash")
trash.mkdir(exist_ok=True)
db_path = LD / "library.db"
if db_path.exists():
    db_path.unlink()
db = sqlite3.connect(db_path)
db.executescript((HERE / "schema.sql").read_text())

COLS = [(200, 80, 80), (80, 160, 220), (90, 190, 110), (220, 180, 60), (160, 90, 200), (60, 60, 70)]


def make_img(path, label, col, size=(1200, 800), blur=0, text_extra=""):
    im = Image.new("RGB", size, col)
    d = ImageDraw.Draw(im)
    for _ in range(25):
        x, y = random.randint(0, size[0]), random.randint(0, size[1])
        r = random.randint(20, 140)
        c = tuple(min(255, max(0, v + random.randint(-50, 50))) for v in col)
        d.ellipse([x - r, y - r, x + r, y + r], fill=c)
    d.rectangle([40, 40, size[0] - 40, 140], fill=(0, 0, 0))
    d.text((60, 70), f"{label} {text_extra}", fill=(255, 255, 255))
    if blur:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, quality=90)
    return im


items = []  # dicts


def add(kind="photo", event="2026-12 Wedding/Sangeet", day="2026-12-14", time="19:00:00", ext="jpg", **kw):
    iid = len(items) + 1
    rel = f"events/{event}/photos/IMG_{iid:04d}.{ext}"
    it = dict(id=iid, path=rel, kind=kind, source="iphone", event=event,
              taken_at=f"{day}T{time}" if day else None, date_src="exif" if day else None,
              width=1200, height=800, status="keep", reviewed=0, n_faces=0, has_person=0, sharp=0.8)
    it.update(kw)
    items.append(it)
    return it


people_names = {1: "Bua"}
faces = []  # (item_id, x,y,w,h, cluster, person_id, confirmed)

# 12 sangeet photos, faces of Bua (cluster 1) and unknown clusters 2, 3
for i in range(12):
    it = add(day="2026-12-14", time=f"19:{i:02d}:00", place="Jaipur" if i < 6 else None,
             place_src="gps" if i < 6 else None, lat=26.91 if i < 6 else None, lon=75.78 if i < 6 else None,
             scene=json.dumps(["stage", "dancing", "night"]), has_person=1)
    nf = 0
    if i % 2 == 0:
        faces.append((it["id"], 0.2, 0.3, 0.15, 0.2, 1, 1, 1)); nf += 1
    if i % 3 == 0:
        faces.append((it["id"], 0.6, 0.3, 0.15, 0.2, 2, None, 0)); nf += 1
    if i % 4 == 1:
        faces.append((it["id"], 0.45, 0.5, 0.12, 0.18, 3, None, 0)); nf += 1
    it["n_faces"] = nf

# 3 more with a cluster 4 (candidate same_person as Bua)
for i in range(3):
    it = add(event="2026-12 Wedding/Haldi", day="2026-12-13", time=f"11:{i:02d}:00", has_person=1,
             scene=json.dumps(["haldi", "yellow", "family"]), place="Jaipur", place_src="gps", lat=26.9, lon=75.8)
    faces.append((it["id"], 0.3, 0.3, 0.2, 0.25, 4, None, 0)); it["n_faces"] = 1

# duplicate groups
base = None
for gid, n in ((1, 3), (2, 2)):
    for k in range(n):
        it = add(event="2026-12 Wedding/Sangeet", day="2026-12-14", time=f"20:3{gid}:0{k}", dup_group=gid,
                 is_best=1 if k == 0 else 0, sharp=0.9 - 0.2 * k, status="review", review_reason="dup",
                 width=1200 - 200 * k, height=800 - 130 * k, has_person=1)
# blurry
for k in range(3):
    add(day="2026-12-14", time=f"21:0{k}:00", status="review", review_reason="blurry_only", sharp=0.05, has_person=1, n_faces=0)
# no people
for k in range(4):
    add(event="2026-12 Wedding/Venue", day="2026-12-12", time=f"10:0{k}:00", status="review", review_reason="no_people", has_person=0,
        scene=json.dumps(["building", "decor"]))
# junk
for k in range(4):
    add(event="whatsapp/Family group", day="2026-11-20", time=f"09:0{k}:00", status="review", review_reason="junk",
        junk="screenshot" if k % 2 else "greeting", junk_score=0.9, source="whatsapp")
# videos
for k in range(2):
    add(kind="video", event="2026-12 Wedding/Sangeet", day="2026-12-14", time=f"22:0{k}:00", ext="mp4", duration=3.0 + k, has_person=1)
# one HEIC
heic = add(event="2026-11 Trip Goa", day="2026-11-05", time="08:00:00", ext="heic", place="Goa", place_src="gps", caption="sunrise at the beach", has_person=0)
# other misc, no date
for k in range(4):
    add(event="2026-11 Trip Goa", day="2026-11-05" if k < 2 else None, time=f"1{k}:00:00", has_person=0, scene=json.dumps(["beach", "sea"]))

# write files
for it in items:
    p = root / it["path"]
    col = COLS[it["id"] % len(COLS)]
    label = f"#{it['id']} {it['kind']}"
    if it["kind"] == "video":
        import cv2
        p.parent.mkdir(parents=True, exist_ok=True)
        w = cv2.VideoWriter(str(p), cv2.VideoWriter_fourcc(*"mp4v"), 10, (320, 240))
        for f in range(int(it["duration"] * 10)):
            fr = np.full((240, 320, 3), col[::-1], np.uint8)
            cv2.putText(fr, f"video {it['id']} f{f}", (10, 120), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
            w.write(fr)
        w.release()
        im = Image.new("RGB", (512, 288), col)
        ImageDraw.Draw(im).text((20, 20), label, fill=(255, 255, 255))
    else:
        blur = 8 if it.get("review_reason") == "blurry_only" else 0
        size = (it["width"], it["height"])
        if it["path"].endswith(".heic"):
            p.parent.mkdir(parents=True, exist_ok=True)
            im = make_img(root / "tmp.png", label, col, size, blur)
            try:
                import pillow_heif
                pillow_heif.register_heif_opener()
                im.save(p, format="HEIF")
            except Exception as e:
                print("HEIC write failed, using jpg bytes:", e)
                im.save(p, format="JPEG")
            (root / "tmp.png").unlink()
        else:
            im = make_img(p, label, col, size, blur, text_extra=it.get("event", ""))
    im.thumbnail((512, 512))
    im.convert("RGB").save(LD / "thumbs" / f"{it['id']}.jpg", quality=80)
    it["thumb"] = f"thumbs/{it['id']}.jpg"
    it["bytes"] = p.stat().st_size

cols = ["id", "path", "kind", "source", "event", "taken_at", "date_src", "lat", "lon", "place", "place_src", "width", "height",
        "bytes", "duration", "sharp", "n_faces", "has_person", "scene", "caption", "junk", "junk_score", "dup_group", "is_best",
        "status", "review_reason", "reviewed", "thumb"]
for it in items:
    db.execute(f"INSERT INTO items({','.join(cols)}) VALUES({','.join('?' * len(cols))})", [it.get(c) for c in cols])
db.execute("INSERT INTO dup_groups(id,kind,confident,resolved) VALUES(1,'photo',1,0),(2,'photo',0,0)")
db.execute("INSERT INTO people(id,name,cover_face) VALUES(1,'Bua',1)")
for fid, (iid, x, y, w, h, cl, pid, conf) in enumerate(faces, 1):
    db.execute("INSERT INTO faces(id,item_id,x,y,w,h,score,cluster,person_id,confirmed,crop) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (fid, iid, x, y, w, h, 0.9, cl, pid, conf, f"faces/{fid}.jpg"))
    src = Image.open(LD / "thumbs" / f"{iid}.jpg")
    W, H = src.size
    crop = src.crop((int(x * W), int(y * H), int((x + w) * W), int((y + h) * H))).resize((160, 160))
    crop.save(LD / "faces" / f"{fid}.jpg")

def q(kind, ref, payload, prio):
    db.execute("INSERT INTO questions(kind,ref,payload,priority) VALUES(?,?,?,?)", (kind, str(ref), json.dumps(payload), prio))

fids = lambda cl: [i + 1 for i, f in enumerate(faces) if f[5] == cl]
q("who", 2, {"cluster": 2, "faces": fids(2), "count": len(fids(2))}, 10)
q("who", 3, {"cluster": 3, "faces": fids(3), "count": len(fids(3))}, 8)
q("same_person", 4, {"cluster": 4, "person_id": 1, "faces": fids(4), "count": 3}, 9)
q("where", "grp1", {"items": [i["id"] for i in items if i.get("place") is None and i["event"].endswith("Sangeet") and i["kind"] == "photo"][:6], "guess": "Jaipur"}, 6)
q("what", "ev1", {"event": "2026-12 Wedding/Haldi", "items": [13, 14, 15], "guess": "Haldi ceremony"}, 5)
q("when", "w1", {"items": [i["id"] for i in items if not i["taken_at"]], "guess": "2026-11-05"}, 4)
db.commit()
db.close()

# CLIP embeddings
ids = np.array([i["id"] for i in items], dtype=np.int64)
if REAL_CLIP:
    import torch
    from transformers import CLIPModel, CLIPProcessor
    name = "laion/CLIP-ViT-B-32-laion2B-s34B-b79K"
    m = CLIPModel.from_pretrained(name, local_files_only=True).eval()
    pr = CLIPProcessor.from_pretrained(name, local_files_only=True)
    embs = []
    with torch.no_grad():
        for it in items:
            x = pr(images=Image.open(LD / "thumbs" / f"{it['id']}.jpg").convert("RGB"), return_tensors="pt")
            e = m.get_image_features(**x)
            e = e if hasattr(e, "shape") else e.pooler_output
            embs.append(torch.nn.functional.normalize(e, dim=-1)[0].numpy())
    emb = np.stack(embs)
else:
    emb = np.random.randn(len(items), 512)
    emb /= np.linalg.norm(emb, axis=1, keepdims=True)
np.save(LD / "clip.npy", emb.astype(np.float16))
np.save(LD / "clip_ids.npy", ids)

print(f"FAKE LIBRARY: {root}")
print(f"FAKE TRASH:   {trash}")
print(f"run: PHOTOLIB={root} PHOTOLIB_TRASH={trash} .venv/bin/uvicorn server:app --port 4810")
