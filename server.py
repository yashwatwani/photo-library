"""Private photo + video library server. Local only: no external requests.

  uvicorn server:app --host 0.0.0.0 --port 4810
Env: PHOTOLIB=<library root>  PHOTOLIB_TRASH=<trash dir>
"""
import json
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

# settings from local.env next to this file (run.sh / run_index.sh also load it), unless already set
for _l in (open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "local.env")).read().splitlines()
           if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "local.env")) else []):
    _k, _, _v = _l.partition("=")
    if _l.strip() and not _l.lstrip().startswith("#") and _v:
        os.environ.setdefault(_k.strip(), os.path.expanduser(_v.strip().strip('"')))
HERE = Path(__file__).parent
LIB = Path(os.environ.get("PHOTOLIB") or "~/photo-library").expanduser()
LD = LIB / ".library"
DB_PATH = LD / "library.db"
TRASH = Path(os.environ.get("PHOTOLIB_TRASH") or "~/.Trash").expanduser()
CLIP_NAME = "laion/CLIP-ViT-B-32-laion2B-s34B-b79K"
PORT = os.environ.get("PORT", "4810")

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:  # pragma: no cover
    pillow_heif = None
from PIL import Image, ImageOps

mimetypes.add_type("video/quicktime", ".mov")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("image/heic", ".heic")


# ---------------------------------------------------------------- db
@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='event_labels'").fetchone():
            c.execute("CREATE TABLE IF NOT EXISTS event_labels(event TEXT PRIMARY KEY, label TEXT)")  # DB may be rebuilt by the indexer
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def rows(c, sql, p=()):
    return [dict(r) for r in c.execute(sql, p)]


def one(c, sql, p=()):
    r = c.execute(sql, p).fetchone()
    return dict(r) if r else None


def init_db():
    LD.mkdir(parents=True, exist_ok=True)
    with conn() as c:
        c.executescript((HERE / "schema.sql").read_text())  # all CREATE ... IF NOT EXISTS
        c.execute("CREATE TABLE IF NOT EXISTS event_labels(event TEXT PRIMARY KEY, label TEXT)")


def get_token():
    f = LD / "token.txt"
    LD.mkdir(parents=True, exist_ok=True)
    if f.exists() and f.read_text().strip():
        return f.read_text().strip()
    t = secrets.token_urlsafe(12)[:16]
    f.write_text(t)
    return t


init_db()
TOKEN = get_token()

app = FastAPI(title="photo-library")


@app.middleware("http")
async def auth(request: Request, call_next):
    tq = request.query_params.get("t") or ""
    tc = request.cookies.get("t") or ""
    q_ok = secrets.compare_digest(tq, TOKEN)
    # On this Mac itself no token is needed: loopback client, localhost Host header (blocks DNS rebinding),
    # and for changes an Origin that is this app (blocks other websites posting here).
    host = (request.headers.get("host") or "").split(":")[0]
    origin = request.headers.get("origin")
    local = (request.client and request.client.host in ("127.0.0.1", "::1") and host in ("localhost", "127.0.0.1")
             and (request.method in ("GET", "HEAD") or origin is None or origin.split("://")[-1].split(":")[0] in ("localhost", "127.0.0.1")))
    if not (local or q_ok or secrets.compare_digest(tc, TOKEN)):
        return PlainTextResponse("access token required (?t=...)", status_code=401)
    resp = await call_next(request)
    if q_ok and tc != TOKEN:
        resp.set_cookie("t", TOKEN, max_age=3600 * 24 * 365, httponly=True, samesite="lax")
    return resp


