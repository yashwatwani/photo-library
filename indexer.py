"""Index the photo library into LIB/.library/library.db (schema.sql).

Usage:  .venv/bin/python indexer.py [--root events/<folder> ...] [--stages scan,meta,thumbs,quality,clip,faces,groups,review,questions]
Every stage is idempotent: it only processes items that still need it.
"""
import os, sys, re, json, math, sqlite3, hashlib, argparse, subprocess, datetime, time
import numpy as np
from PIL import Image, ImageOps

# settings from local.env next to this file (run.sh / run_index.sh also load it), unless already set
for _l in (open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "local.env")).read().splitlines()
           if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "local.env")) else []):
    _k, _, _v = _l.partition("=")
    if _l.strip() and not _l.lstrip().startswith("#") and _v:
        os.environ.setdefault(_k.strip(), os.path.expanduser(_v.strip().strip('"')))
LIB = os.environ.get("PHOTOLIB", os.path.expanduser("~/photo-library"))
META = f"{LIB}/.library"
HERE = os.path.dirname(os.path.abspath(__file__))
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".3gp"}
SKIP_DIRS = {".library", "_inbox"}
LOCAL_TZ = None  # dates are stored in this computer's local time zone

try:
    import pillow_heif; pillow_heif.register_heif_opener()
except Exception:
    pass

def db():
    os.makedirs(META, exist_ok=True)
    c = sqlite3.connect(f"{META}/library.db", timeout=60)
    c.row_factory = sqlite3.Row
    c.execute("pragma journal_mode=wal")  # app can read while the indexer writes
    c.executescript(open(f"{HERE}/schema.sql").read())
    return c

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)

# ---------------------------------------------------------------- scan
def source_of(rel):
    n = os.path.basename(rel)
    if rel.startswith("whatsapp/") or re.search(r"(_WA_|IMG-\d{8}-WA|VID-\d{8}-WA|WhatsApp)", n): return "whatsapp"
    if "_TG_" in n or "telegram" in n.lower(): return "telegram"
    if "_IP_" in n or re.match(r"(IMG_\d{4}|FullSizeRender)", n): return "iphone"
    if re.search(r"(?i)fotoowl|album|photographer", rel): return "album"
    if "Edited videos" in rel: return "edit"
    return "other"

def event_of(rel):
    parts = rel.split("/")
    if parts[0] == "events":
        ev = [p for p in parts[1:-1] if p not in ("photos", "videos", "_similar")]
        return "/".join(ev)
    if parts[0] == "whatsapp" and len(parts) > 2: return "WhatsApp/" + parts[1]
    return "/".join(parts[:-1])

def scan(c, roots):
    n = 0
    have = {r[0] for r in c.execute("select path from items")}
    for root in roots:
        for dp, dns, fns in os.walk(f"{LIB}/{root}", followlinks=False):
            dns[:] = [d for d in dns if d not in SKIP_DIRS and not d.startswith(".")]
            for fn in fns:
                ext = os.path.splitext(fn)[1].lower()
                if ext not in PHOTO_EXT | VIDEO_EXT or fn.startswith("."): continue
                rel = os.path.relpath(f"{dp}/{fn}", LIB)
                if rel in have: continue
                c.execute("insert into items(path,kind,source,event,bytes) values(?,?,?,?,?)",
                          (rel, "video" if ext in VIDEO_EXT else "photo", source_of(rel), event_of(rel), os.path.getsize(f"{dp}/{fn}")))
                n += 1
    # forget rows whose file vanished (moved/trashed outside the app), unless trashed by the app
    gone = [r["id"] for r in c.execute("select id,path,status from items") if r["status"] != "trashed" and not os.path.exists(f"{LIB}/{r['path']}")]
    for i in gone: c.execute("update items set status='trashed' where id=?", (i,))
    c.commit(); log(f"scan: +{n} new, {len(gone)} missing")

# ---------------------------------------------------------------- meta
def _gps(exif):
    try:
        g = exif.get_ifd(0x8825)
        if not g or 2 not in g: return None, None
        def dms(v): return float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600
        lat, lon = dms(g[2]), dms(g[4])
        if g.get(1) == "S": lat = -lat
        if g.get(3) == "W": lon = -lon
        return lat, lon
    except Exception:
        return None, None

def _fn_date(name):
    m = re.search(r"(?:IMG|VID|PXL|Screenshot)[-_](20\d{2})(\d{2})(\d{2})[-_]?(?:(\d{2})(\d{2})(\d{2}))?", name)
    if m:
        y, mo, d, hh, mm, ss = m.groups()
        return datetime.datetime(int(y), int(mo), int(d), int(hh or 12), int(mm or 0), int(ss or 0)), "filename"
    m = re.search(r"WhatsApp (?:Image|Video) (20\d{2})-(\d{2})-(\d{2}) at (\d{2})\.(\d{2})\.(\d{2})", name.replace("_", " "))
    if m: return datetime.datetime(*map(int, m.groups())), "filename"
    return None, None

