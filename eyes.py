"""Eyes-open and facing-camera check for faces in photos that sit in duplicate groups.

Free and local: Google MediaPipe Face Landmarker (models/face_landmarker.task) on each face
the face stage already found. Needs Python 3.12 + mediapipe (see .venv-eyes).
Writes table face_eyes(face_id, blink, yaw, pitch, state): state 'ok', 'closed', 'away' or 'small'.
Resumable: faces already checked are skipped.  Usage: .venv-eyes/bin/python eyes.py [--all] [--limit N]
"""
import math, os, sqlite3, sys, time
import numpy as np
from PIL import Image, ImageOps
import pillow_heif
import mediapipe as mp

pillow_heif.register_heif_opener()
HERE = os.path.dirname(os.path.abspath(__file__))
# settings from local.env next to this file (run.sh / run_index.sh also load it), unless already set
for _l in (open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "local.env")).read().splitlines()
           if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "local.env")) else []):
    _k, _, _v = _l.partition("=")
    if _l.strip() and not _l.lstrip().startswith("#") and _v:
        os.environ.setdefault(_k.strip(), os.path.expanduser(_v.strip().strip('"')))
LIB = os.environ.get("PHOTOLIB", os.path.expanduser("~/photo-library"))
DB = f"{LIB}/.library/library.db"
MIN_PX = 40        # faces smaller than this (in a 1600 px image) are too small to judge
BLINK = 0.45       # eyeBlink blendshape above this = eye closed
YAW, PITCH = 30, 25  # degrees: more than this = looking away


def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


def angles(m):
    R = np.asarray(m)[:3, :3]
    yaw = math.degrees(math.atan2(-R[2, 0], math.hypot(R[2, 1], R[2, 2])))
    pitch = math.degrees(math.atan2(R[2, 1], R[2, 2]))
    return yaw, pitch


def main():
    every = "--all" in sys.argv
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else None
    c = sqlite3.connect(DB, timeout=60); c.row_factory = sqlite3.Row
    c.execute("pragma journal_mode=wal")
    c.execute("create table if not exists face_eyes(face_id integer primary key, blink real, yaw real, pitch real, state text)")
    scope = "" if every else ("and i.dup_group in (select id from dup_groups where coalesce(resolved,0)=0) ")
    rows = c.execute(f"""select f.id fid, f.x, f.y, f.w, f.h, i.id iid, i.path from faces f join items i on i.id=f.item_id
                         where i.kind='photo' and i.status!='trashed' {scope}
                         and f.id not in (select face_id from face_eyes) order by i.id""").fetchall()
    by = {}
    for r in rows: by.setdefault((r["iid"], r["path"]), []).append(r)
    items = list(by.items())[:limit] if limit else list(by.items())
    log(f"eyes: {len(items)} photos, {sum(len(v) for _, v in items)} faces")
    V = mp.tasks.vision
    opts = V.FaceLandmarkerOptions(base_options=mp.tasks.BaseOptions(model_asset_path=f"{HERE}/models/face_landmarker.task"),
                                   running_mode=V.RunningMode.IMAGE, num_faces=1, min_face_detection_confidence=0.3,
                                   output_face_blendshapes=True, output_facial_transformation_matrixes=True)
    lm = V.FaceLandmarker.create_from_options(opts)
    t0 = time.time()
    for k, ((iid, path), fs) in enumerate(items):
        try:
            im = ImageOps.exif_transpose(Image.open(f"{LIB}/{path}")).convert("RGB")
            im.thumbnail((2400, 2400))  # same orientation as the face stage; a bit bigger for small faces
            W, H = im.size; s = 1600 / max(W, H)
            for f in fs:
                if f["w"] * W * s < MIN_PX:
                    c.execute("insert or replace into face_eyes values(?,?,?,?,?)", (f["fid"], None, None, None, "small")); continue
                cx, cy, w, h = (f["x"] + f["w"] / 2) * W, (f["y"] + f["h"] / 2) * H, f["w"] * W, f["h"] * H
                m = 0.9 * max(w, h)
                crop = im.crop((int(max(0, cx - m)), int(max(0, cy - m)), int(min(W, cx + m)), int(min(H, cy + m))))
                crop = crop.resize((384, int(384 * crop.height / max(1, crop.width))))
                res = lm.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(np.asarray(crop))))
                if not res.face_landmarks:
                    c.execute("insert or replace into face_eyes values(?,?,?,?,?)", (f["fid"], None, None, None, "small")); continue
                bs = {b.category_name: b.score for b in res.face_blendshapes[0]}
                blink = (bs.get("eyeBlinkLeft", 0) + bs.get("eyeBlinkRight", 0)) / 2
                yaw, pitch = angles(res.facial_transformation_matrixes[0])
                state = "closed" if blink > BLINK else ("away" if abs(yaw) > YAW or abs(pitch) > PITCH else "ok")
                c.execute("insert or replace into face_eyes values(?,?,?,?,?)", (f["fid"], blink, yaw, pitch, state))
        except Exception as e:
            log("skip", path, e)
            for f in fs: c.execute("insert or replace into face_eyes values(?,?,?,?,?)", (f["fid"], None, None, None, "small"))
        if k % 50 == 0:
            c.commit(); log(f"  {k}/{len(items)}  {(time.time() - t0) / (k + 1):.2f}s/photo")
    c.commit()
    log("eyes:", dict(c.execute("select state, count(*) from face_eyes group by state").fetchall()))


if __name__ == "__main__":
    main()