@app.on_event("startup")
def banner():
    ip = ""
    try:
        ip = subprocess.run(["ipconfig", "getifaddr", "en0"], capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:
        pass
    print(f"\n  Library: {LIB}\n  Trash:   {TRASH}")
    print(f"  Local:   http://localhost:{PORT}/?t={TOKEN}")
    if ip:
        print(f"  Phone (same Wi-Fi): http://{ip}:{PORT}/?t={TOKEN}\n")


# ---------------------------------------------------------------- helpers
def day_of(ts):
    return (ts or "")[:10]


def safe_ident(s):
    if not re.fullmatch(r"[a-z_]+", s):
        raise ValueError("bad identifier")
    return s


def log(c, action, item_id=None, data=None, batch=None):
    d = dict(data or {})
    d["batch"] = batch
    c.execute("INSERT INTO log(ts,action,item_id,data) VALUES(?,?,?,?)",
              (datetime.now().isoformat(timespec="seconds"), action, item_id, json.dumps(d)))


def new_batch():
    return uuid.uuid4().hex[:10]


def decorate(c, items):
    if not items:
        return []
    ids = [i["id"] for i in items]
    ph = ",".join("?" * len(ids))
    people = {}
    for r in c.execute(f"SELECT DISTINCT f.item_id, p.name FROM faces f JOIN people p ON p.id=f.person_id "
                       f"WHERE f.item_id IN ({ph}) AND p.name IS NOT NULL", ids):
        people.setdefault(r["item_id"], []).append(r["name"])
    out = []
    for i in items:
        out.append({
            "id": i["id"], "kind": i["kind"], "thumb": f"/thumb/{i['id']}", "taken_at": i["taken_at"],
            "event": i["event"], "event_label": i.get("event_label"), "place": i["place"],
            "people": people.get(i["id"], []), "n_faces": i["n_faces"] or 0, "duration": i["duration"],
            "status": i["status"], "review_reason": i["review_reason"], "width": i["width"], "height": i["height"],
            **({"score": i["score"]} if "score" in i else {}),
        })
    return out


SEL = "SELECT i.*, el.label AS event_label FROM items i LEFT JOIN event_labels el ON el.event=i.event"


def build_where(f):
    w, p = [], []
    st = f.get("status")
    if st == "all":
        pass
    elif st:
        w.append("i.status=?"); p.append(st)
    else:
        w.append("COALESCE(i.status,'keep')!='trashed'")
    if f.get("event"):
        w.append("i.event=?"); p.append(f["event"])
    for pid in [x for x in str(f.get("person") or "").split(",") if x.strip()]:
        w.append("EXISTS(SELECT 1 FROM faces f WHERE f.item_id=i.id AND f.person_id=?)"); p.append(int(pid))
    if f.get("cluster") not in (None, ""):
        w.append("EXISTS(SELECT 1 FROM faces f WHERE f.item_id=i.id AND f.cluster=? AND f.person_id IS NULL)"); p.append(int(f["cluster"]))
    if f.get("place"):
        w.append("i.place=?"); p.append(f["place"])
    if f.get("kind"):
        w.append("i.kind=?"); p.append(f["kind"])
    if f.get("source"):
        w.append("i.source=?"); p.append(f["source"])
    if f.get("album") in ALBUMS:
        w.append("(" + ALBUMS[f["album"]][2] + ")")
    if f.get("date_from"):
        w.append("substr(i.taken_at,1,10)>=?"); p.append(f["date_from"])
    if f.get("date_to"):
        w.append("substr(i.taken_at,1,10)<=?"); p.append(f["date_to"])
    if f.get("year"):
        w.append("substr(i.taken_at,1,4)=?"); p.append(f"{int(f['year']):04d}")
    if f.get("month"):
        w.append("substr(i.taken_at,6,2)=?"); p.append(f"{int(f['month']):02d}")
    if f.get("day"):
        w.append("substr(i.taken_at,9,2)=?"); p.append(f"{int(f['day']):02d}")
    hf = f.get("has_faces")
    if hf not in (None, ""):
        w.append("i.n_faces>0" if str(hf).lower() in ("1", "true", "yes") else "COALESCE(i.n_faces,0)=0")
    return (" WHERE " + " AND ".join(w)) if w else "", p


FILTER_KEYS = ("event", "person", "cluster", "place", "kind", "source", "album", "date_from", "date_to", "status", "has_faces", "year", "month", "day")


def filters_from(request: Request):
    return {k: request.query_params.get(k) for k in FILTER_KEYS if request.query_params.get(k) not in (None, "")}


def order_sql(sort):
    by = {"event": "i.event, i.taken_at", "place": "i.place IS NULL, i.place, i.taken_at DESC",
          "size": "i.bytes DESC", "faces": "COALESCE(i.n_faces,0) DESC, i.taken_at DESC"}.get(sort)
    if by:
        return f" ORDER BY {by}, i.id"
    return " ORDER BY i.taken_at IS NULL, i.taken_at " + ("DESC" if sort == "desc" else "ASC") + ", i.id"


# ---------------------------------------------------------------- files
@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html", headers={"Cache-Control": "no-store"})


def item_row(item_id):
    with conn() as c:
        r = one(c, "SELECT * FROM items WHERE id=?", (item_id,))
    if not r:
        raise HTTPException(404, "no such item")
    return r


def make_thumb(r, dest):
    if r["kind"] != "photo":
        return False
    src = LIB / r["path"]
    if not src.exists():
        return False
    try:
        im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
        im.thumbnail((512, 512))
        dest.parent.mkdir(parents=True, exist_ok=True)
        im.save(dest, quality=80)
        return True
    except Exception:
        return False


@app.get("/thumb/{item_id}")
def thumb(item_id: int):
    r = item_row(item_id)
    f = LD / (r["thumb"] or f"thumbs/{item_id}.jpg")
    if not f.exists() and not make_thumb(r, LD / f"thumbs/{item_id}.jpg"):
        raise HTTPException(404, "no thumb")
    f = f if f.exists() else LD / f"thumbs/{item_id}.jpg"
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.get("/face/{face_id}")
def face(face_id: int):
    with conn() as c:
        r = one(c, "SELECT crop FROM faces WHERE id=?", (face_id,))
    f = LD / ((r or {}).get("crop") or f"faces/{face_id}.jpg")
    if not r or not f.exists():
        raise HTTPException(404, "no face crop")
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.get("/full/{item_id}")
def full(item_id: int):
    r = item_row(item_id)
    f = LIB / r["path"]
    if not f.exists():
        raise HTTPException(404, "file missing (trashed?)")
    ext = f.suffix.lower()
    if r["kind"] == "photo" and ext in (".heic", ".heif"):
        cache = LD / "full_cache" / f"{item_id}.jpg"
        if not cache.exists():
            cache.parent.mkdir(parents=True, exist_ok=True)
            im = ImageOps.exif_transpose(Image.open(f)).convert("RGB")
            im.save(cache, quality=90)
        return FileResponse(cache, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})
    mt = mimetypes.guess_type(str(f))[0] or ("video/mp4" if r["kind"] == "video" else "application/octet-stream")
    return FileResponse(f, media_type=mt, headers={"Cache-Control": "max-age=86400"})  # Range handled by Starlette


# ---------------------------------------------------------------- stats / lists
@app.get("/api/stats")
def stats():
    with conn() as c:
        s = {"items": one(c, "SELECT COUNT(*) n FROM items")["n"]}
        s["photos"] = one(c, "SELECT COUNT(*) n FROM items WHERE kind='photo' AND status!='trashed'")["n"]
        s["videos"] = one(c, "SELECT COUNT(*) n FROM items WHERE kind='video' AND status!='trashed'")["n"]
        s["by_status"] = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM items GROUP BY status")}
        rv = {r["review_reason"]: r["n"] for r in c.execute(
            "SELECT review_reason, COUNT(*) n FROM items WHERE status='review' AND reviewed=0 GROUP BY review_reason")}
        rv["dups"] = len(dup_group_ids(c))
        if one(c, "SELECT 1 x FROM sqlite_master WHERE name='chat_flags'"):
            rv["chats"] = one(c, """SELECT COUNT(*) n FROM chat_flags f WHERE f.decided IS NULL
                                    AND EXISTS(SELECT 1 FROM items i WHERE i.event=f.event AND i.status!='trashed')""")["n"]
        s["review"] = rv
        s["questions"] = {r["kind"]: r["n"] for r in c.execute(
            "SELECT kind, COUNT(*) n FROM questions WHERE answer IS NULL AND COALESCE(skipped,0)=0 GROUP BY kind")}
        s["people_named"] = one(c, "SELECT COUNT(*) n FROM people WHERE name IS NOT NULL")["n"]
    return s


@app.get("/api/items")
def items(request: Request, sort: str = "asc", limit: int = 120, offset: int = 0):
    where, p = build_where(filters_from(request))
    with conn() as c:
        total = one(c, f"SELECT COUNT(*) n FROM items i{where}", p)["n"]
        rs = rows(c, f"{SEL}{where}{order_sql(sort)} LIMIT ? OFFSET ?", p + [min(limit, 1000), offset])
        return {"total": total, "items": decorate(c, rs)}


@app.get("/api/events")
def events():
    with conn() as c:
        rs = rows(c, """SELECT i.event, COUNT(*) n, MIN(i.taken_at) first, MAX(i.taken_at) last, el.label,
                        (SELECT x.id FROM items x WHERE x.event=i.event AND x.status!='trashed'
                          ORDER BY x.kind='video', x.taken_at IS NULL, x.taken_at LIMIT 1) cover
                        FROM items i LEFT JOIN event_labels el ON el.event=i.event
                        WHERE i.status!='trashed' AND i.event IS NOT NULL GROUP BY i.event ORDER BY first DESC""")
    return [{"event": r["event"], "label": r["label"], "count": r["n"], "first": r["first"], "last": r["last"],
             "cover": f"/thumb/{r['cover']}" if r["cover"] else None} for r in rs]