def meta(c):
    rows = c.execute("select id,path,kind from items where width is null and status!='trashed'").fetchall()
    rg_q = []
    for k, r in enumerate(rows):
        p = f"{LIB}/{r['path']}"; t = None; src = None; lat = lon = None; w = h = dur = None
        try:
            if r["kind"] == "photo":
                im = Image.open(p); ex = im.getexif()
                w, h = ImageOps.exif_transpose(im).size if ex.get(274, 1) in (5, 6, 7, 8) else im.size
                if ex.get(274, 1) in (5, 6, 7, 8): w, h = im.size[1], im.size[0]
                dto = ex.get_ifd(0x8769).get(36867) or ex.get(306)
                if dto:
                    try: t = datetime.datetime.strptime(str(dto)[:19], "%Y:%m:%d %H:%M:%S"); src = "exif"
                    except ValueError: pass
                lat, lon = _gps(ex)
            else:
                j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration:format_tags:stream=width,height,codec_type:stream_side_data=rotation", "-of", "json", p],
                        capture_output=True, text=True).stdout or "{}")
                fmt = j.get("format", {}); tags = fmt.get("tags", {}); dur = float(fmt.get("duration", 0) or 0)
                vs = [s for s in j.get("streams", []) if s.get("codec_type") == "video"]
                if vs:
                    w, h = vs[0].get("width"), vs[0].get("height")
                    for sd in vs[0].get("side_data_list", []) or []:
                        if abs(int(sd.get("rotation", 0))) == 90: w, h = h, w
                cd = tags.get("com.apple.quicktime.creationdate")
                if cd:
                    t = datetime.datetime.fromisoformat(cd).astimezone(LOCAL_TZ).replace(tzinfo=None); src = "exif"
                loc = tags.get("com.apple.quicktime.location.ISO6709") or tags.get("location")
                if loc:
                    m = re.match(r"([+-]\d+\.\d+)([+-]\d+\.\d+)", loc)
                    if m: lat, lon = float(m.group(1)), float(m.group(2))
        except Exception as e:
            log("meta fail", r["path"], e)
        if not t:
            t, src = _fn_date(os.path.basename(r["path"]))
        c.execute("update items set taken_at=?,date_src=?,lat=?,lon=?,width=?,height=?,duration=?,place_src=? where id=?",
                  (t.isoformat(timespec="seconds") if t else None, src, lat, lon, w or 0, h or 0, dur,
                   "gps" if lat is not None else None, r["id"]))
        if lat is not None: rg_q.append((r["id"], lat, lon))
        if k % 300 == 0: c.commit(); log(f"meta {k}/{len(rows)}")
    c.commit()
    # places: every item with GPS but no place yet (also catches rows from an earlier crashed run)
    rg_q = [(r[0], r[1], r[2]) for r in c.execute("select id,lat,lon from items where lat is not null and place is null")
            if r[1] is not None and r[2] is not None and math.isfinite(r[1]) and math.isfinite(r[2]) and abs(r[1]) <= 90 and abs(r[2]) <= 180 and (r[1], r[2]) != (0, 0)]
    if rg_q:
        import reverse_geocoder as rg
        res = rg.search([(a, b) for _, a, b in rg_q], mode=1, verbose=False)
        for (i, _, _), x in zip(rg_q, res):
            c.execute("update items set place=? where id=?", (f"{x['name']}, {x['admin1']}", i))
    c.commit(); log(f"meta: {len(rows)} items, {len(rg_q)} with GPS")

# ---------------------------------------------------------------- WhatsApp dates from the phone backup's chat DB
# optional: path to WhatsApp's ChatStorage.sqlite from an iPhone backup (gives real dates to WhatsApp media)
WA_DB = os.path.expanduser(os.environ.get("WA_DB", ""))

def wa_dates(c):
    """Media files in the export are named <uuid>.<ext>; ChatStorage links that name to the message time (UTC, 2001 epoch)."""
    if not WA_DB or not os.path.exists(WA_DB): log("wa_dates: WA_DB not set, skipped"); return
    w = sqlite3.connect(f"file:{WA_DB}?immutable=1", uri=True)
    m = {}
    for p, d in w.execute("select i.ZMEDIALOCALPATH, m.ZMESSAGEDATE from ZWAMEDIAITEM i join ZWAMESSAGE m on m.Z_PK=i.ZMESSAGE "
                          "where i.ZMEDIALOCALPATH is not null and m.ZMESSAGEDATE is not null"):
        m[os.path.splitext(os.path.basename(p))[0]] = d
    n = 0
    for r in c.execute("select id,path from items where source='whatsapp' and (taken_at is null or date_src in ('neighbour','file'))").fetchall():
        d = m.get(os.path.splitext(os.path.basename(r["path"]))[0])
        if d is None: continue
        t = datetime.datetime.fromtimestamp(d + 978307200, LOCAL_TZ).replace(tzinfo=None)
        c.execute("update items set taken_at=?, date_src='whatsapp' where id=?", (t.isoformat(timespec="seconds"), r["id"])); n += 1
    c.commit(); log(f"wa_dates: {n} items dated from WhatsApp")

def neighbours(c):
    """Fill missing date/place from items of the same event (marked 'neighbour')."""
    evs = [r[0] for r in c.execute("select distinct event from items")]
    nd = npl = 0
    for ev in evs:
        rows = c.execute("select id,taken_at,date_src,place,place_src from items where event=? and status!='trashed'", (ev,)).fetchall()
        dated = sorted(r["taken_at"] for r in rows if r["taken_at"] and r["date_src"] in ("exif", "user", "whatsapp"))
        placed = [r["place"] for r in rows if r["place"] and r["place_src"] in ("gps", "user")]
        for r in rows:
            # telegram/whatsapp download names carry download time, not shooting time
            if (not r["taken_at"] or r["date_src"] in (None, "file")) and dated:
                mid = dated[len(dated) // 2]
                c.execute("update items set taken_at=?,date_src='neighbour' where id=?", (mid, r["id"])); nd += 1
            if not r["place"] and placed:
                common = max(set(placed), key=placed.count)
                c.execute("update items set place=?,place_src='neighbour' where id=?", (common, r["id"])); npl += 1
    c.commit(); log(f"neighbours: dates {nd}, places {npl}")

# ---------------------------------------------------------------- thumbs + quality
def _frames(p, dur, n=3, size=1024):
    out = []
    for k in range(n):
        t = max(0.0, (dur or 1) * (k + 1) / (n + 1))
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", p, "-frames:v", "1", "-vf", f"scale={size}:-2",
                            "-f", "image2pipe", "-vcodec", "mjpeg", "-"], capture_output=True)
        if r.stdout:
            import io
            out.append(Image.open(io.BytesIO(r.stdout)).convert("RGB"))
    return out

def load_rgb(r, size=1024):
    p = f"{LIB}/{r['path']}"
    if r["kind"] == "video":
        fr = _frames(p, r["duration"], 3, size)
        return fr
    im = ImageOps.exif_transpose(Image.open(p)).convert("RGB")
    im.thumbnail((size, size))
    return [im]

def thumbs_quality(c):
    import cv2, imagehash
    os.makedirs(f"{META}/thumbs", exist_ok=True)
    rows = c.execute("select id,path,kind,duration from items where (thumb is null or sharp is null or md5 is null) and status!='trashed'").fetchall()
    for k, r in enumerate(rows):
        try:
            ims = load_rgb(r, 1024)
            if not ims: raise RuntimeError("no frames")
            th = ims[len(ims) // 2].copy(); th.thumbnail((512, 512)); th.save(f"{META}/thumbs/{r['id']}.jpg", quality=82)
            vs = []
            for im in ims:
                g = cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2GRAY)
                vs.append(cv2.Laplacian(g, cv2.CV_64F).var())
            var = float(np.median(vs)); sharp = max(0.0, min(1.0, (math.log10(var + 1) - 1.0) / 2.5))  # var 10->0, ~316->1
            ph = str(imagehash.phash(ims[0]))
            h = hashlib.md5()
            with open(f"{LIB}/{r['path']}", "rb") as fh:
                for b in iter(lambda: fh.read(1 << 22), b""): h.update(b)
            c.execute("update items set thumb=?,sharp=?,phash=?,md5=? where id=?", (f"thumbs/{r['id']}.jpg", sharp, ph, h.hexdigest(), r["id"]))
        except Exception as e:
            log("thumb fail", r["path"], e)
        if k % 50 == 0: c.commit()
        if k % 500 == 0: log(f"thumbs {k}/{len(rows)}")
    c.commit(); log(f"thumbs+quality: {len(rows)}")

# ---------------------------------------------------------------- CLIP (embeddings + zero-shot tags)
CLIP_ID = "laion/CLIP-ViT-B-32-laion2B-s34B-b79K"
SCENES = ["people dancing", "a wedding stage", "a bride and groom", "a group photo of family", "a selfie", "a cake",
          "food on a table", "flower decorations", "a stage with lights at a night party", "fireworks or sparklers",
          "a car or vehicle", "a dhol drum", "mehndi on hands", "a temple", "a beach", "mountains", "a city street",
          "a restaurant", "a child", "an old couple", "a birthday party", "a train or airport", "a hotel room",
          "a garden", "a road trip", "a pet animal", "a religious ritual with fire", "a baby", "a sunset", "snow"]
CLASSES = {  # junk detection: label -> prompts
    "people": ["a photo of people", "a candid photo of a person", "a group of friends and family"],
    "place": ["a photo of a place", "a photo of an object", "a photo of decorations or food", "a landscape photo"],
    "screenshot": ["a screenshot of a phone screen", "a screenshot of a chat or app"],
    "meme": ["a meme with text", "a funny meme image with captions", "a forwarded joke image"],
    "greeting": ["a good morning greeting image", "a festival wishes greeting card", "a quote image with flowers and text"],
    "document": ["a scanned document", "a receipt or bill", "a printed page of text", "a QR code", "an ID card"],
    "sticker": ["a cartoon sticker", "an emoji sticker", "a clip art illustration"],
    "accidental": ["a blurry accidental photo of the floor", "a pitch black photo", "a photo taken inside a pocket", "a blank white photo", "a blurry photo of a ceiling"],
}