# smart albums: key -> (title, subtitle, SQL condition on items i)
ALBUMS = {
    "documents": ("Documents & IDs", "Scans, bills, receipts, ID cards, QR codes", "i.junk='document'"),
    "screenshots": ("Screenshots", "Phone and chat screenshots", "i.junk='screenshot'"),
    "forwards": ("WhatsApp forwards", "Memes, good-morning images, stickers", "i.junk IN ('meme','greeting','sticker')"),
    "accidental": ("Accidental shots", "Pocket, floor, black or blank photos", "i.junk='accidental'"),
    "blurry": ("Blurry", "Out-of-focus or shaky", "i.kind='photo' AND i.sharp IS NOT NULL AND i.sharp<0.40"),
    "selfies": ("Selfies", "", "i.scene LIKE '[\"a selfie\"%' AND i.junk IS NULL"),
    "groups": ("Group photos", "Family and friends together", "COALESCE(i.n_faces,0)>=4 AND i.kind='photo'"),
    "videos": ("Videos", "", "i.kind='video'"),
    "nodate": ("No date", "Answer the date questions to fix these", "i.taken_at IS NULL OR i.date_src='neighbour'"),
}


@app.get("/api/albums")
def albums():
    out = []
    with conn() as c:
        for k, (t, sub, cond) in ALBUMS.items():
            r = one(c, f"SELECT COUNT(*) n, MAX(i.id) cover FROM items i WHERE i.status!='trashed' AND ({cond})")
            cov = one(c, f"SELECT i.id FROM items i WHERE i.status!='trashed' AND ({cond}) ORDER BY i.taken_at DESC LIMIT 1")
            out.append({"key": k, "title": t, "sub": sub, "count": r["n"], "cover": f"/thumb/{cov['id']}" if cov else None})
    return out


@app.get("/api/facets")
def facets():
    """Values for the Photos filter menus."""
    with conn() as c:
        ok = "status!='trashed'"
        years = rows(c, f"SELECT substr(taken_at,1,4) y, COUNT(*) n FROM items WHERE {ok} AND taken_at IS NOT NULL GROUP BY y ORDER BY y DESC")
        srcs = rows(c, f"SELECT source s, COUNT(*) n FROM items WHERE {ok} GROUP BY s ORDER BY n DESC")
    return {"years": [{"year": r["y"], "count": r["n"]} for r in years], "sources": [{"source": r["s"], "count": r["n"]} for r in srcs]}


@app.get("/api/places")
def places():
    with conn() as c:
        rs = rows(c, "SELECT place, COUNT(*) n FROM items WHERE place IS NOT NULL AND place!='' AND status!='trashed' "
                     "GROUP BY place ORDER BY n DESC")
    return [{"place": r["place"], "count": r["n"]} for r in rs]


@app.get("/api/people")
def people():
    out = []
    with conn() as c:
        for r in rows(c, """SELECT p.id, p.name, p.cover_face,
                 (SELECT COUNT(DISTINCT f.item_id) FROM faces f JOIN items i ON i.id=f.item_id
                    WHERE f.person_id=p.id AND i.status!='trashed') n,
                 (SELECT f.id FROM faces f WHERE f.person_id=p.id ORDER BY f.score DESC LIMIT 1) best
                 FROM people p WHERE p.name IS NOT NULL ORDER BY n DESC, p.name"""):
            cf = r["cover_face"] or r["best"]
            out.append({"type": "person", "id": r["id"], "name": r["name"], "count": r["n"], "face": f"/face/{cf}" if cf else None})
        for r in rows(c, """SELECT f.cluster, COUNT(DISTINCT f.item_id) n, (SELECT g.id FROM faces g WHERE g.cluster=f.cluster
                 AND g.person_id IS NULL ORDER BY g.score DESC LIMIT 1) best
                 FROM faces f WHERE f.person_id IS NULL AND f.cluster IS NOT NULL GROUP BY f.cluster ORDER BY n DESC"""):
            out.append({"type": "cluster", "cluster": r["cluster"], "name": None, "count": r["n"],
                        "face": f"/face/{r['best']}" if r["best"] else None})
    return out


@app.get("/api/people/names")
def people_names():
    with conn() as c:
        return [r["name"] for r in c.execute("SELECT name FROM people WHERE name IS NOT NULL ORDER BY name")]


# ---------------------------------------------------------------- item detail
@app.get("/api/item/{item_id}")
def item_detail(item_id: int):
    with conn() as c:
        r = one(c, f"{SEL} WHERE i.id=?", (item_id,))
        if not r:
            raise HTTPException(404, "no such item")
        fs = rows(c, "SELECT f.*, p.name FROM faces f LEFT JOIN people p ON p.id=f.person_id WHERE f.item_id=? ORDER BY f.x", (item_id,))
        sib = []
        if r["dup_group"]:
            sib = rows(c, "SELECT id, taken_at, width, height, bytes, sharp, is_best, status FROM items WHERE dup_group=? AND id!=?",
                       (r["dup_group"], item_id))
        for s in sib:
            s["thumb"] = f"/thumb/{s['id']}"
        try:
            r["scene"] = json.loads(r["scene"]) if r["scene"] else []
        except Exception:
            r["scene"] = []
        r["thumb"] = f"/thumb/{item_id}"
        r["full"] = f"/full/{item_id}"
        r["faces"] = [{"id": f["id"], "x": f["x"], "y": f["y"], "w": f["w"], "h": f["h"], "person_id": f["person_id"],
                       "name": f["name"], "confirmed": f["confirmed"], "cluster": f["cluster"], "crop": f"/face/{f['id']}"} for f in fs]
        r["people"] = sorted({f["name"] for f in fs if f["name"]})
        r["siblings"] = sib
    return r


# ---------------------------------------------------------------- search
MONTH_RE = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
FULL_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
STOP = set("a an the at in on of with and for to from by is was my our me we us photo photos pic pics picture pictures video videos".split())


def month_num(s):
    return [i for i, m in enumerate(FULL_MONTHS, 1) if m.startswith(s[:3])][0]