def clip_stage(c, batch=32):
    import torch
    from transformers import CLIPModel, CLIPProcessor
    dev = "mps" if torch.backends.mps.is_available() else "cpu"
    model = CLIPModel.from_pretrained(CLIP_ID, local_files_only=True).to(dev).eval()
    proc = CLIPProcessor.from_pretrained(CLIP_ID, local_files_only=True)
    fe, fi = f"{META}/clip.npy", f"{META}/clip_ids.npy"
    E = np.load(fe).astype(np.float32) if os.path.exists(fe) else np.zeros((0, 512), np.float32)
    I = np.load(fi) if os.path.exists(fi) else np.zeros((0,), np.int64)
    done = set(I.tolist())
    rows = [r for r in c.execute("select id,path,kind,duration from items where status!='trashed' and thumb is not null") if r["id"] not in done]
    log(f"clip: {len(rows)} to embed on {dev}")
    with torch.no_grad():
        def tx(texts):
            t = proc(text=texts, return_tensors="pt", padding=True).to(dev)
            v = model.text_projection(model.text_model(input_ids=t['input_ids'], attention_mask=t['attention_mask']).pooler_output)
            return torch.nn.functional.normalize(v, dim=-1)
        S = tx([f"a photo of {s}" for s in SCENES])
        labels, protos = [], []
        for k, ps in CLASSES.items():
            v = tx(ps).mean(0); protos.append(torch.nn.functional.normalize(v, dim=0)); labels.append(k)
        P = torch.stack(protos)
        newE, newI = [], []
        for b in range(0, len(rows), batch):
            chunk = rows[b:b + batch]; ims, owner = [], []
            for r in chunk:
                try:
                    fr = load_rgb(r, 384) if r["kind"] == "video" else [Image.open(f"{META}/thumbs/{r['id']}.jpg").convert("RGB")]
                except Exception:
                    fr = []
                for im in fr: ims.append(im); owner.append(r["id"])
            if not ims: continue
            px = proc(images=ims, return_tensors="pt").to(dev)
            v = torch.nn.functional.normalize(model.visual_projection(model.vision_model(pixel_values=px['pixel_values']).pooler_output), dim=-1)
            for r in chunk:
                idx = [i for i, o in enumerate(owner) if o == r["id"]]
                if not idx: continue
                e = torch.nn.functional.normalize(v[idx].mean(0), dim=0)
                sc = (e @ S.T).cpu().numpy(); top = [SCENES[i] for i in np.argsort(-sc)[:3] if sc[i] > 0.18]
                cl = torch.softmax((e @ P.T) * 100, dim=0).cpu().numpy()
                lab = labels[int(np.argmax(cl))]
                p_people = float(cl[labels.index("people")])
                junk = lab if lab not in ("people", "place") and cl.max() > 0.6 else None
                c.execute("update items set scene=?,has_person=?,junk=?,junk_score=? where id=?",
                          (json.dumps(top), int(p_people > 0.35), junk, float(cl.max()) if junk else None, r["id"]))
                newE.append(e.cpu().numpy()); newI.append(r["id"])
            c.commit()
            if b % (batch * 20) == 0: log(f"clip {b}/{len(rows)}")
    if newE:
        E = np.concatenate([E, np.stack(newE)]); I = np.concatenate([I, np.array(newI, np.int64)])
        np.save(fe, E.astype(np.float16)); np.save(fi, I)
    c.commit(); log(f"clip: done, total {len(I)}")

# ---------------------------------------------------------------- faces
def faces_stage(c):
    import cv2
    os.makedirs(f"{META}/faces", exist_ok=True)
    det = cv2.FaceDetectorYN.create(f"{HERE}/models/yunet.onnx", "", (320, 320), 0.8, 0.3, 5000)
    rec = cv2.FaceRecognizerSF.create(f"{HERE}/models/sface.onnx", "")
    fe, fi = f"{META}/face_emb.npy", f"{META}/face_ids.npy"
    E = list(np.load(fe)) if os.path.exists(fe) else []
    I = list(np.load(fi)) if os.path.exists(fi) else []
    rows = c.execute("select id,path,kind,duration from items where status!='trashed' and thumb is not null and n_faces=0 "
                     "and id not in (select item_id from faces) and coalesce(junk,'') not in ('screenshot','document','sticker','greeting','meme')").fetchall()
    # n_faces=0 rows that were already scanned are remembered in a marker table
    c.execute("create table if not exists faces_scanned(item_id integer primary key)")
    seen = {r[0] for r in c.execute("select item_id from faces_scanned")}
    rows = [r for r in rows if r["id"] not in seen]
    log(f"faces: {len(rows)} items")
    for k, r in enumerate(rows):
        try:
            ims = load_rgb(r, 1600)
            im = ims[len(ims) // 2] if r["kind"] == "video" else ims[0]
            bgr = cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR); H, W = bgr.shape[:2]
            det.setInputSize((W, H)); _, fs = det.detect(bgr)
            n = 0
            for f in (fs if fs is not None else []):
                x, y, w, h, score = f[0], f[1], f[2], f[3], f[14]
                if w < 36 or h < 36 or score < 0.85: continue
                al = rec.alignCrop(bgr, f); emb = rec.feature(al).flatten()
                emb = emb / (np.linalg.norm(emb) + 1e-9)
                cur = c.execute("insert into faces(item_id,x,y,w,h,score) values(?,?,?,?,?,?)",
                                (r["id"], float(x / W), float(y / H), float(w / W), float(h / H), float(score)))
                fid = cur.lastrowid
                pad = 0.35; x0, y0 = max(0, int(x - w * pad)), max(0, int(y - h * pad)); x1, y1 = min(W, int(x + w * (1 + pad))), min(H, int(y + h * (1 + pad)))
                cr = Image.fromarray(cv2.cvtColor(bgr[y0:y1, x0:x1], cv2.COLOR_BGR2RGB)); cr.thumbnail((200, 200))
                cr.save(f"{META}/faces/{fid}.jpg", quality=85)
                c.execute("update faces set crop=? where id=?", (f"faces/{fid}.jpg", fid))
                E.append(emb.astype(np.float32)); I.append(fid); n += 1
            c.execute("update items set n_faces=?, has_person=max(has_person,?) where id=?", (n, int(n > 0), r["id"]))
            c.execute("insert or ignore into faces_scanned values(?)", (r["id"],))
        except Exception as e:
            log("face fail", r["path"], e)
        if k % 20 == 0: c.commit()
        if k % 500 == 0:
            log(f"faces {k}/{len(rows)}")
            if E: np.save(fe, np.stack(E)); np.save(fi, np.array(I, np.int64))
    if E: np.save(fe, np.stack(E)); np.save(fi, np.array(I, np.int64))
    c.commit(); log(f"faces: total {len(I)}")

def cluster_faces(c, link=0.50, merge=0.58, chunk=5000):
    """Average-linkage clustering of unassigned, good-quality faces (cosine on SFace).
    Faces that are small/blurry stay unclustered. Named faces keep their person."""
    from sklearn.cluster import AgglomerativeClustering
    fe, fi = f"{META}/face_emb.npy", f"{META}/face_ids.npy"
    if not os.path.exists(fe): return
    E = np.load(fe).astype(np.float32); I = np.load(fi)
    pos = {int(f): k for k, f in enumerate(I)}
    rows = c.execute("select f.id, f.score, f.w*i.width px from faces f join items i on i.id=f.item_id "
                     "where f.person_id is null and i.status!='trashed' order by i.event, i.taken_at").fetchall()
    good = [r[0] for r in rows if r[0] in pos and (r[1] or 0) >= 0.9 and (r[2] or 0) >= 56]
    groups = []
    for s0 in range(0, len(good), chunk):
        ids = good[s0:s0 + chunk]
        if len(ids) == 1: groups.append(ids); continue
        X = E[[pos[i] for i in ids]]
        lab = AgglomerativeClustering(n_clusters=None, metric="cosine", linkage="average",
                                      distance_threshold=1 - link).fit_predict(X)
        for k in set(lab): groups.append([ids[j] for j in range(len(ids)) if lab[j] == k])
    # merge across chunks with true average linkage: mean(A)·mean(B) of unit vectors = average pairwise
    # similarity. (Normalising the means first let big mixed groups swallow everyone: one named group swallowed 7,808 faces.)
    cents = [E[[pos[i] for i in g]].mean(0) for g in groups]
    changed = True
    while changed and len(cents) > 1 and len(good) > chunk:
        changed = False
        C = np.stack(cents); S = C @ C.T; np.fill_diagonal(S, -1)
        a_, b_ = np.unravel_index(np.argmax(S), S.shape)
        if S[a_, b_] >= link:
            groups[a_] += groups[b_]; cents[a_] = E[[pos[x] for x in groups[a_]]].mean(0)
            del groups[b_]; del cents[b_]; changed = True
    c.execute("update faces set cluster=null where person_id is null")
    order = sorted(range(len(groups)), key=lambda k: -len(groups[k]))
    for cid, k in enumerate(order, start=1):
        c.executemany("update faces set cluster=? where id=?", [(cid, f) for f in groups[k]])
    c.commit(); log(f"faces: {len(rows)} unassigned, {len(good)} good -> {len(groups)} clusters ({sum(1 for g in groups if len(g) > 1)} with 2+)")

# ---------------------------------------------------------------- chats to clear (listings, ads, receipts)
CLUTTER = {"property": ["an empty room in a flat for rent", "a bedroom with a bed", "a kitchen", "a bathroom with a toilet",
                        "an empty apartment hallway", "a hotel room"],
           "ad": ["an advertisement poster with text", "a promotional flyer", "a jewellery shop advertisement",
                  "a stock photo of a model", "a product photo for sale", "a sale banner", "an event invitation card"],
           "receipt": ["a screenshot of a payment receipt", "a screenshot of a chat", "a screenshot of a phone screen", "a document with text"],
           "car": ["a photo of a used car for sale"],
           "keep": ["a photo of friends", "a family photo", "a selfie", "people at a party", "a child playing", "a couple",
                    "a travel photo of a landscape", "food on a table", "people at a wedding"]}