def parse_dates(q):
    f = {}
    m = re.search(r"\b(20\d\d|19\d\d)-(\d\d)(?:-(\d\d))?\b", q)
    if m:
        f["year"], f["month"] = m.group(1), m.group(2)
        if m.group(3):
            f["day"] = m.group(3)
        return f, (q[:m.start()] + " " + q[m.end():])
    m = re.search(rf"\b{MONTH_RE}\b\s+(\d{{4}})\b", q)
    if m:
        f["month"], f["year"] = month_num(m.group(1)), m.group(2)
        return f, (q[:m.start()] + " " + q[m.end():])
    m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{MONTH_RE}\b(?:\s+(\d{{4}}))?", q)
    if m:
        f["day"], f["month"] = m.group(1), month_num(m.group(2))
        if m.group(3):
            f["year"] = m.group(3)
        return f, (q[:m.start()] + " " + q[m.end():])
    m = re.search(rf"\b{MONTH_RE}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", q)
    if m:
        f["month"], f["day"] = month_num(m.group(1)), m.group(2)
        return f, (q[:m.start()] + " " + q[m.end():])
    m = re.search(r"\b(?:january|february|march|april|june|july|august|september|october|november|december)\b", q)
    if m:
        f["month"] = month_num(m.group(0))
        q = q[:m.start()] + " " + q[m.end():]
    m = re.search(r"\b(20\d\d)\b", q)
    if m:
        f["year"] = m.group(1)
        q = q[:m.start()] + " " + q[m.end():]
    return f, q


_clip = {"model": None, "proc": None, "emb": None, "ids": None, "mtime": None, "text": {}}
_clip_lock = threading.Lock()


def clip_text_vec(text):
    if os.environ.get("PHOTOLIB_CLIP_FAKE"):  # dev/test only: deterministic random vector, no model needed
        rng = np.random.default_rng(abs(hash(text)) % (2 ** 32))
        v = rng.standard_normal(512).astype(np.float32)
        return v / np.linalg.norm(v)
    with _clip_lock:
        if _clip["model"] is None:
            if _clip.get("fail") and time.time() - _clip["fail"][0] < 120:
                raise RuntimeError(_clip["fail"][1])
            try:
                import torch  # noqa
                from transformers import CLIPModel, CLIPProcessor
                _clip["model"] = CLIPModel.from_pretrained(CLIP_NAME, local_files_only=True).eval()
                _clip["proc"] = CLIPProcessor.from_pretrained(CLIP_NAME, local_files_only=True)
            except Exception as e:
                _clip["fail"] = (time.time(), f"{type(e).__name__}: {e}")
                raise
        if text in _clip["text"]:
            return _clip["text"][text]
        import torch
        with torch.no_grad():
            x = _clip["proc"](text=[text], return_tensors="pt", padding=True)
            m = _clip["model"]
            e = m.text_projection(m.text_model(input_ids=x["input_ids"], attention_mask=x["attention_mask"]).pooler_output)
            e = torch.nn.functional.normalize(e, dim=-1)[0].numpy().astype(np.float32)
        if len(_clip["text"]) > 200:
            _clip["text"].clear()
        _clip["text"][text] = e
        return e


def clip_index():
    f, fi = LD / "clip.npy", LD / "clip_ids.npy"
    if not f.exists() or not fi.exists():
        return None, None
    mt = (f.stat().st_mtime, fi.stat().st_mtime)
    if _clip["mtime"] != mt:
        _clip["emb"] = np.load(f).astype(np.float32)
        _clip["ids"] = np.load(fi)
        _clip["mtime"] = mt
    return _clip["emb"], _clip["ids"]


@app.get("/api/search")
def search(request: Request, q: str = "", limit: int = 200):
    filters = filters_from(request)
    ql = q.lower().strip()
    parsed = {"people": [], "dates": {}, "text": ""}
    with conn() as c:
        ppl = rows(c, "SELECT id, name FROM people WHERE name IS NOT NULL")
        # person names in the query
        pre = " " + re.sub(r"[^\w' -]", " ", ql) + " "
        found = []
        firsts = {}
        for p in ppl:
            firsts.setdefault(p["name"].lower().split()[0], []).append(p)
        for p in sorted(ppl, key=lambda p: -len(p["name"])):
            nm = p["name"].lower()
            if re.search(rf"(?<!\w){re.escape(nm)}(?!\w)", pre):
                found.append(p); pre = re.sub(rf"(?<!\w){re.escape(nm)}(?!\w)", " ", pre)
        for fw, lst in firsts.items():
            if len(lst) == 1 and lst[0] not in found and re.search(rf"(?<!\w){re.escape(fw)}(?!\w)", pre):
                found.append(lst[0]); pre = re.sub(rf"(?<!\w){re.escape(fw)}(?!\w)", " ", pre)
        if found:
            existing = [x for x in str(filters.get("person") or "").split(",") if x]
            filters["person"] = ",".join(existing + [str(p["id"]) for p in found])
            parsed["people"] = [p["name"] for p in found]
        dfil, pre = parse_dates(pre)
        for k, v in dfil.items():
            filters.setdefault(k, v)
        parsed["dates"] = dfil
        words = [w for w in re.findall(r"[\w']+", pre) if w not in STOP and len(w) > 1]
        text = " ".join(words)
        parsed["text"] = text

        where, p = build_where(filters)
        allowed = [r["id"] for r in c.execute(f"SELECT i.id FROM items i{where}", p)]
        if not allowed:
            return {"total": 0, "items": [], "parsed": parsed}
        scores = {}
        emb, ids = clip_index()
        clip_used = False
        parsed["clip"] = emb is not None
        if words and emb is not None:
            mask = np.isin(ids, np.array(allowed))
            tv = None
            if mask.any():
                try:
                    tv = clip_text_vec(text)
                except Exception as e:  # model not available locally: fall back to metadata-only search
                    parsed["clip"] = False
                    parsed["clip_error"] = f"{type(e).__name__}: {str(e)[:160]}"
            if tv is not None:
                sims = emb[mask] @ tv
                sub = ids[mask]
                top = np.argsort(-sims)[:200]
                scores = {int(sub[i]): float(sims[i]) for i in top}
                clip_used = True
        # metadata word matches -> boost
        boost = {}
        if words:
            allowed_set = set(allowed)
            for w in words:
                like = f"%{w}%"
                for r in c.execute("""SELECT i.id FROM items i LEFT JOIN event_labels el ON el.event=i.event
                        WHERE i.place LIKE ? OR i.event LIKE ? OR el.label LIKE ? OR i.scene LIKE ? OR i.caption LIKE ?
                        OR i.junk LIKE ? OR i.source LIKE ? OR i.kind=?""", (like, like, like, like, like, like, like, w.rstrip("s"))):
                    if r["id"] in allowed_set:
                        boost[r["id"]] = boost.get(r["id"], 0) + 0.15
        if words:
            cand = set(scores) | set(boost)
            for i in cand:
                scores[i] = scores.get(i, 0.0) + boost.get(i, 0.0)
            if not clip_used:
                cand = set(boost)
            order = sorted(cand, key=lambda i: -scores[i])[:limit]
            by = {}
            if order:
                ph = ",".join("?" * len(order))
                by = {r["id"]: r for r in rows(c, f"{SEL} WHERE i.id IN ({ph})", order)}
            res = []
            for i in order:
                r = by[i]; r["score"] = round(scores[i], 4); res.append(r)
        else:
            res = rows(c, f"{SEL}{where}{order_sql(request.query_params.get('sort') or 'asc')} LIMIT ?", p + [limit])
        return {"total": len(res), "items": decorate(c, res), "parsed": parsed}


# ---------------------------------------------------------------- undo machinery
def apply_ops_reverse(c, ops):
    for op in reversed(ops):
        k = op["op"]
        if k == "set":
            t = safe_ident(op["t"])
            cols = op["cols"]
            sets = ",".join(f"{safe_ident(x)}=?" for x in cols)
            c.execute(f"UPDATE {t} SET {sets} WHERE id=?", list(cols.values()) + [op["id"]])
        elif k == "delete":
            c.execute(f"DELETE FROM {safe_ident(op['t'])} WHERE id=?", (op["id"],))
        elif k == "insert":
            row = op["row"]
            c.execute(f"INSERT OR REPLACE INTO {safe_ident(op['t'])}({','.join(safe_ident(x) for x in row)}) VALUES({','.join('?' * len(row))})",
                      list(row.values()))
        elif k == "label":
            if op["prev"] is None:
                c.execute("DELETE FROM event_labels WHERE event=?", (op["event"],))
            else:
                c.execute("INSERT OR REPLACE INTO event_labels(event,label) VALUES(?,?)", (op["event"], op["prev"]))
        elif k == "move":
            src, dst = Path(op["trash"]), Path(op["from"])
            if src.exists() and not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))


def set_op(t, id_, cols):
    return {"op": "set", "t": t, "id": id_, "cols": cols}


@app.post("/api/undo")
def undo():
    with conn() as c:
        last = one(c, "SELECT * FROM log WHERE undone=0 ORDER BY id DESC LIMIT 1")
        if not last:
            return {"ok": False, "message": "nothing to undo"}
        d = json.loads(last["data"] or "{}")
        batch = d.get("batch")
        group = [last]
        if batch:
            group = rows(c, "SELECT * FROM log WHERE undone=0 ORDER BY id DESC")
            group = [g for g in group if json.loads(g["data"] or "{}").get("batch") == batch]
        names = []
        for g in group:  # newest first
            gd = json.loads(g["data"] or "{}")
            apply_ops_reverse(c, gd.get("ops", []))
            c.execute("UPDATE log SET undone=1 WHERE id=?", (g["id"],))
            names.append(g["action"])
    return {"ok": True, "undone": names, "n": len(group), "message": f"undid {last['action']}" + (f" (+{len(group)-1} more)" if len(group) > 1 else "")}


@app.get("/api/log/last")
def log_last():
    with conn() as c:
        r = one(c, "SELECT id, action, ts FROM log WHERE undone=0 ORDER BY id DESC LIMIT 1")
    return r or {}


# ---------------------------------------------------------------- keep / delete
def do_keep(c, item_id, batch):
    r = one(c, "SELECT status, reviewed FROM items WHERE id=?", (item_id,))
    if not r:
        raise HTTPException(404, "no such item")
    c.execute("UPDATE items SET reviewed=1, status='keep' WHERE id=?", (item_id,))
    log(c, "keep", item_id, {"ops": [set_op("items", item_id, {"status": r["status"], "reviewed": r["reviewed"]})]}, batch)


def unique_trash_path(name):
    TRASH.mkdir(parents=True, exist_ok=True)
    dest = TRASH / name
    stem, suf, n = dest.stem, dest.suffix, 1
    while dest.exists():
        dest = TRASH / f"{stem} ({n}){suf}"; n += 1
    return dest


def do_delete(c, item_id, batch):
    r = one(c, "SELECT path, status, reviewed FROM items WHERE id=?", (item_id,))
    if not r:
        raise HTTPException(404, "no such item")
    ops = []
    src = LIB / r["path"]
    if r["status"] != "trashed" and src.exists():
        dest = unique_trash_path(src.name)
        shutil.move(str(src), str(dest))
        ops.append({"op": "move", "from": str(src), "trash": str(dest)})
    ops.append(set_op("items", item_id, {"status": r["status"], "reviewed": r["reviewed"]}))
    c.execute("UPDATE items SET status='trashed', reviewed=1 WHERE id=?", (item_id,))
    log(c, "delete", item_id, {"path": str(src), "ops": ops}, batch)


@app.post("/api/items/{item_id}/keep")
def keep(item_id: int):
    with conn() as c:
        do_keep(c, item_id, new_batch())
    return {"ok": True}


@app.post("/api/items/{item_id}/delete")
def delete(item_id: int):
    with conn() as c:
        do_delete(c, item_id, new_batch())
    return {"ok": True, "trash": str(TRASH)}


class IdList(BaseModel):
    ids: List[int]


@app.post("/api/items/delete_many")
def delete_many(b: IdList):
    bt = new_batch()
    with conn() as c:
        for i in b.ids:
            do_delete(c, i, bt)
    return {"ok": True, "n": len(b.ids), "trash": str(TRASH)}


class EventList(BaseModel):
    events: List[str]


@app.post("/api/events/delete")
def delete_events(b: EventList):
    """Move every item of the given events (folders/chats) to the Trash, as one undo batch."""
    bt = new_batch(); n = 0
    with conn() as c:
        for ev in b.events:
            for (i,) in c.execute("SELECT id FROM items WHERE event=? AND status!='trashed'", (ev,)).fetchall():
                do_delete(c, i, bt); n += 1
    return {"ok": True, "n": n, "trash": str(TRASH)}


@app.post("/api/items/keep_many")
def keep_many(b: IdList):
    bt = new_batch()
    with conn() as c:
        for i in b.ids:
            do_keep(c, i, bt)
    return {"ok": True, "n": len(b.ids)}


# ---------------------------------------------------------------- review
def dup_group_ids(c, kind=""):
    k = " AND i.kind=?" if kind in ("photo", "video") else ""
    return [r["dup_group"] for r in c.execute(
        f"""SELECT i.dup_group FROM items i JOIN dup_groups g ON g.id=i.dup_group
           WHERE COALESCE(g.resolved,0)=0 AND i.status!='trashed'{k} GROUP BY i.dup_group HAVING COUNT(*)>=2 ORDER BY i.dup_group""",
        (kind,) if k else ())]