def chat_clutter(c, min_clutter=0.7, max_faces=0.2):
    """Flag WhatsApp chats that are mostly property listings, ads/promos, payment screenshots or car-sale photos
    and have few faces. The app shows them as one pile to keep or delete chat by chat."""
    import torch
    from transformers import CLIPModel, CLIPProcessor
    if not os.path.exists(f"{META}/clip.npy"): return
    c.execute("create table if not exists chat_flags(event TEXT PRIMARY KEY, n INT, clutter REAL, faces REAL, kind TEXT, decided TEXT)")
    model = CLIPModel.from_pretrained(CLIP_ID, local_files_only=True).eval(); proc = CLIPProcessor.from_pretrained(CLIP_ID, local_files_only=True)
    labs = [(k, t) for k, v in CLUTTER.items() for t in v]
    with torch.no_grad():
        t = proc(text=[x if x.startswith("a photo") else f"a photo of {x}" for _, x in labs], return_tensors="pt", padding=True)
        T = model.text_projection(model.text_model(input_ids=t["input_ids"], attention_mask=t["attention_mask"]).pooler_output).numpy()
    T /= np.linalg.norm(T, axis=1, keepdims=True)
    E = np.load(f"{META}/clip.npy").astype(np.float32); I = np.load(f"{META}/clip_ids.npy"); pos = {int(x): k for k, x in enumerate(I)}
    c.execute("create table if not exists event_labels(event TEXT PRIMARY KEY, label TEXT)")
    skip = {r[0] for r in c.execute("select event from event_labels")}
    skip |= {r[0] for r in c.execute("select distinct i.event from faces f join items i on i.id=f.item_id where f.person_id is not null")}
    c.execute("delete from chat_flags where decided is null")
    n = 0
    for ev, cnt in c.execute("select event, count(*) from items where status!='trashed' and event like 'WhatsApp/%' "
                             "and event != 'WhatsApp/_Unknown chat' group by event having count(*)>=3").fetchall():
        if ev in skip or c.execute("select 1 from chat_flags where event=?", (ev,)).fetchone(): continue
        rows = c.execute("select id, coalesce(n_faces,0) from items where event=? and status!='trashed'", (ev,)).fetchall()
        ids = [r[0] for r in rows if r[0] in pos]
        if not ids: continue
        cls = [labs[j][0] for j in (E[[pos[i] for i in ids]] @ T.T).argmax(1)]
        clutter = 1 - cls.count("keep") / len(cls); faces = sum(1 for r in rows if r[1] > 0) / len(rows)
        if clutter >= min_clutter and faces < max_faces:
            kind = max((k for k in CLUTTER if k != "keep"), key=cls.count)
            c.execute("insert into chat_flags(event,n,clutter,faces,kind) values(?,?,?,?,?)", (ev, cnt, clutter, faces, kind)); n += 1
    c.commit(); log(f"chats: {n} chats to clear")