@app.get("/api/review/dups")
def review_dups(limit: int = 30, offset: int = 0, kind: str = ""):
    with conn() as c:
        gids = dup_group_ids(c, kind)
        out = []
        has_eyes = bool(one(c, "SELECT 1 x FROM sqlite_master WHERE name='face_eyes'"))
        for gid in gids[offset:offset + limit]:
            g = one(c, "SELECT * FROM dup_groups WHERE id=?", (gid,))
            its = rows(c, "SELECT id, width, height, bytes, sharp, taken_at, is_best, status, source FROM items WHERE dup_group=? "
                          "AND status!='trashed' ORDER BY is_best DESC, taken_at", (gid,))
            if has_eyes:
                for i in its:
                    e = one(c, """SELECT SUM(e.state='ok') ok, SUM(e.state='closed') closed, SUM(e.state='away') away
                                  FROM face_eyes e JOIN faces f ON f.id=e.face_id WHERE f.item_id=?""", (i["id"],))
                    i["eyes"] = {k: e[k] or 0 for k in ("ok", "closed", "away")}
            for i in its:
                i["thumb"] = f"/thumb/{i['id']}"
            out.append({"group": gid, "confident": bool(g["confident"]), "kind": g["kind"], "items": its})
        return {"total": len(gids), "groups": out}


@app.get("/api/review/{reason}")
def review(reason: str, limit: int = 200, offset: int = 0, kind: str = ""):
    if reason == "chats":  # declared further down; this route is matched first
        return review_chats()
    if reason not in ("blurry_only", "no_people", "junk"):
        raise HTTPException(404, "unknown reason")
    k, kp = ((" AND i.kind=?", (kind,)) if kind in ("photo", "video") else ("", ()))
    with conn() as c:
        total = one(c, f"SELECT COUNT(*) n FROM items i WHERE i.status='review' AND i.review_reason=? AND i.reviewed=0{k}", (reason,) + kp)["n"]
        rs = rows(c, f"{SEL} WHERE i.status='review' AND i.review_reason=? AND i.reviewed=0{k} ORDER BY i.taken_at IS NULL, i.taken_at, i.id LIMIT ? OFFSET ?",
                  (reason,) + kp + (limit, offset))
        items_ = decorate(c, rs)
        for it, r in zip(items_, rs):
            it["junk"] = r["junk"]; it["sharp"] = r["sharp"]
        return {"total": total, "items": items_}


class PileAll(BaseModel):
    action: str
    kind: str = ""


@app.post("/api/review/{reason}/all")
def review_all(reason: str, b: PileAll):
    """Delete or keep every undecided item in a review pile, as one undo batch."""
    if reason not in ("blurry_only", "no_people", "junk") or b.action not in ("delete", "keep"):
        raise HTTPException(400, "bad request")
    bt = new_batch()
    with conn() as c:
        k, kp = ((" AND kind=?", (b.kind,)) if b.kind in ("photo", "video") else ("", ()))
        ids = [r[0] for r in c.execute(f"SELECT id FROM items WHERE status='review' AND review_reason=? AND reviewed=0{k}", (reason,) + kp).fetchall()]
        for i in ids:
            (do_delete if b.action == "delete" else do_keep)(c, i, bt)
    return {"ok": True, "n": len(ids)}


CHAT_KINDS = {"property": "Property / room listings", "ad": "Ads & promotions", "receipt": "Payments & screenshots", "car": "Car-sale photos"}


@app.get("/api/review/chats")
def review_chats():
    """WhatsApp chats that are mostly listings, ads or receipts (indexer stage 'chats'), with a few sample photos."""
    with conn() as c:
        if not one(c, "SELECT 1 x FROM sqlite_master WHERE name='chat_flags'"):
            return {"chats": []}
        out = []
        for f in rows(c, """SELECT f.event, f.kind, f.clutter, f.faces, COUNT(i.id) n FROM chat_flags f JOIN items i ON i.event=f.event
                            AND i.status!='trashed' WHERE f.decided IS NULL GROUP BY f.event ORDER BY n DESC"""):
            f["reason"] = CHAT_KINDS.get(f["kind"], f["kind"])
            f["saved"] = not re.fullmatch(r"WhatsApp/[0-9+\- ]+", f["event"])
            f["thumbs"] = [f"/thumb/{r['id']}" for r in rows(c, "SELECT id FROM items WHERE event=? AND status!='trashed' ORDER BY RANDOM() LIMIT 6", (f["event"],))]
            out.append(f)
        return {"chats": out}


@app.post("/api/review/chats/keep")
def review_chats_keep(b: EventList):
    with conn() as c:
        for ev in b.events:
            c.execute("UPDATE chat_flags SET decided='keep' WHERE event=?", (ev,))
    return {"ok": True, "n": len(b.events)}


class Resolve(BaseModel):
    keep: List[int] = []
    delete: List[int] = []


def resolve_group(c, gid, keep_ids, delete_ids, bt):
    g = one(c, "SELECT * FROM dup_groups WHERE id=?", (gid,))
    if not g:
        raise HTTPException(404, "no such group")
    members = {r["id"] for r in c.execute("SELECT id FROM items WHERE dup_group=?", (gid,))}
    if not set(keep_ids + delete_ids) <= members:
        raise HTTPException(400, "ids not in group")
    for i in keep_ids:
        do_keep(c, i, bt)
    for i in delete_ids:
        do_delete(c, i, bt)
    c.execute("UPDATE dup_groups SET resolved=1 WHERE id=?", (gid,))
    log(c, "dup_resolve", None, {"gid": gid, "ops": [set_op("dup_groups", gid, {"resolved": g["resolved"]})]}, bt)


class ResolveMany(BaseModel):
    groups: List[dict]


@app.post("/api/dups/resolve_many")
def resolve_many(b: ResolveMany):
    """Resolve many duplicate groups at once (one undo batch). Each entry: {group, keep:[ids], delete:[ids]}."""
    bt = new_batch()
    with conn() as c:
        for g in b.groups:
            if not g.get("keep"):
                raise HTTPException(400, "each group must keep at least one")
            resolve_group(c, int(g["group"]), [int(x) for x in g["keep"]], [int(x) for x in g.get("delete", [])], bt)
    return {"ok": True, "n": len(b.groups)}


@app.post("/api/dups/{gid}/keep_only/{item_id}")
def dups_keep_only(gid: int, item_id: int):
    with conn() as c:
        members = [r["id"] for r in c.execute("SELECT id FROM items WHERE dup_group=? AND status!='trashed'", (gid,))]
        if item_id not in members:
            raise HTTPException(400, "item not in group")
        resolve_group(c, gid, [item_id], [i for i in members if i != item_id], new_batch())
    return {"ok": True}


@app.post("/api/dups/{gid}/resolve")
def dups_resolve(gid: int, b: Resolve):
    with conn() as c:
        resolve_group(c, gid, b.keep, b.delete, new_batch())
    return {"ok": True, "trash": str(TRASH)}


# ---------------------------------------------------------------- people / faces
def get_or_create_person(c, name, ops):
    name = name.strip()
    r = one(c, "SELECT id FROM people WHERE lower(name)=lower(?)", (name,))
    if r:
        return r["id"], False
    cur = c.execute("INSERT INTO people(name) VALUES(?)", (name,))
    ops.append({"op": "delete", "t": "people", "id": cur.lastrowid})
    return cur.lastrowid, True


def assign_faces(c, face_ids, pid, ops):
    for fid in face_ids:
        r = one(c, "SELECT person_id, confirmed FROM faces WHERE id=?", (fid,))
        if r is None:
            continue
        ops.append(set_op("faces", fid, {"person_id": r["person_id"], "confirmed": r["confirmed"]}))
        c.execute("UPDATE faces SET person_id=?, confirmed=? WHERE id=?", (pid, 1 if pid else 0, fid))
    p = one(c, "SELECT cover_face FROM people WHERE id=?", (pid,)) if pid else None
    if p is not None and not p["cover_face"] and face_ids:
        ops.append(set_op("people", pid, {"cover_face": None}))
        c.execute("UPDATE people SET cover_face=? WHERE id=?", (face_ids[0], pid))


_emb = {"mt": None}


def face_vectors():
    """SFace embeddings (unit vectors) by face id, reloaded when the indexer rewrites them."""
    fe, fi = LD / "face_emb.npy", LD / "face_ids.npy"
    if not fe.exists():
        return None, None
    mt = fe.stat().st_mtime
    if _emb["mt"] != mt:
        _emb.update(mt=mt, E=np.load(fe).astype(np.float32), pos={int(f): k for k, f in enumerate(np.load(fi))})
    return _emb["E"], _emb["pos"]


def cluster_faces(c, cluster, ref=None, min_sim=0.45):
    """Faces of a cluster to name. With ref (face ids the user actually saw / the person's own faces), keep only
    faces that look like them, so a mixed group can never pull thousands of strangers into one name."""
    ids = [r["id"] for r in c.execute("SELECT id FROM faces WHERE cluster=? AND person_id IS NULL", (cluster,))]
    E, pos = face_vectors()
    ref = [f for f in (ref or []) if pos and f in pos]
    if E is None or not ref:
        return ids
    m = E[[pos[f] for f in ref]].mean(0); m /= np.linalg.norm(m) + 1e-9
    return [f for f in ids if f in pos and float(E[pos[f]] @ m) >= min_sim] or [f for f in ids if f in ref]


class NameBody(BaseModel):
    name: str


@app.post("/api/faces/{face_id}/assign")
def face_assign(face_id: int, b: NameBody):
    if not b.name.strip():
        raise HTTPException(400, "empty name")
    ops = []
    with conn() as c:
        if not one(c, "SELECT 1 FROM faces WHERE id=?", (face_id,)):
            raise HTTPException(404, "no such face")
        pid, _ = get_or_create_person(c, b.name, ops)
        assign_faces(c, [face_id], pid, ops)
        log(c, "face_assign", None, {"face": face_id, "name": b.name, "ops": ops}, new_batch())
    return {"ok": True, "person_id": pid}


@app.post("/api/faces/{face_id}/unassign")
def face_unassign(face_id: int):
    ops = []
    with conn() as c:
        if not one(c, "SELECT 1 FROM faces WHERE id=?", (face_id,)):
            raise HTTPException(404, "no such face")
        assign_faces(c, [face_id], None, ops)
        log(c, "face_unassign", None, {"face": face_id, "ops": ops}, new_batch())
    return {"ok": True}


@app.post("/api/clusters/{cluster}/name")
def cluster_name(cluster: int, b: NameBody):
    if not b.name.strip():
        raise HTTPException(400, "empty name")
    ops = []
    with conn() as c:
        pid, _ = get_or_create_person(c, b.name, ops)
        shown = [r["id"] for r in c.execute("SELECT id FROM faces WHERE cluster=? AND person_id IS NULL ORDER BY score DESC LIMIT 8", (cluster,))]
        assign_faces(c, cluster_faces(c, cluster, shown), pid, ops)
        log(c, "name_cluster", None, {"cluster": cluster, "name": b.name, "ops": ops}, new_batch())
    return {"ok": True, "person_id": pid}


@app.post("/api/people/{pid}/rename")
def person_rename(pid: int, b: NameBody):
    name = b.name.strip()
    if not name:
        raise HTTPException(400, "empty name")
    ops = []
    with conn() as c:
        me = one(c, "SELECT * FROM people WHERE id=?", (pid,))
        if not me:
            raise HTTPException(404, "no such person")
        other = one(c, "SELECT * FROM people WHERE lower(name)=lower(?) AND id!=?", (name, pid))
        if other:  # merge into the existing person
            fids = [r["id"] for r in c.execute("SELECT id FROM faces WHERE person_id=?", (pid,))]
            assign_faces(c, fids, other["id"], ops)
            ops.append({"op": "insert", "t": "people", "row": me})
            c.execute("DELETE FROM people WHERE id=?", (pid,))
            res = other["id"]
        else:
            ops.append(set_op("people", pid, {"name": me["name"]}))
            c.execute("UPDATE people SET name=? WHERE id=?", (name, pid))
            res = pid
        log(c, "rename_person", None, {"person": pid, "name": name, "ops": ops}, new_batch())
    return {"ok": True, "person_id": res, "merged": bool(other)}


# ---------------------------------------------------------------- questions
def parse_date(s):
    s = s.strip()
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%d/%m/%Y", "%d-%m-%Y", "%b %d %Y", "%B %d, %Y", "%d %b, %Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    raise HTTPException(400, "date not understood; use YYYY-MM-DD or '15 Dec 2026'")


def question_items(c, ids, limit):
    ids = ids[:limit]
    if not ids:
        return []
    ph = ",".join("?" * len(ids))
    rs = rows(c, f"{SEL} WHERE i.id IN ({ph})", ids)
    by = {r["id"]: r for r in rs}
    dec = {d["id"]: d for d in decorate(c, [by[i] for i in ids if i in by])}
    return [dec[i] for i in ids if i in dec]