# ---------------------------------------------------------------- duplicates + review piles
def groups_and_review(c, ham=10, cos=0.93):
    import imagehash
    E = np.load(f"{META}/clip.npy").astype(np.float32) if os.path.exists(f"{META}/clip.npy") else None
    I = np.load(f"{META}/clip_ids.npy") if E is not None else None
    pos = {int(x): k for k, x in enumerate(I)} if E is not None else {}
    rows = c.execute("select * from items where status!='trashed'").fetchall()
    byid = {r["id"]: r for r in rows}
    parent = {r["id"]: r["id"] for r in rows}
    def find(x):
        while parent[x] != x: parent[x] = parent[parent[x]]; x = parent[x]
        return x
    def union(a, b): parent[find(a)] = find(b)
    exact = {}
    for r in rows:
        if r["md5"]: exact.setdefault(r["md5"], []).append(r["id"])
    for ids in exact.values():
        for x in ids[1:]: union(ids[0], x)
    # near duplicates: photos only, same event, phash close AND clip close
    by_ev = {}
    for r in rows:
        if r["kind"] == "photo" and r["phash"]: by_ev.setdefault(r["event"], []).append(r)
    for ev, rs in by_ev.items():
        H = np.array([int(r["phash"], 16) for r in rs], dtype=np.uint64)
        for a in range(len(rs) - 1):
            x = np.bitwise_xor(H[a + 1:], H[a])
            d = np.unpackbits(x.view(np.uint8).reshape(-1, 8), axis=1).sum(1)
            for off in np.nonzero(d <= ham)[0]:
                ra, rb = rs[a], rs[a + 1 + int(off)]
                if E is not None and ra["id"] in pos and rb["id"] in pos:
                    if float(E[pos[ra["id"]]] @ E[pos[rb["id"]]]) < cos: continue
                ta, tb = ra["taken_at"], rb["taken_at"]
                if ta and tb and ra["date_src"] == "exif" == rb["date_src"]:
                    if abs((datetime.datetime.fromisoformat(ta) - datetime.datetime.fromisoformat(tb)).total_seconds()) > 900: continue
                union(ra["id"], rb["id"])
    comps = {}
    for r in rows: comps.setdefault(find(r["id"]), []).append(r["id"])
    eyes = {}  # item id -> (faces ok, eyes closed, looking away), from eyes.py
    if c.execute("select 1 from sqlite_master where name='face_eyes'").fetchone():
        for iid, ok, cl, aw in c.execute("""select f.item_id, sum(e.state='ok'), sum(e.state='closed'), sum(e.state='away')
                                             from face_eyes e join faces f on f.id=e.face_id group by f.item_id"""):
            eyes[iid] = (ok or 0, cl or 0, aw or 0)
    # reset previous automatic grouping (keep user decisions)
    c.execute("update items set dup_group=null,is_best=0 where reviewed=0")
    c.execute("delete from dup_groups where resolved=0")
    auto_trash = []
    ng = 0
    for ids in comps.values():
        ids = [i for i in ids if not byid[i]["reviewed"]]
        if len(ids) < 2: continue
        # best copy: with people, "everyone's eyes open and facing the camera" counts most (eyes.py);
        # otherwise sharpness. Originals (not WhatsApp/Telegram copies, not "_similar") get a bonus.
        top = max((eyes.get(i, (0, 0, 0))[0] for i in ids), default=0)
        def score(i):
            r = byid[i]; res = min(1, (r["width"] or 0) * (r["height"] or 0) / 12e6)
            orig = 0 if (r["source"] in ("whatsapp", "telegram") or "_similar" in r["path"]) else 1
            if top:
                ok, closed, away = eyes.get(i, (0, 0, 0))
                look = max(0, ok - closed - 0.5 * away) / top
                return look * 0.40 + (r["sharp"] or 0) * 0.30 + res * 0.15 + orig * 0.15
            return (r["sharp"] or 0) * 0.55 + res * 0.25 + orig * 0.20
        ids.sort(key=score, reverse=True)
        all_exact = len({byid[i]["md5"] for i in ids}) == 1
        if all_exact:
            auto_trash += ids[1:]  # identical bytes: keep one, trash the rest (logged, undoable)
            continue
        hs = [imagehash.hex_to_hash(byid[i]["phash"]) for i in ids]
        tight = all(hs[0] - h <= 4 for h in hs)
        gid = c.execute("insert into dup_groups(kind,confident) values('near',?)", (int(tight),)).lastrowid; ng += 1
        for k, i in enumerate(ids):
            c.execute("update items set dup_group=?,is_best=? where id=?", (gid, int(k == 0), i))
            if k > 0: c.execute("update items set status='review',review_reason='dup' where id=? and reviewed=0", (i,))
    # sharpness threshold relative to the library: bottom 12% or absolute < 0.45
    sh = sorted(r["sharp"] for r in rows if r["sharp"] is not None and r["kind"] == "photo")
    thr = min(0.40, sh[int(len(sh) * 0.10)]) if sh else 0.40
    nb = nn = nj = 0
    for r in c.execute("select * from items where status!='trashed' and reviewed=0 and dup_group is null and scene is not null").fetchall():
        reason = None
        if r["junk"] and (r["n_faces"] or 0) == 0: reason = "junk"
        elif r["kind"] == "photo" and (r["sharp"] or 1) < thr: reason = "blurry_only"
        elif not r["has_person"] and (r["n_faces"] or 0) == 0 and r["source"] != "edit": reason = "no_people"
        if reason:
            c.execute("update items set status='review',review_reason=? where id=?", (reason, r["id"]))
            nb += reason == "blurry_only"; nn += reason == "no_people"; nj += reason == "junk"
        else:
            c.execute("update items set status='keep',review_reason=null where id=? and status='review'", (r["id"],))
    # trash exact duplicates (logged so the app's Undo can bring them back)
    trash = os.environ.get("PHOTOLIB_TRASH", os.path.expanduser("~/.Trash"))
    for i in auto_trash:
        src = f"{LIB}/{byid[i]['path']}"; dst = f"{trash}/{os.path.basename(src)}"
        if os.path.exists(dst): dst = f"{trash}/dup_{i}_{os.path.basename(src)}"
        if os.path.exists(src):
            os.rename(src, dst) if os.stat(src).st_dev == os.stat(trash).st_dev else __import__("shutil").move(src, dst)
        c.execute("update items set status='trashed',reviewed=1,review_reason='exact_dup' where id=?", (i,))
        c.execute("insert into log(ts,action,item_id,data) values(?,?,?,?)",
                  (datetime.datetime.now().isoformat(timespec="seconds"), "trash", i, json.dumps({"from": byid[i]["path"], "to": dst, "auto": "exact duplicate"})))
    c.commit()
    log(f"groups: {ng} near-dup groups, {len(auto_trash)} exact dups trashed; review: blurry {nb}, no-people {nn}, junk {nj} (sharp thr {thr:.2f})")

# ---------------------------------------------------------------- questions
def questions(c):
    """(Re)build unanswered questions. Answered/skipped ones are kept."""
    c.execute("delete from questions where answer is null and skipped=0")
    q = []
    # who: unnamed face clusters (2+ faces, or 1 face in small libraries)
    for r in c.execute("select cluster, count(*) n, count(distinct item_id) ni from faces where person_id is null and cluster is not null group by cluster order by n desc").fetchall():
        if r["n"] < 2: continue
        fs = [x[0] for x in c.execute("select id from faces where cluster=? order by score desc limit 8", (r["cluster"],))]
        its = [x[0] for x in c.execute("select distinct item_id from faces where cluster=? limit 8", (r["cluster"],))]
        q.append(("who", str(r["cluster"]), {"cluster": r["cluster"], "faces": fs, "items": its, "count": r["ni"]}, r["ni"] * 2.0))
    # same_person: unnamed cluster close to a named person's centroid
    named = c.execute("select person_id from faces where person_id is not null group by person_id").fetchall()
    if named and os.path.exists(f"{META}/face_emb.npy"):
        E = np.load(f"{META}/face_emb.npy").astype(np.float32); I = np.load(f"{META}/face_ids.npy"); pos = {int(f): k for k, f in enumerate(I)}
        pc = {}
        for (pid,) in named:
            ids = [x[0] for x in c.execute("select id from faces where person_id=?", (pid,)) if x[0] in pos]
            if ids: m = E[[pos[i] for i in ids]].mean(0); pc[pid] = m / np.linalg.norm(m)
        for (cl,) in c.execute("select distinct cluster from faces where person_id is null and cluster is not null").fetchall():
            ids = [x[0] for x in c.execute("select id from faces where cluster=?", (cl,)) if x[0] in pos]
            if not ids: continue
            m = E[[pos[i] for i in ids]].mean(0)
            if len(ids) > 1 and float(m @ m) < 0.45: continue  # a mixed group: never ask to name it all at once
            m /= np.linalg.norm(m)
            best = max(pc.items(), key=lambda kv: float(kv[1] @ m))
            s = float(best[1] @ m)
            if s >= 0.30:
                name = c.execute("select name from people where id=?", (best[0],)).fetchone()[0]
                q.append(("same_person", str(cl), {"cluster": cl, "person_id": best[0], "name": name, "faces": ids[:6], "count": len(ids), "sim": round(s, 2)}, 1000 + s * 100))
    # where: GPS groups per event without a user place
    for r in c.execute("select event, round(lat,2) la, round(lon,2) lo, place, count(*) n from items where lat is not null and status!='trashed' "
                       "and coalesce(place_src,'')!='user' group by event, la, lo order by n desc").fetchall():
        its = [x[0] for x in c.execute("select id from items where event=? and round(lat,2)=? and round(lon,2)=? and status!='trashed'", (r["event"], r["la"], r["lo"]))]
        q.append(("where", f"{r['event']}|{r['la']},{r['lo']}", {"items": its, "sample": its[:6], "lat": r["la"], "lon": r["lo"], "guess": r["place"], "event": r["event"], "count": len(its)}, len(its) * 1.0))
    # when: not asked any more (Yash, 17 Dec) — dates we found (exif/whatsapp/neighbour) are kept as they are
    # what: events whose folder name is not descriptive (album sub-folders like "1.1 Haldi C1" are fine)
    c.execute("create table if not exists event_labels(event TEXT PRIMARY KEY, label TEXT)")
    labelled = {x[0] for x in c.execute("select event from event_labels")}
    for r in c.execute("select event, count(*) n from items where status!='trashed' group by event").fetchall():
        ev = r["event"]
        if ev in labelled: continue
        leaf = ev.split("/")[-1]
        if re.search(r"[A-Za-z]{4,}", leaf) and not re.match(r"^(D\d|\d{8}|IMG|DCIM|Camera|Download)", leaf): continue
        its = [x[0] for x in c.execute("select id from items where event=? and status!='trashed' limit 8", (ev,))]
        q.append(("what", ev, {"event": ev, "sample": its, "count": r["n"], "guess": None}, r["n"] * 0.5))
    c.executemany("insert into questions(kind,ref,payload,priority) values(?,?,?,?)",
                  [(k, ref, json.dumps(p), pr) for k, ref, p, pr in q
                   if not c.execute("select 1 from questions where kind=? and ref=? and (answer is not null or skipped=1)", (k, ref)).fetchone()])
    c.commit()
    from collections import Counter
    log("questions:", dict(Counter(k for k, *_ in q)))

STAGES = ["scan", "meta", "wa_dates", "thumbs", "clip", "faces", "cluster", "neighbours", "groups", "questions", "chats"]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", action="append", help="sub-folder of LIB to scan (default: the whole library)")
    ap.add_argument("--stages", default=",".join(STAGES))
    a = ap.parse_args()
    c = db(); st = a.stages.split(",")
    if "scan" in st: scan(c, a.root or ["."])
    if "meta" in st: meta(c)
    if "wa_dates" in st: wa_dates(c)
    if "thumbs" in st: thumbs_quality(c)
    if "clip" in st: clip_stage(c)
    if "faces" in st: faces_stage(c)
    if "cluster" in st: cluster_faces(c)
    if "neighbours" in st: neighbours(c)
    if "groups" in st: groups_and_review(c)
    if "questions" in st: questions(c)
    if "chats" in st: chat_clutter(c)

if __name__ == "__main__":
    main()