def hydrate_question(c, q):
    pl = json.loads(q["payload"] or "{}")
    out = {"id": q["id"], "kind": q["kind"], "ref": q["ref"], "priority": q["priority"], "payload": pl,
           "guess": pl.get("guess"), "count": pl.get("count")}
    kind = q["kind"]
    face_ids = pl.get("faces") or []
    if kind in ("who", "same_person") and not face_ids and pl.get("cluster") is not None:
        face_ids = [r["id"] for r in c.execute("SELECT id FROM faces WHERE cluster=? AND person_id IS NULL ORDER BY score DESC LIMIT 12", (pl["cluster"],))]
    item_ids = list(pl.get("items") or [])
    if kind in ("who", "same_person") and not item_ids and face_ids:
        ph = ",".join("?" * len(face_ids[:12]))
        item_ids = [r["item_id"] for r in c.execute(f"SELECT DISTINCT item_id FROM faces WHERE id IN ({ph})", face_ids[:12])]
    if kind == "what" and not item_ids and pl.get("event"):
        item_ids = [r["id"] for r in c.execute("SELECT id FROM items WHERE event=? AND status!='trashed' ORDER BY RANDOM() LIMIT 12", (pl["event"],))]
    out["items"] = question_items(c, item_ids, 8 if kind == "what" else 6)
    out["n_items"] = len(item_ids)
    out["faces"] = [{"id": f, "crop": f"/face/{f}"} for f in face_ids[:3]]
    if kind == "same_person" and pl.get("person_id"):
        r = one(c, "SELECT name FROM people WHERE id=?", (pl["person_id"],))
        out["person_name"] = r["name"] if r else None
        # reference face: the one they were named from (cover), else their best-scoring face
        pf = one(c, "SELECT f.id FROM faces f JOIN people p ON p.cover_face=f.id AND f.person_id=p.id WHERE p.id=?", (pl["person_id"],)) \
            or one(c, "SELECT id FROM faces WHERE person_id=? ORDER BY score DESC LIMIT 1", (pl["person_id"],))
        out["person_face"] = f"/face/{pf['id']}" if pf else None
    if kind == "what":
        r = one(c, "SELECT label FROM event_labels WHERE event=?", (pl.get("event"),))
        out["event"] = pl.get("event"); out["label"] = r["label"] if r else None
    if kind == "where" and item_ids:
        ph = ",".join("?" * len(item_ids))
        ll = one(c, f"SELECT AVG(lat) lat, AVG(lon) lon, COUNT(lat) n FROM items WHERE id IN ({ph})", item_ids)
        out["coords"] = f"{ll['lat']:.5f}, {ll['lon']:.5f}" if ll and ll["n"] else None
    return out


@app.get("/api/questions/next")
def question_next(kind: Optional[str] = None, after: Optional[int] = None):
    with conn() as c:
        w = "answer IS NULL AND COALESCE(skipped,0)=0"
        p = []
        if kind:
            w += " AND kind=?"; p.append(kind)
        remaining = one(c, f"SELECT COUNT(*) n FROM questions WHERE {w}", p)["n"]
        q = one(c, f"SELECT * FROM questions WHERE {w} ORDER BY priority DESC, id LIMIT 1", p)
        if not q:
            return {"done": True, "remaining": 0}
        out = hydrate_question(c, q)
        out["remaining"] = remaining
        return out


class Answer(BaseModel):
    answer: str


@app.post("/api/questions/{qid}/answer")
def question_answer(qid: int, b: Answer):
    ans = b.answer.strip()
    if not ans:
        raise HTTPException(400, "empty answer")
    ops = []
    with conn() as c:
        q = one(c, "SELECT * FROM questions WHERE id=?", (qid,))
        if not q:
            raise HTTPException(404, "no such question")
        pl = json.loads(q["payload"] or "{}")
        kind = q["kind"]
        if kind == "who":
            pid, _ = get_or_create_person(c, ans, ops)
            fids = cluster_faces(c, pl["cluster"], pl.get("faces")) if pl.get("cluster") is not None else list(pl.get("faces") or [])
            assign_faces(c, fids, pid, ops)
        elif kind == "same_person":
            if ans.lower() in ("yes", "y"):
                own = [r["id"] for r in c.execute("SELECT id FROM faces WHERE person_id=? AND confirmed=1", (pl["person_id"],))]
                fids = cluster_faces(c, pl["cluster"], own + list(pl.get("faces") or [])[:3]) if pl.get("cluster") is not None else list(pl.get("faces") or [])
                assign_faces(c, fids, pl["person_id"], ops)
            elif ans.lower() not in ("no", "n"):
                raise HTTPException(400, "answer yes or no")
        elif kind == "where":
            for iid in pl.get("items") or []:
                r = one(c, "SELECT place, place_src FROM items WHERE id=?", (iid,))
                if r:
                    ops.append(set_op("items", iid, {"place": r["place"], "place_src": r["place_src"]}))
                    c.execute("UPDATE items SET place=?, place_src='user' WHERE id=?", (ans, iid))
        elif kind == "what":
            ev = pl["event"]
            r = one(c, "SELECT label FROM event_labels WHERE event=?", (ev,))
            ops.append({"op": "label", "event": ev, "prev": r["label"] if r else None})
            c.execute("INSERT OR REPLACE INTO event_labels(event,label) VALUES(?,?)", (ev, ans))
        elif kind == "when":
            d = parse_date(ans)
            for iid in pl.get("items") or []:
                r = one(c, "SELECT taken_at, date_src FROM items WHERE id=?", (iid,))
                if not r:
                    continue
                t = r["taken_at"] or ""
                tm = t[10:] if len(t) > 10 else ""
                ops.append(set_op("items", iid, {"taken_at": r["taken_at"], "date_src": r["date_src"]}))
                c.execute("UPDATE items SET taken_at=?, date_src='user' WHERE id=?", (d + tm, iid))
        ops.append(set_op("questions", qid, {"answer": q["answer"], "answered_at": q["answered_at"], "skipped": q["skipped"]}))
        c.execute("UPDATE questions SET answer=?, answered_at=? WHERE id=?", (ans, datetime.now().isoformat(timespec="seconds"), qid))
        log(c, f"answer_{kind}", None, {"question": qid, "answer": ans, "ops": ops}, new_batch())
    return {"ok": True}


@app.post("/api/questions/{qid}/skip")
def question_skip(qid: int):
    with conn() as c:
        q = one(c, "SELECT skipped FROM questions WHERE id=?", (qid,))
        if not q:
            raise HTTPException(404, "no such question")
        c.execute("UPDATE questions SET skipped=1 WHERE id=?", (qid,))
        log(c, "skip_question", None, {"question": qid, "ops": [set_op("questions", qid, {"skipped": q["skipped"]})]}, new_batch())
    return {"ok": True}


app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
